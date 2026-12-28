"""The DaVinci Resolve half of the panel: what jsx/host.jsx is for Premiere.

When the panel runs inside Resolve (resolve/, a Workflow Integration plugin),
main.js sends every host() call here instead of to ExtendScript:

    pythonw tools/resolve_host.py      stdin: {"call": "acPlace", "args": ["<manifest>", 3]}

and reads back ONE JSON line in the shape host.jsx replies with, so nothing above
host() in main.js needs to know which editor it is driving.

WHY A PYTHON PROCESS AND NOT RESOLVE'S JAVASCRIPT API INSIDE THE PLUGIN
This talks to the running Resolve over its external scripting API (fusionscript),
so every call can be run and checked from a shell -- tools/resolve_probe.py does
exactly that -- with no clicks in Resolve. The plugin's JS API can only be
exercised by driving Resolve's UI.

CAPTIONS ARE TEXT+ TITLES. One Fusion Title in the Media Pool (the TEMPLATE) is
appended once per caption with exact frames, then each copy's text and style are
written into its own Fusion comp. MediaPool.AppendToTimeline is the only call that
sets a title's length: InsertFusionTitleIntoTimeline gives every title the
generator default (5 s) and nothing in the 21.0 API trims an item afterwards.
The approach is AutoSubs' (MIT, github.com/tmoroney/auto-subs), and so are three
of the traps below; each says so where it is handled.

THE YELLOW SPOKEN WORD (optional, style "highlight"): each caption's comp gets a
second Text+ linked to the first, drawing only the word being said, in yellow
(highlight_lua). What Resolve evaluates is read back at every word change.

⛔ THE PANEL NEVER CLEARS FOOTAGE. Premiere's panel owns one track and clears it
(03_decisions.md 11). Here a track is cleared only when every item on it is a
title -- no source file, a Text+ tool in its comp -- because the Resolve API has
no undo to fall back on and a default pointed at V1 would delete the edit itself.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from collections import Counter, namedtuple
from contextlib import contextmanager

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import style_mogrt                 # noqa: E402  (outline_color, stroke_px: one definition)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUNDLED_DRB = os.path.join(ROOT, "resolve", "template", "AutoCaption.drb")
BUNDLED_NAME = "AutoCaption Text+"
BUNDLED_REF = "bundled"

CREATE_NO_WINDOW = 0x08000000

# Fusion's frame is y-UP: (0.5, 0.5) is the middle, y 0.2 is 80 % of the way down.
# A stock Text+ sits dead centre, which is not where a caption goes; an unstyled
# template therefore gets CAPTION_CENTER, and one the user positioned keeps its own.
TEXTPLUS_STOCK_CENTER = (0.5, 0.5)
CAPTION_CENTER = (0.5, 0.2)

# Text+ units, MEASURED 2026-10-15 on Resolve 21.0.2 at 1920x1080 by rendering
# stills (01_traps.md 50.11):
#   - "Size" is the em as a fraction of the frame HEIGHT: em px = Size x height
#     (Arial Black 68 px <-> Size 0.06295). The first guess, against the WIDTH,
#     drew every caption 1920/1080 = 1.78x too small.
#   - "Thickness2" scales with the text: the outline reaches 1000 x Thickness2 x
#     Size px past the letters at 1080, i.e. (1000/1080) x Thickness2 x em px.
#     Only 1080 was measured; taking it as a share of the em is the reading that
#     keeps Fusion resolution-independent.
SIZE_PER_EM_HEIGHT = 1.0
OUTLINE_PX_PER_THICKNESS_EM = 1000.0 / 1080.0

# The highlighted-word style: the word being said, drawn in this colour over the
# caption -- yellow, 255/221/0.
HIGHLIGHT_RGB = (1.0, 221 / 255.0, 0.0)
HIGHLIGHT_TOOL = "Highlight"
HIGHLIGHT_MERGE = "HighlightMerge"

# Written into the comp of every caption this panel places (Fusion comp data,
# saved with the project): the one thing that makes a clip the panel's to clear.
CAPTION_MARK = "AutoCaption.caption"

CAPTIONS, CAPTIONS_OF = "Captions", "%s captions"
WORKING_PAGE = "edit"
PAGE_OPENS_WITHIN, RENDER_STARTS_WITHIN, RENDER_POLL = 10, 20, 0.25
Settling = namedtuple("Settling", "within holds")
AFTER_PLACING, AFTER_RENDER, VIEW_POLL = Settling(1, 0), Settling(5, 0.6), 0.05
PREVIEW = "Preview"
NEW_TRACK = -1
Layer = namedtuple("Layer", "name track items")

NTSC = ((23.976, 24000), (29.97, 30000), (47.952, 48000), (59.94, 60000), (119.88, 120000))


class HostError(Exception):
    """A failure the panel shows as-is: it names the cause and what to do."""


def fail(msg, **extra):
    reply = {"ok": False, "error": str(msg)}
    reply.update(extra)
    return reply


# ---------------------------------------------------------------------------
# pure helpers -- no Resolve needed, exercised by tools/check_resolve_host.py
# ---------------------------------------------------------------------------

def exact_fps(text):
    """'29.97' -> 30000/1001, '25' -> 25.0.

    Resolve reports the rate as a rounded string. Frame maths at the rounded value
    drifts a frame every ~33 s at 29.97, so the NTSC rates are restored exactly."""
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", str(text or ""))
    if not m:
        raise HostError("Resolve reported an unreadable frame rate: %r" % (text,))
    v = float(m.group(1))
    for rounded, num in NTSC:
        if abs(v - rounded) < 0.005:
            return num / 1001.0
    return v


def tc_to_frames(tc, fps, drop=None):
    """A timecode as the absolute frame number GetStartFrame() counts in.

    Drop-frame is taken from the separator (';' or ',') unless `drop` says so.
    Drop-frame skips 2 frame NUMBERS per minute at 29.97 (4 at 59.94), except
    every tenth minute."""
    m = re.match(r"^\s*(\d+):(\d+):(\d+)([:;.,])(\d+)\s*$", str(tc or ""))
    if not m:
        raise HostError("Resolve reported an unreadable timecode: %r" % (tc,))
    h, mi, s, sep, f = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4), int(m.group(5))
    nominal = int(round(fps))
    if drop is None:
        drop = sep in ";,"
    total = ((h * 60 + mi) * 60 + s) * nominal + f
    if drop:
        per_minute = 2 * int(round(nominal / 30.0))
        minutes = h * 60 + mi
        total -= per_minute * (minutes - minutes // 10)
    return total


def plan_clips(items, fps, tl_start, tl_end, tpl_fps, tpl_frames=None):
    """Where each caption goes: [{"i", "record", "length", "source"}], plus notes.

    `record` and `length` are TIMELINE frames, `source` is the clip's length in
    the TEMPLATE's frames -- AppendToTimeline's endFrame (exclusive, video_editing
    lesson 5) is counted in the media pool item's own rate, not the timeline's.

    Four rules, each from a way the append fails:
      - integers only: Resolve 21 rejects the WHOLE batch on one float frame
        (AutoSubs);
      - no shared frames: a caption may not start before the previous one ends.
        Two clips on one frame make Resolve refuse the append and hand back dead
        items rather than an error (AutoSubs). The EARLIER caption is shortened,
        because the later one starts on its word;
      - inside the timeline: an item outside its bounds can fail the batch too
        (AutoSubs), so those are clipped or dropped here and counted;
      - a template FPS that differs from the timeline's never makes a caption
        LONGER than its slot: the source length is rounded DOWN, so a 1-frame gap
        is the worst case. A slot shorter than one template frame cannot be
        represented at all; it is dropped and counted, never stretched to a full
        template frame -- stretching is exactly how it would overlap the next one.
    """
    notes = []
    raw = []
    for i, it in enumerate(items):
        rec = tl_start + int(round(float(it["t0"]) * fps))
        end = tl_start + int(round(float(it["t1"]) * fps))
        if end <= rec:
            end = rec + 1
        raw.append([i, rec, end])

    plan, outside = [], 0
    for i, rec, end in raw:
        if (tl_end is not None and rec >= tl_end) or end <= tl_start:
            outside += 1
            continue
        rec = max(rec, tl_start)
        if tl_end is not None:
            end = min(end, tl_end)
        plan.append([i, rec, end])
    if outside:
        notes.append("%d caption(s) fall outside the timeline and were left out" % outside)

    shortened = 0
    for k in range(len(plan) - 1):
        if plan[k][2] > plan[k + 1][1]:
            plan[k][2] = plan[k + 1][1]
            shortened += 1
    lost = [p for p in plan if p[2] <= p[1]]
    if lost:
        notes.append("%d caption(s) were dropped: each started on the same frame as "
                     "the next one" % len(lost))
    plan = [p for p in plan if p[2] > p[1]]
    if shortened - len(lost) > 0:
        notes.append("%d caption(s) were trimmed by a frame so the next one starts "
                     "on its word" % (shortened - len(lost)))

    out, capped, too_short = [], 0, 0
    for i, rec, end in plan:
        source = int((end - rec) / fps * tpl_fps + 1e-6)
        if source < 1:
            too_short += 1
            continue
        if tpl_frames and source > tpl_frames:
            source = int(tpl_frames)
            capped += 1
        length = int(round(source / tpl_fps * fps))
        out.append({"i": i, "record": rec, "length": max(1, length), "source": source})
    if too_short:
        notes.append("%d caption(s) were shorter than one frame of the template (%.3g "
                     "fps) and were left out" % (too_short, tpl_fps))
    if capped:
        notes.append("%d caption(s) were longer than the template (%d frames) and "
                     "were cut to it" % (capped, int(tpl_frames)))
    return out, notes


def outline_rgb(fill_rgb):
    """The outline for text of colour (r, g, b) in 0..1: black on light text,
    white on dark. One rule with the Premiere path (style_mogrt.outline_color)."""
    packed = 0
    if fill_rgb is not None:
        r, g, b = (max(0, min(255, int(round(c * 255)))) for c in fill_rgb)
        packed = (r << 16) | (g << 8) | b
    c = style_mogrt.outline_color(packed if fill_rgb is not None else None)
    return ((c >> 16) & 255) / 255.0, ((c >> 8) & 255) / 255.0, (c & 255) / 255.0


def textplus_inputs(style, height, position=None, template_center=None,
                    font_px=None, fill_rgb=None, template_outline=False):
    """The Text+ inputs one caption gets, as {name: value}.

    Same contract as the Premiere bake (run_job.resolve_style):
      - SIZE is always written, as a percent of frame HEIGHT turned into pixels by
        run_job; here it becomes Text+ units, which are fractions of the HEIGHT;
      - the FONT is written whenever one was measured;
      - the OUTLINE is written in both states, but OFF only when the template
        draws one (a checkbox reports the state of the thing it names). Its
        width is how far it reaches PAST the letters (Text+ keeps the fill
        whole), as stroke_px's percent of the text size;
      - POSITION is a trim around the template's own, 0.5 meaning "leave it",
        except that a stock Text+ is mid-frame, which is not a caption position.
    """
    px = float(font_px or style["font_size"])
    out = {"Size": px / float(height) * SIZE_PER_EM_HEIGHT}
    if style.get("font"):
        out["Font"] = style["font"]
        out["Style"] = "Regular"
    if style.get("stroke"):
        out["Enabled2"] = 1
        out["Thickness2"] = (style_mogrt.stroke_px(px, style["stroke_pct"])
                             / (px * OUTLINE_PX_PER_THICKNESS_EM))
        r, g, b = outline_rgb(fill_rgb)
        out.update({"Red2": r, "Green2": g, "Blue2": b})
    elif template_outline:
        out["Enabled2"] = 0

    base = template_center or TEXTPLUS_STOCK_CENTER
    stock = (abs(base[0] - TEXTPLUS_STOCK_CENTER[0]) < 1e-6
             and abs(base[1] - TEXTPLUS_STOCK_CENTER[1]) < 1e-6)
    if stock:
        base = CAPTION_CENTER
    if stock or position:
        cx, cy = base
        if position:
            # The panel's trims are Premiere's: 0.5 is the template's own, and a
            # larger y is LOWER on screen. Fusion's y grows upwards.
            cx += float(position[0]) - 0.5
            cy -= float(position[1]) - 0.5
        out["Center"] = (cx, cy)
    return out


def is_caption_item(has_file, marked, has_textplus):
    """Whether the panel may delete this timeline item: one THIS PANEL placed --
    its comp carries CAPTION_MARK -- with no source file and a Text+ in its comp.
    Everything else -- footage, compound and multicam clips, Fusion compositions,
    adjustment clips, generators, titles dropped in from the Effects library, and
    captions built by hand or by another tool -- is the user's and is never
    cleared. A Text+ node alone proves nothing: a title card built as a Fusion
    composition has one too.

    ⛔ It used to ask "is this a copy of a Media Pool TITLE?" through
    GetMediaPoolItem(), and Resolve answers None for every title copy (measured
    2026-10-15 on 431 Text+ captions placed by AppendToTimeline). So nothing was
    ever a caption: a Generate after a Preview, or a second Generate, was refused
    on the panel's own track."""
    return (not has_file) and bool(marked) and bool(has_textplus)


# ---------------------------------------------------------------------------
# the highlighted-word style -- pure parts
# ---------------------------------------------------------------------------
#
# Each caption's comp becomes  Template -> HighlightMerge <- Highlight -> MediaOut1.
# "Highlight" is a second Text+ that starts as a copy of the Template (LoadSettings
# of its SaveSettings) and then has every layout input LINKED to it by expression
# -- text, font, size, position, spacing -- so whatever the user changes on the
# Template in the Inspector, the yellow word follows. Not linked: the shading
# elements (every input ending in 1-8: fill colour, outline, shadow), so it can
# be yellow with no outline. Its Write On range (Start/End) is cut down to the
# word being said, found in the Template's CURRENT text by Lua patterns, so a
# typo fix keeps the yellow on its word as long as the word count stays the same.
# Proven on a real timeline of 435 captions (2026-10-15).
# ⛔ comp:Paste of a settings table returns false inside a title comp, so the
# Highlight cannot be an instance of the Template; it is a linked copy.

# Inputs never linked: the comp's render settings and frame format, buttons and
# separators, the Write On range itself, and the fill the Highlight keeps.
_LINK_SKIP = (
    "SettingsNest ImageNest LayersNest CommentsNest Comments GlobalIn GlobalOut Width "
    "Height PixelAspect UseFrameFormatSettings Depth MotionBlur Quality ShutterAngle "
    "CenterBias SampleSpread HideInputs ProcessMode BaseLayerName LayerSpacer "
    "ShadingElements SelectElement Select SortShadingElements StartRenderScripts "
    "EndRenderScripts StartRenderScript EndRenderScript Internal Start End TextText "
    "Layout TransformTransform ClearSelectedKerning ClearAllKerning "
    "ClearSelectedPlacement ClearAllPlacement KerningSeparator AdvancedFontControls "
    "Red Green Blue Alpha Background").split()

_LUA_SPACE = " \t\n\v\f\r"          # what Lua's %s matches (the C locale)


def word_switches(starts, record, length, fps, tl_start, tpl_fps=None):
    """[[comp frame, word], ...] for a caption placed on timeline frames
    [record, record + length), from its words' start times (timeline seconds).

    The word being SAID is lit: word j from the frame it starts on until the next
    word starts. Word 0 is lit from the caption's first frame; a later word that
    starts before the clip does (a clip trimmed at its head) takes frame 0 over,
    the last such winning; a word starting at or after the clip's end never
    lights. Frames count from the clip's first frame in the TEMPLATE's rate, the
    one AppendToTimeline's source frames use. ⚠️ Comp time was measured only
    with the template and the timeline both at 60 fps, where the two agree."""
    scale = float(tpl_fps or fps) / float(fps)
    out = [[0, 0]]
    for j in range(1, len(starts)):
        f = tl_start + int(round(float(starts[j]) * fps)) - record
        if f >= length:
            break
        tau = max(0, int(round(f * scale)))
        if tau <= out[-1][0]:
            out[-1][1] = j
        else:
            out.append([tau, j])
    return out


def _lua_chars(lua_string):
    """Lua: the CHARACTER count of a string. '#' counts bytes, and Write On counts
    letters, so UTF-8 continuation bytes are dropped first: "É" is one, not two."""
    return "#(string.gsub(" + lua_string + ", '[\\128-\\191]', ''))"


def word_range(tool_name, n):
    """Lua expressions (start, end) of word n of the tool's CURRENT text, as shares
    of its characters -- Write On's units. Words are runs of non-space."""
    t = tool_name + ".StyledText.Value"
    head = "^%s*" + "%S+%s+" * n

    def share(pattern):
        hit = "(string.match(" + t + ", '" + pattern + "') or '')"
        return "iif(#" + t + " > 0, " + _lua_chars(hit) + " / " + _lua_chars(t) + ", 0)"
    return share(head), share(head + "%S+")


def switch_expr(tool_name, switches, which):
    """One expression over comp `time`: nested iif()s choosing word_range(...)[which]
    of the word lit at that frame. `switches` = word_switches(...), frame 0 first."""
    expr = word_range(tool_name, switches[-1][1])[which]
    for (tau, _), (_, prev) in zip(reversed(switches[1:]), reversed(switches[:-1])):
        expr = "iif(time < %d, %s, %s)" % (tau, word_range(tool_name, prev)[which], expr)
    return expr


def word_fraction(text, n):
    """(start, end) of word n of `text` as shares of its characters: what
    word_range's Lua evaluates to, computed here to check what Resolve read back."""
    sp, word = "[%s]" % _LUA_SPACE, "[^%s]" % _LUA_SPACE
    head = re.match("%s*(?:%s+%s+){%d}" % (sp, word, sp, n), text)
    whole = re.match("%s*(?:%s+%s+){%d}%s+" % (sp, word, sp, n, word), text)
    if not text:
        return 0.0, 0.0
    total = float(len(text))
    return ((len(head.group(0)) if head else 0) / total,
            (len(whole.group(0)) if whole else 0) / total)


_HIGHLIGHT_LUA = """
local t = comp:FindTool("@T@")
local h = comp:FindTool("@H@")
if t ~= nil and h == nil then
  h = comp:AddTool("TextPlus", -32768, -32768)
  h:LoadSettings(t:SaveSettings())
  h:SetAttrs({TOOLS_Name = "@H@"})
  local skip = @SKIP@
  for _, inp in pairs(t:GetInputList()) do
    local a = inp:GetAttrs()
    local id, typ = a.INPS_ID, a.INPS_DataType
    if not id:match("[1-8]$") and not id:match("Clone$") and not id:match("^Gamut")
       and not id:match("Mask") and not skip[id]
       and (typ == "Number" or typ == "Point" or typ == "Text") then
      pcall(function() h[id]:SetExpression("@T@." .. id) end)
    end
  end
  local m = comp:AddTool("Merge", -32768, -32768)
  m:SetAttrs({TOOLS_Name = "@M@"})
  m.Background = t.Output
  m.Foreground = h.Output
  comp:FindTool("MediaOut1").Input = m.Output
end
if h ~= nil then
  h.Red1 = @R@; h.Green1 = @G@; h.Blue1 = @B@; h.Alpha1 = 1
  for k = 2, 8 do pcall(function() h["Enabled" .. k] = 0 end) end
  h.Start:SetExpression([==[@START@]==])
  h.End:SetExpression([==[@END@]==])
end
"""


def highlight_lua(tool_name, switches, rgb=HIGHLIGHT_RGB):
    """The Lua, run in one caption's comp, that adds the Highlight (or re-times
    one the template already carries). `switches` None = the style is OFF: an
    existing Highlight is silenced (an empty Write On range) rather than left
    lighting word ranges from whatever caption the template was made from."""
    if not re.match(r"^[A-Za-z_]\w*$", tool_name or ""):
        raise HostError("The template's Text+ tool is named %r, which a Fusion "
                        "expression cannot refer to." % (tool_name,))
    if switches:
        start, end = switch_expr(tool_name, switches, 0), switch_expr(tool_name, switches, 1)
    else:
        start = end = "0"
    if "]==]" in start + end:
        raise HostError("A highlight expression would end its own Lua string.")
    lua = _HIGHLIGHT_LUA
    if not switches:
        lua = lua.replace("if t ~= nil and h == nil then", "if false then", 1)
    for key, value in (("@SKIP@", "{" + ", ".join("%s = true" % s for s in _LINK_SKIP) + "}"),
                       ("@T@", tool_name), ("@H@", HIGHLIGHT_TOOL), ("@M@", HIGHLIGHT_MERGE),
                       ("@R@", "%.7g" % rgb[0]), ("@G@", "%.7g" % rgb[1]),
                       ("@B@", "%.7g" % rgb[2]), ("@START@", start), ("@END@", end)):
        lua = lua.replace(key, value)
    return lua


# ---------------------------------------------------------------------------
# connecting
# ---------------------------------------------------------------------------

def resolve_paths():
    """(scripting API folder, fusionscript.dll) of the Resolve on this machine.

    ⛔ BACKSLASHES. The DLL path must be a native Windows path: with forward
    slashes Python's loader cannot find fusionscript's own dependencies beside it
    and the import fails with "DLL load failed" (measured 2026-10-10). A portable
    build links ProgramData's Resolve folder to its own App folder, so the program
    is found beside that link's real target; a normal install is in Program Files.
    """
    api, lib = os.environ.get("RESOLVE_SCRIPT_API"), os.environ.get("RESOLVE_SCRIPT_LIB")
    if api and lib:
        return os.path.normpath(api), os.path.normpath(lib)
    programdata = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
    linked = os.path.realpath(os.path.join(programdata, "Blackmagic Design", "DaVinci Resolve"))
    api_dir = os.path.join(linked, "Support", "Developer", "Scripting")
    candidates = [
        os.path.join(os.path.dirname(os.path.dirname(linked)), "DaVinci Resolve", "fusionscript.dll"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"),
                     "Blackmagic Design", "DaVinci Resolve", "fusionscript.dll"),
    ]
    for lib in candidates:
        if os.path.isfile(lib) and os.path.isdir(api_dir):
            return os.path.normpath(api_dir), os.path.normpath(lib)
    raise HostError("DaVinci Resolve's scripting library was not found. Set "
                    "RESOLVE_SCRIPT_API and RESOLVE_SCRIPT_LIB to its Scripting folder "
                    "and fusionscript.dll.")


def connect():
    api, lib = resolve_paths()
    os.environ["RESOLVE_SCRIPT_API"] = api
    os.environ["RESOLVE_SCRIPT_LIB"] = lib
    sys.path.insert(0, os.path.join(api, "Modules"))
    import DaVinciResolveScript as dvr      # loads fusionscript.dll (signed, see 01_traps.md)
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise HostError("Resolve is not answering. Is it open, with Preferences > "
                        "System > General > External scripting using set to Local?")
    return resolve


class Session(object):
    """The current project and timeline, read once per call."""

    def __init__(self, resolve):
        self.resolve = resolve
        self.project = resolve.GetProjectManager().GetCurrentProject()
        if not self.project:
            raise HostError("No project is open in Resolve.")
        self.timeline = self.project.GetCurrentTimeline()
        if not self.timeline:
            raise HostError("No timeline is open. Open one and try again.")
        self.media_pool = self.project.GetMediaPool()
        tl = self.timeline
        self.fps = exact_fps(tl.GetSetting("timelineFrameRate")
                             or self.project.GetSetting("timelineFrameRate"))
        self.width = int(float(tl.GetSetting("timelineResolutionWidth")
                               or self.project.GetSetting("timelineResolutionWidth")))
        self.height = int(float(tl.GetSetting("timelineResolutionHeight")
                                or self.project.GetSetting("timelineResolutionHeight")))
        self.start = int(tl.GetStartFrame())
        self.end = int(tl.GetEndFrame())
        self.drop = str(tl.GetSetting("timelineDropFrameTimecode") or "0") in ("1", "true", "True")

    def seconds(self, frame):
        return (frame - self.start) / self.fps

    def playhead(self):
        return tc_to_frames(self.timeline.GetCurrentTimecode(), self.fps, self.drop or None)


def file_path(item):
    try:
        mpi = item.GetMediaPoolItem()
        return (mpi.GetClipProperty("File Path") or "") if mpi else ""
    except Exception:
        return ""


def textplus_tool(comp):
    """The Text+ in a title's comp. A Fusion Title's own tool is "Template"."""
    if not comp:
        return None
    return comp.FindTool("Template") or comp.FindToolByID("TextPlus")


def caption_item(item):
    try:
        pool = item.GetMediaPoolItem()
    except Exception:
        pool = None
    # A title copy has no pool item at all; anything that HAS one must at least
    # be a title without a file (never footage, never a compound clip).
    if pool is not None and ((pool.GetClipProperty("File Path") or "")
                             or not is_title_clip(pool)):
        return False
    try:
        count = item.GetFusionCompCount() or 0
        comp = item.GetFusionCompByIndex(1) if count else None
        tool = textplus_tool(comp)
        marked = bool(comp and comp.GetData(CAPTION_MARK))
    except Exception:
        tool, marked = None, False
    return is_caption_item(False, marked, tool is not None)


def mark_caption(comp):
    """Stamp a comp as one of this panel's captions; True when it reads back."""
    try:
        comp.SetData(CAPTION_MARK, 1)
        return bool(comp.GetData(CAPTION_MARK))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# the host calls, named and shaped as in jsx/host.jsx
# ---------------------------------------------------------------------------

def ac_context(resolve):
    s = Session(resolve)
    tl = s.timeline
    tracks = []
    for t in range(1, int(tl.GetTrackCount("video")) + 1):
        items = tl.GetItemListInTrack("video", t) or []
        # The SAME test clear_captions applies, so a track is never offered here
        # and then refused after a whole transcription.
        keep = sum(1 for it in items if not caption_item(it))
        name = "V%d" % t
        label = tl.GetTrackName("video", t) or ""
        if label and label != "Video %d" % t:
            name += " " + label
        if not items:
            note = " (empty)"
        elif keep:
            note = " (%d clips, not captions: never cleared)" % len(items)
        elif label == CAPTIONS_OF % PREVIEW:
            note = " (the next run removes it)"
        else:
            note = " (%d captions, will be replaced)" % len(items)
        tracks.append({"index": t - 1, "name": name, "clips": len(items),
                       "keep": keep, "note": note})
    return {"ok": True, "host": "resolve", "sequence": tl.GetName(),
            "project": s.project.GetName(), "fps": s.fps, "width": s.width,
            "height": s.height, "duration": (s.end - s.start) / s.fps,
            "projectPath": "", "srtDir": srt_dir(s), "selectedClip": clip_under_playhead(s),
            "tracks": tracks, "usualTrack": usual_track(tl), "sounds": sound_tracks(tl)}


def usual_track(tl):
    t = int(tl.GetTrackCount("video"))
    if t and t == own_track(tl, PREVIEW):
        t -= 1
    if not t:
        return NEW_TRACK
    items, label = tl.GetItemListInTrack("video", t) or [], tl.GetTrackName("video", t) or ""
    unnamed = label in ("", "Video %d" % t)
    free = unnamed or label == CAPTIONS or not (items or label.endswith(CAPTIONS_OF % ""))
    return t - 1 if free and all(caption_item(it) for it in items) else NEW_TRACK


def sound_tracks(tl):
    found = []
    audio = range(1, int(tl.GetTrackCount("audio")) + 1)
    labels = {t: (tl.GetTrackName("audio", t) or "").strip() for t in audio}
    used = Counter(labels.values())
    for t in audio:
        if tl.GetItemListInTrack("audio", t):
            stock = labels[t] in ("", "Audio %d" % t)
            name = "A%d" % t if stock else labels[t] if used[labels[t]] == 1 else "%s A%d" % (labels[t], t)
            own = own_track(tl, name)
            found.append({"track": t, "name": name, "on": "V%d" % own if own else "",
                          "captions": len(tl.GetItemListInTrack("video", own) or []) if own else 0})
    return found


def clip_under_playhead(s):
    """The clip to caption when Source = "Clip under playhead", or None.

    Resolve's API cannot read the timeline selection, so the playhead picks the
    clip. Audio first, as host.jsx does: captioning follows the voice.

    The in-point is GetLeftOffset (how many frames the clip could still extend to
    the left, i.e. media trimmed off its head) over the timeline rate, which holds
    at 100 % speed. ⚠️ Unverified against a clip with a source timecode;
    `sourceStartTime` is returned beside it so the first live run can compare."""
    try:
        ph = s.playhead()
    except HostError:
        return None
    tl = s.timeline
    for kind in ("audio", "video"):
        for t in range(1, int(tl.GetTrackCount(kind)) + 1):
            if not tl.GetIsTrackEnabled(kind, t):
                continue
            for it in tl.GetItemListInTrack(kind, t) or []:
                start, end = int(it.GetStart()), int(it.GetEnd())
                if not start <= ph < end:
                    continue
                path = file_path(it)
                if not path:
                    break
                cut = float(it.GetLeftOffset() or 0) / s.fps
                try:
                    src = it.GetSourceStartTime()
                except Exception:
                    src = None
                return {"path": path.replace("\\", "/"), "name": it.GetName(),
                        "start": s.seconds(start), "in": cut,
                        "out": cut + (end - start) / s.fps, "kind": kind,
                        "sourceStartTime": src}
    return None


def srt_dir(s):
    """Where a whole-timeline .srt goes: Resolve projects live in a database, not a
    file, so beside the footage -- the folder the first track with files shows most."""
    tl = s.timeline
    for kind in ("video", "audio"):
        for t in range(1, int(tl.GetTrackCount(kind)) + 1):
            frames = Counter()
            for it in tl.GetItemListInTrack(kind, t) or []:
                path = file_path(it)
                if path:
                    frames[os.path.dirname(path).replace("\\", "/")] += it.GetDuration()
            if frames:
                return frames.most_common(1)[0][0]
    return os.path.join(os.path.expanduser("~"), "Videos").replace("\\", "/")


def walk_folder(folder):
    for clip in folder.GetClipList() or []:
        yield clip
    for sub in folder.GetSubFolderList() or []:
        for clip in walk_folder(sub):
            yield clip


def is_title_clip(clip):
    try:
        return "Title" in (clip.GetClipProperty("Type") or "")
    except Exception:
        return False


def ac_templates(resolve):
    s = Session(resolve)
    found = [c for c in walk_folder(s.media_pool.GetRootFolder()) if is_title_clip(c)]
    templates = [{"name": c.GetName(), "path": "mp:" + c.GetUniqueId()} for c in found]
    message = None
    if not any(t["name"] == BUNDLED_NAME for t in templates) and os.path.isfile(BUNDLED_DRB):
        templates.insert(0, {"name": BUNDLED_NAME + " (added to the Media Pool on first use)",
                             "path": BUNDLED_REF})
    if not templates:
        message = NO_TEMPLATE
    return {"ok": True, "templates": templates, "message": message}


# ⚠️ Resolve 21 will not drag Effects > Titles > Text+ into the Media Pool, only
# onto a timeline; a Text+ CLIP dragged from a timeline into the Media Pool does
# become a Fusion Title there (measured 2026-10-15, 01_traps.md 50.11).
NO_TEMPLATE = ("No Text+ template in this project's Media Pool. Drag Effects > Titles > "
               "Text+ onto any timeline, then drag that clip from the timeline into the "
               "Media Pool (Resolve will not take it straight from Effects), and press "
               "Check again. The timeline clip can be deleted afterwards.")


def find_template(s, ref):
    if ref == BUNDLED_REF:
        for c in walk_folder(s.media_pool.GetRootFolder()):
            if c.GetName() == BUNDLED_NAME and is_title_clip(c):
                return c
        if not os.path.isfile(BUNDLED_DRB):
            raise HostError("The bundled Text+ template is missing: %s" % BUNDLED_DRB)
        if not s.media_pool.ImportFolderFromFile(os.path.normpath(BUNDLED_DRB)):
            raise HostError("Resolve would not import the bundled Text+ template. " +
                            NO_TEMPLATE.split(". ", 1)[1])
        for c in walk_folder(s.media_pool.GetRootFolder()):
            if c.GetName() == BUNDLED_NAME and is_title_clip(c):
                return c
        raise HostError("Imported the bundled template but cannot find %r in the "
                        "Media Pool." % BUNDLED_NAME)
    want = str(ref or "")[3:] if str(ref or "").startswith("mp:") else None
    for c in walk_folder(s.media_pool.GetRootFolder()):
        if want and c.GetUniqueId() == want:
            return c
    raise HostError("The template is no longer in the Media Pool. Press Check again.")


def number(text, default=None):
    try:
        return float(re.match(r"\s*(-?[0-9.]+)", str(text)).group(1))
    except Exception:
        return default


def target_track(tl, track_index):
    """1-based video track. -1 = a new track on top, which is the panel's safe
    default whenever the top track already holds something."""
    if track_index is None or int(track_index) < 0:
        if not tl.AddTrack("video"):
            raise HostError("Resolve would not add a video track.")
        return int(tl.GetTrackCount("video"))
    t = int(track_index) + 1
    if not 1 <= t <= int(tl.GetTrackCount("video")):
        raise HostError("Track V%d does not exist." % t)
    return t


def own_track(tl, name):
    wanted = CAPTIONS_OF % name
    for t in range(1, int(tl.GetTrackCount("video")) + 1):
        items = tl.GetItemListInTrack("video", t) or []
        if tl.GetTrackName("video", t) == wanted and all(caption_item(it) for it in items):
            return t
    return None


def drop_preview(tl, chosen):
    preview = own_track(tl, PREVIEW)
    if not preview:
        return chosen
    tl.DeleteTrack("video", preview)
    if chosen == preview - 1:
        return NEW_TRACK
    return chosen - 1 if chosen >= preview else chosen


def new_track(tl, name):
    t = target_track(tl, -1)
    tl.SetTrackName("video", t, CAPTIONS_OF % name if name else CAPTIONS)
    return t


def clear_captions(tl, t):
    """Delete the captions on track t. Refuses outright if anything else is there."""
    items = tl.GetItemListInTrack("video", t) or []
    others = [it for it in items if not caption_item(it)]
    if others:
        raise HostError("V%d holds %d clip(s) that are not captions (footage, compound "
                        "clips or effects), so it is never cleared. Pick an empty "
                        "track or New track." % (t, len(others)))
    if items and not tl.DeleteClips(items, False):
        raise HostError("Resolve would not clear V%d." % t)
    return len(items)


def ac_clear_track(resolve, track_index):
    if track_index is None or int(track_index) < 0:
        return {"ok": True, "removed": 0, "before": 0}
    s = Session(resolve)
    t = target_track(s.timeline, track_index)
    before = len(s.timeline.GetItemListInTrack("video", t) or [])
    try:
        removed = clear_captions(s.timeline, t)
    except HostError as e:
        return fail(e)
    return {"ok": True, "removed": removed, "before": before}


def live(item):
    """AppendToTimeline does not report a refused clip: it returns an item whose
    every method answers None (AutoSubs). A cheap getter tells them apart."""
    try:
        return item is not None and item.GetStart() is not None
    except Exception:
        return False


def read_rgb(tool, n):
    try:
        return tuple(float(tool.GetInput("%s%d" % (c, n))) for c in ("Red", "Green", "Blue"))
    except Exception:
        return None


def read_center(tool):
    try:
        v = tool.GetInput("Center")
        if isinstance(v, dict):
            return float(v.get(1.0, v.get(1))), float(v.get(2.0, v.get(2)))
        return float(v[0]), float(v[1])
    except Exception:
        return None


def write_inputs(comp, tool, text, inputs):
    try:
        comp.Lock()
    except Exception:
        pass
    try:
        tool.SetInput("StyledText", text)
        for name, value in inputs.items():
            if name == "Center":
                value = {1: float(value[0]), 2: float(value[1])}
            tool.SetInput(name, value)
    finally:
        try:
            comp.Unlock()
        except Exception:
            pass


def tool_name(tool):
    try:
        return tool.GetAttrs()["TOOLS_Name"]
    except Exception:
        return None


def highlight_state(comp):
    """'' when the comp draws its Highlight over the Template, else what is missing."""
    try:
        if not (comp.FindTool(HIGHLIGHT_TOOL) and comp.FindTool(HIGHLIGHT_MERGE)):
            return "its Highlight was not built"
        out = comp.FindTool("MediaOut1")
        inp = out.FindMainInput(1) if out else None
        src = inp.GetConnectedOutput() if inp else None
        if not src or tool_name(src.GetTool()) != HIGHLIGHT_MERGE:
            return "its output is not fed by the Highlight"
    except Exception as e:
        return "%s: %s" % (type(e).__name__, e)
    return ""


def misread_word(comp, text, switches):
    """'' when the Highlight's Write On, EVALUATED by Resolve at every frame where
    the lit word changes, spans exactly that word of `text`; else the first frame
    where it does not. This reads Resolve's own Lua, not the expression we sent."""
    h = comp.FindTool(HIGHLIGHT_TOOL)
    for tau, j in switches:
        want = word_fraction(text, j)
        try:
            got = (float(h.GetInput("Start", tau)), float(h.GetInput("End", tau)))
        except Exception as e:
            return "frame %d: %s" % (tau, e)
        if abs(got[0] - want[0]) > 1e-4 or abs(got[1] - want[1]) > 1e-4:
            return "frame %d lights %.4f-%.4f, word %d is %.4f-%.4f" % (
                tau, got[0], got[1], j + 1, want[0], want[1])
    return ""


HIGHLIGHT_WAIT = 3.0       # seconds one caption's Lua may take to show up


def build_highlight(comp, name, text, switches, wait=None, rgb=None):
    """Run highlight_lua in one caption's comp and read the result back. Returns
    '' or what is wrong. ⚠️ comp.Execute can return before its Lua has finished
    (measured), so the read-back is polled, never assumed.
    rgb: this caption's own spoken-word colour, else yellow."""
    lua = highlight_lua(name, switches, tuple(rgb) if rgb else HIGHLIGHT_RGB)
    try:
        comp.Lock()
    except Exception:
        pass
    try:
        comp.Execute(lua)
    finally:
        try:
            comp.Unlock()
        except Exception:
            pass
    if not switches:
        return ""
    deadline = time.time() + (HIGHLIGHT_WAIT if wait is None else wait)
    while True:
        problem = highlight_state(comp) or misread_word(comp, text, switches)
        if not problem or time.time() > deadline:
            return problem
        time.sleep(0.05)


class Placement(object):
    def __init__(self, s, template, style, position):
        self.s, self.tl, self.template = s, s.timeline, template
        self.style, self.position = style, position
        self.placed, self.made, self.unlocked, self.notes = [], [], [], []

    def track_for(self, name, track_index):
        found = own_track(self.tl, name) if name else (
            None if track_index is None or int(track_index) < 0 else target_track(self.tl, track_index))
        if found:
            return found
        self.made.append(new_track(self.tl, name))
        return self.made[-1]

    def undo(self):
        rolled = rollback(self.tl, self.placed)
        self.lock_again()
        for t in reversed(self.made):
            try:
                self.tl.DeleteTrack("video", t)   # a track made for this run leaves with it
            except Exception:
                pass
        return rolled

    def lock_again(self):
        while self.unlocked:
            self.tl.SetTrackLock("video", self.unlocked.pop(), True)

    def note(self, name, text):
        if text:
            self.notes.append("%s: %s" % (name, text) if name else text)

    def place(self, layer):
        s, tl, t, items = self.s, self.tl, layer.track, layer.items
        if tl.GetIsTrackLocked("video", t):
            tl.SetTrackLock("video", t, False)   # a locked track blocks the append (AutoSubs)
            self.unlocked.append(t)
        clear_captions(tl, t)
        if not items:
            return
        # Exact, like the timeline's: the template reports "29.970", and a source
        # length computed against the rounded rate comes out a frame short.
        try:
            tpl_fps = exact_fps(self.template.GetClipProperty("FPS"))
        except HostError:
            tpl_fps = s.fps
        tpl_frames = number(self.template.GetClipProperty("Frames"))
        # An EMPTY timeline ends where it starts; bounding by that would drop every
        # caption as "outside the timeline", so it is treated as having no end.
        plan, notes = plan_clips(items, s.fps, s.start, s.end if s.end > s.start else None,
                                 tpl_fps, tpl_frames)
        if not plan:
            raise HostError("No caption falls inside the timeline.")
        placed = self.append(plan, items, t)
        notes += self.write(plan, placed, items, tpl_fps, bool(layer.name))
        for text in notes:
            self.note(layer.name, text)

    def append(self, plan, items, t):
        tl, mp = self.tl, self.s.media_pool
        infos = [{"mediaPoolItem": self.template, "startFrame": 0, "endFrame": p["source"],
                  "mediaType": 1, "trackIndex": t, "recordFrame": p["record"]} for p in plan]
        got = mp.AppendToTimeline(infos) or []
        if len(got) == len(infos) and all(live(g) for g in got):
            self.placed.extend(got)
            return got
        # One refused clip can sink the batch; place them one by one, so the
        # error names the caption that failed. Each is recorded in `placed`
        # the moment it lands, so a failure part-way rolls back every one.
        for g in got:
            if live(g):
                tl.DeleteClips([g], False)
        placed = []
        for p, info in zip(plan, infos):
            one = mp.AppendToTimeline([info]) or []
            if not one or not live(one[0]):
                raise HostError("Resolve refused caption %d of %d (\"%s\") at %.2fs."
                                % (p["i"] + 1, len(items), items[p["i"]]["text"],
                                   self.s.seconds(p["record"])))
            placed.append(one[0])
            self.placed.append(one[0])
        return placed

    def write(self, plan, placed, items, tpl_fps, coloured):
        s, style, notes = self.s, self.style, []
        first_tool = None
        fill = None
        tpl_center = None
        tpl_outline = False
        highlight = bool(style.get("highlight"))
        unlit, unmarked = [], 0
        for n, (p, item) in enumerate(zip(plan, placed)):
            comp = item.GetFusionCompByIndex(1)
            tool = textplus_tool(comp)
            if tool is None:
                raise HostError("The template has no Text+ tool, so the caption text "
                                "cannot be written. Pick a Text+ template.")
            unmarked += not mark_caption(comp)
            if n == 0:
                # The template's own fill, position and outline, read off the first
                # placed copy -- the media pool item itself has no comp to ask.
                first_tool = tool
                fill = read_rgb(tool, 1)
                tpl_center = read_center(tool)
                try:
                    tpl_outline = bool(int(tool.GetInput("Enabled2") or 0))
                except Exception:
                    tpl_outline = False
            src = items[p["i"]]
            ifill = tuple(src["fill"]) if src.get("fill") else None
            inputs = textplus_inputs(style, s.height, src.get("position") or self.position, tpl_center,
                                     src.get("font_size"), ifill or fill, tpl_outline)
            if ifill:
                inputs.update({"Red1": ifill[0], "Green1": ifill[1], "Blue1": ifill[2]})
            write_inputs(comp, tool, src["text"], inputs)
            if highlight:
                if not src.get("words"):
                    unlit.append((p, "the manifest has no word times for it"))
                    continue
                switches = word_switches(src["words"], p["record"], p["length"], s.fps,
                                         s.start, tpl_fps)
                problem = build_highlight(comp, tool_name(tool), src["text"], switches,
                                          rgb=src.get("highlight_rgb"))
                if problem:
                    unlit.append((p, problem))
            elif comp.FindTool(HIGHLIGHT_TOOL):
                # A template made from a highlighted caption carries its Highlight
                # along, still lighting that caption's word ranges.
                build_highlight(comp, tool_name(tool), src["text"], None)

        # 🔑 Read back what Resolve now HOLDS, never the request: timing off the
        # placed items, style off the first caption's tool, the yellow word off
        # the Highlight's Write On as Resolve evaluates it at each word change.
        late = [(p, it) for p, it in zip(plan, placed)
                if int(it.GetStart()) != p["record"] or int(it.GetDuration()) != p["length"]]
        if late:
            p, it = late[0]
            notes.append("%d caption(s) landed off their planned frames; first: #%d at "
                         "frame %s for %s (planned %d for %d)"
                         % (len(late), p["i"] + 1, it.GetStart(), it.GetDuration(),
                            p["record"], p["length"]))
        notes.append(describe_style(first_tool))
        if unmarked:
            notes.append("%d caption(s) could not be marked as this panel's, so a later "
                         "run will refuse to replace them" % unmarked)
        if highlight:
            text = ("%s: %d of %d captions, each read back at every word change"
                    % ("Lit spoken word" if coloured else "Yellow spoken word",
                       len(placed) - len(unlit), len(placed)))
            if unlit:
                p, problem = unlit[0]
                text += "; %d without it, first #%d \"%s\": %s" % (
                    len(unlit), p["i"] + 1, items[p["i"]]["text"], problem)
            notes.append(text)
        return notes


def show_page(resolve, page):
    if resolve.GetCurrentPage() == page:
        return
    resolve.OpenPage(page)
    give_up = time.time() + PAGE_OPENS_WITHIN
    while resolve.GetCurrentPage() != page and time.time() < give_up:
        time.sleep(0.05)


def view_of(tl):
    try:
        marks = tl.GetMarkInOut()
    except Exception:
        marks = None
    ends = {kind: (m.get("in"), m.get("out")) for kind, m in marks.items()} if isinstance(marks, dict) else {}
    return tl.GetCurrentTimecode(), ends


def set_view(tl, view):
    spot, marks = view
    for kind, (first, last) in marks.items():
        tl.ClearMarkInOut(kind)
        if (first, last) != (None, None):
            tl.SetMarkInOut(first, last, kind)
    if spot:
        tl.SetCurrentTimecode(spot)


def view_holds(tl, view, settling):
    began = right_since = time.time()
    while time.time() - began < settling.within:
        if view_of(tl) != view:
            set_view(tl, view)
            right_since = time.time()
        elif time.time() - right_since >= settling.holds:
            return True
        time.sleep(VIEW_POLL)
    return False


def put_back(resolve, tl, page, view, settling):
    try:
        show_page(resolve, WORKING_PAGE)
        held = view_holds(tl, view, settling)
        show_page(resolve, page or WORKING_PAGE)
        return held
    except Exception:
        return False


def with_view_kept(resolve, settling, job):
    s, page = Session(resolve), resolve.GetCurrentPage()
    if not s.timeline.GetCurrentTimecode():
        show_page(resolve, WORKING_PAGE)
    view = view_of(s.timeline)
    try:
        reply = job(s)
    finally:
        held = put_back(resolve, s.timeline, page, view, settling)
    if not held:
        reply["notes"] = (reply.get("notes") or []) + ["Resolve did not put the playhead and the In/Out marks back."]
    return reply


def ac_place(resolve, manifest_path, track_index):
    return with_view_kept(resolve, AFTER_PLACING, lambda s: place_manifest(s, manifest_path, track_index))


def place_manifest(s, manifest_path, track_index):
    try:
        with open(manifest_path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as e:
        return fail("Could not read manifest: %s" % e)
    items = data.get("items") or []
    if not items:
        return fail("Manifest contains no captions.")
    if data.get("target") != "textplus":
        return fail("This manifest was built for Premiere, not Resolve.")
    voices = data.get("voices") or [None]
    try:
        run = Placement(s, find_template(s, data.get("template")), data.get("style") or {},
                        data.get("position"))
    except HostError as e:
        return fail(e)

    tracks = []
    try:
        if voices != [PREVIEW]:
            track_index = drop_preview(s.timeline, NEW_TRACK if track_index is None else int(track_index))
        for k, name in enumerate(voices):
            said = [it for it in items if it.get("voice") == k] if name else items
            if said or own_track(s.timeline, name):
                tracks.append(run.track_for(name, track_index))
                run.place(Layer(name, tracks[-1], said))
    except HostError as e:
        return fail(e, rolledBack=run.undo())
    except Exception as e:
        return fail("%s: %s" % (type(e).__name__, e), rolledBack=run.undo(),
                    detail=traceback.format_exc()[-800:])
    run.lock_again()
    return {"ok": True, "placed": len(run.placed),
            "track": " and ".join("V%d" % t for t in tracks),
            "trackIndex": -1 if voices[0] else tracks[0] - 1, "notes": run.notes}


def describe_style(tool):
    if tool is None:
        return ""
    def get(name):
        try:
            return tool.GetInput(name)
        except Exception:
            return None
    size, font, outline, center = get("Size"), get("Font"), get("Enabled2"), read_center(tool)
    text = "Text+ now holds: %s, size %s" % (font, ("%.4f" % size) if isinstance(size, float) else size)
    if outline:
        text += ", outline %.4f" % float(get("Thickness2") or 0)
    if center:
        text += ", centre %.3f / %.3f" % center
    return text


def rollback(tl, placed):
    alive = [p for p in placed if live(p)]
    if alive:
        try:
            tl.DeleteClips(alive, False)
        except Exception:
            return 0
    return len(alive)


def ac_playhead(resolve):
    s = Session(resolve)
    try:
        return {"ok": True, "seconds": s.seconds(s.playhead())}
    except HostError:
        return {"ok": True, "seconds": -1}


def ac_render_audio(resolve, out_path):
    def job(s):
        with audio_renders(resolve, s) as render:
            return {"ok": True, "path": render(out_path)}
    return with_view_kept(resolve, AFTER_RENDER, job)


def ac_render_voices(resolve, folder, tracks):
    def job(s):
        paths = []
        with audio_renders(resolve, s) as render:
            for track in tracks:
                with heard_alone(resolve, s.timeline, int(track)):
                    paths.append(render(os.path.join(folder, "voice_%d.wav" % track)))
        return {"ok": True, "paths": paths}
    return with_view_kept(resolve, AFTER_RENDER, job)


def audio_switches(tl):
    return [bool(tl.GetIsTrackEnabled("audio", t)) for t in range(1, int(tl.GetTrackCount("audio")) + 1)]


def switch_audio(resolve, tl, wanted):
    show_page(resolve, WORKING_PAGE)
    for t, on in enumerate(wanted, 1):
        tl.SetTrackEnable("audio", t, on)
    return [t for t, (on, now) in enumerate(zip(wanted, audio_switches(tl)), 1) if on != now]


@contextmanager
def heard_alone(resolve, tl, track):
    before = audio_switches(tl)
    try:
        if switch_audio(resolve, tl, [t == track for t in range(1, len(before) + 1)]):
            raise HostError("Resolve would not mute the other audio tracks, so audio track "
                            "%d cannot be heard alone." % track)
        show_page(resolve, "deliver")
        yield
    finally:
        wrong = switch_audio(resolve, tl, before)
        if wrong:
            raise HostError("Resolve did not put back the mute of audio track %s. Please set it by hand."
                            % ", ".join(str(t) for t in wrong))


@contextmanager
def audio_renders(resolve, s):
    """The render runs from the Deliver page and borrows the user's render settings,
    so it puts back the settings, via a temporary preset, and the queue."""
    project = s.project
    if project.IsRenderingInProgress():
        raise HostError("Resolve is already rendering. Wait for it to finish.")
    backup = "AutoCaption-backup-%d" % int(time.time())
    saved = False
    try:
        saved = bool(project.SaveAsNewRenderPreset(backup))
        resolve.OpenPage("deliver")
        yield lambda out_path: render_audio(project, out_path)
    finally:
        if saved:
            try:
                project.LoadRenderPreset(backup)
                project.DeleteRenderPreset(backup)
            except Exception:
                pass


def has_ended(project, job):
    status = project.GetRenderJobStatus(job) or {}
    return status.get("CompletionPercentage") == 100 or status.get("JobStatus") in ("Failed", "Cancelled")


def render_audio(project, out_path):
    target_dir = os.path.normpath(os.path.dirname(out_path))
    name = os.path.splitext(os.path.basename(out_path))[0]
    if not os.path.isdir(target_dir):
        os.makedirs(target_dir)
    job = None
    try:
        if not project.LoadRenderPreset("Audio Only"):
            project.SetCurrentRenderFormatAndCodec("wav", "LinearPCM")
        project.SetRenderSettings({
            "SelectAllFrames": True, "TargetDir": target_dir, "CustomName": name,
            "ExportVideo": False, "ExportAudio": True,
            "AudioBitDepth": 16, "AudioSampleRate": 48000,
        })
        job = project.AddRenderJob()
        if not job:
            raise HostError("Resolve would not queue the audio render.")
        if not project.StartRendering([job], isInteractiveMode=False):
            time.sleep(0.5)
            if not project.StartRendering([job], isInteractiveMode=False):
                raise HostError("Resolve would not start the audio render.")
        t0 = time.time()
        while project.IsRenderingInProgress() or (time.time() - t0 < RENDER_STARTS_WITHIN
                                                  and not has_ended(project, job)):
            if time.time() - t0 > 3600:
                project.StopRendering()
                raise HostError("The audio render took over an hour and was stopped.")
            time.sleep(RENDER_POLL)
        status = project.GetRenderJobStatus(job) or {}
        if status.get("CompletionPercentage", 100) < 100:
            raise HostError("The audio render stopped before its end (%s)." %
                            (status.get("JobStatus") or "no status"))
        produced = [os.path.join(target_dir, f) for f in os.listdir(target_dir)
                    if f.lower().startswith(name.lower()) and f.lower().endswith(".wav")]
        if not produced:
            raise HostError("The audio render finished without a WAV (%s)." %
                            (status.get("JobStatus") or "no status"))
        return produced[0].replace("\\", "/")
    finally:
        if job:
            try:
                project.DeleteRenderJob(job)
            except Exception:
                pass


def not_yet(resolve, *args):
    return fail("Resize and pop-in are not available in Resolve yet.")


CALLS = {
    "acContext": ac_context,
    "acTemplates": ac_templates,
    "acRenderAudio": ac_render_audio,
    "acRenderVoices": ac_render_voices,
    "acPlace": ac_place,
    "acClearTrack": ac_clear_track,
    "acPlayheadJSON": ac_playhead,
    "acPopScan": not_yet,
    "acPopApply": not_yet,
    "acPopRemove": not_yet,
    "acResizeApply": not_yet,
}


def reexec(payload):
    """Run this file again with PYTHONHOME set, and relay its reply.

    ⛔ fusionscript.dll CRASHES a venv interpreter (exit 139, no message) unless
    PYTHONHOME names the base Python it was built from (video_editing lesson 25,
    re-measured 2026-10-10). PYTHONHOME is read only at interpreter start, so the
    only fix from inside is a second interpreter. Done here rather than in main.js
    so a shell, a test and the panel all start this file the same way."""
    env = dict(os.environ, PYTHONHOME=sys.base_prefix, PYTHONUTF8="1")
    proc = subprocess.run([sys.executable, os.path.abspath(__file__)] + sys.argv[1:],
                          input=payload, capture_output=True, text=True,
                          encoding="utf-8", env=env, creationflags=CREATE_NO_WINDOW)
    lines = [l for l in proc.stdout.splitlines() if l.strip()]
    if lines:
        sys.stdout.write(lines[-1] + "\n")
    else:
        sys.stdout.write(json.dumps(fail(
            "The Resolve helper exited %d without a reply%s" % (
                proc.returncode, (": " + proc.stderr.strip().splitlines()[-1])
                if proc.stderr.strip() else ""))) + "\n")
    return 0


def main():
    ap = argparse.ArgumentParser(
        description="Answer one panel host() call against the running DaVinci Resolve. "
                    "Reads {\"call\": name, \"args\": [...]} on stdin, writes one JSON line.")
    ap.parse_args()
    # BYTES, decoded as UTF-8. Node writes the JSON as UTF-8, and a piped
    # sys.stdin decodes with the Windows code page -- so a path holding "ü" or
    # any non-Latin character arrived garbled, and some bytes do not decode at all.
    payload = sys.stdin.buffer.read().decode("utf-8")
    if "PYTHONHOME" not in os.environ:
        return reexec(payload)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        req = json.loads(payload)
        fn = CALLS.get(req.get("call"))
        if fn is None:
            reply = fail("Unknown host call %r." % req.get("call"))
        else:
            reply = fn(connect(), *(req.get("args") or []))
    except HostError as e:
        reply = fail(e)
    except Exception as e:
        reply = fail("%s: %s" % (type(e).__name__, e), detail=traceback.format_exc()[-800:])
    sys.stdout.write(json.dumps(reply) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
