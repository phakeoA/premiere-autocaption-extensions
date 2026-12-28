"""Check the DaVinci Resolve side WITHOUT Resolve.

  1. tools/resolve_host.py's pure maths: frame rates, timecodes, where each
     caption goes, which Text+ inputs it gets.
  2. Its placement against a FAKE Resolve that follows the documented API: a
     float frame sinks the whole batch, a clip on an occupied frame or a locked
     track comes back as a dead item, endFrame is exclusive and counted in the
     template's own rate.
  3. The Resolve manifests run_job.py and preview_clip.py write (--target
     textplus).
  4. main.js's own call parser, executed under JScript (check_resolve_host.js),
     and that every name main.js sends has a handler in resolve_host.py.

What a fake proves is the LOGIC: which frames are asked for, that footage is
never cleared, that a refused clip rolls the run back, that a late clip is
reported. What it cannot prove: that Resolve accepts those frames, or how big a
Text+ Size of 0.19 looks. tools/resolve_probe.py, against the running Resolve,
answers those.

Every rule is checked on a known-good AND a known-bad case, so a pass means the
check could have failed.

    python tools/check_resolve_host.py
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import resolve_host as rh          # noqa: E402
import run_job                     # noqa: E402
import style_mogrt                 # noqa: E402
import turns                       # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_JS = os.path.join(ROOT, "js", "main.js")
HARNESS = os.path.join(ROOT, "tools", "check_resolve_host.js")

passed = failed = 0


def ok(cond, msg):
    global passed, failed
    if cond:
        passed += 1
        print("ok    " + msg)
    else:
        failed += 1
        print("FAIL  " + msg)


def raises(fn, *a):
    try:
        fn(*a)
    except Exception:
        return True
    return False


# ---------------------------------------------------------------------------
# a fake Resolve -- the documented surface only
# ---------------------------------------------------------------------------

class Tool(object):
    def __init__(self, center=(0.5, 0.5), fill=(1.0, 1.0, 1.0), outline=0, name="Template"):
        self.inputs = {"StyledText": "Custom Title", "Size": 0.08, "Font": "Open Sans",
                       "Style": "Bold", "Red1": fill[0], "Green1": fill[1],
                       "Blue1": fill[2], "Enabled2": outline, "Thickness2": 0.05,
                       "Center": {1.0: center[0], 2.0: center[1], 3.0: 0.0}}
        self.writes = []
        self.name = name

    def SetInput(self, name, value, time=None):
        if name == "Center":
            value = {1.0: float(value[1]), 2.0: float(value[2]), 3.0: 0.0}
        self.inputs[name] = value
        self.writes.append(name)
        return True

    def GetInput(self, name, time=None):
        return self.inputs.get(name)

    def GetAttrs(self):
        return {"TOOLS_Name": self.name}


def lua_eval(expr, text, time):
    """One generated Write On expression, evaluated the way Fusion's Lua does it:
    on the UTF-8 BYTES of the text (Lua's '#' counts bytes), with Lua's %s / %S
    classes. Only the grammar resolve_host writes is understood -- iif(), time <
    N, #, string.match(...) or '', string.gsub(x, '[\\128-\\191]', '') -- and
    anything else raises, so an expression this cannot read fails the check."""
    py = re.sub(r"\b[A-Za-z_]\w*\.StyledText\.Value\b", "T", expr)
    py = py.replace("'[\\128-\\191]'", "CONT").replace(" or ''", " or b''")
    py = py.replace("string.gsub(", "gsub(").replace("string.match(", "match(")
    py = py.replace("#(", "blen(").replace("#T", "blen(T)")
    if re.search(r"[#\\]|string\.|\.\.|\bthen\b|\bend\b", py):
        raise ValueError("not the expression grammar: %s" % expr[:80])
    space = b"[ \t\n\v\f\r]"

    def gsub(s, pat, rep):
        if pat is not CONT:
            raise ValueError("unexpected gsub pattern")
        return re.sub(b"[\x80-\xbf]", b"", s)

    def match(s, pat):
        rx = pat.encode("utf-8").replace(b"%s", space).replace(b"%S", b"[^ \t\n\v\f\r]")
        m = re.match(rx, s)
        return m.group(0) if m else None

    CONT = object()
    env = {"T": text.encode("utf-8"), "time": time, "CONT": CONT, "gsub": gsub,
           "match": match, "blen": len, "iif": lambda c, a, b: a if c else b}
    return float(eval(py, {"__builtins__": {}}, env))


class Named(object):
    def __init__(self, name):
        self.name = name

    def GetAttrs(self):
        return {"TOOLS_Name": self.name}


class Highlight(Named):
    """The fake comp's "Highlight": Start/End are expressions over the Template's
    CURRENT text, evaluated at the asked time -- as GetInput(name, time) is in
    Fusion."""

    def __init__(self, comp):
        Named.__init__(self, rh.HIGHLIGHT_TOOL)
        self.comp, self.exprs = comp, {}

    def GetInput(self, name, time=None):
        return lua_eval(self.exprs[name], self.comp.tool.inputs["StyledText"], time or 0)


class MediaOut(Named):
    def __init__(self, source):
        Named.__init__(self, "MediaOut1")
        self.source = source

    def FindMainInput(self, n):
        out = self

        class Inp(object):
            def GetConnectedOutput(self):
                class Out(object):
                    def GetTool(self):
                        return out.source
                return Out() if out.source else None
        return Inp()


class Comp(object):
    """A title's comp. Execute() reads the highlight Lua the way the real one
    would act on it: the Highlight and its Merge appear (once), MediaOut is
    rewired, and Start/End take the expressions. `lag` = how many FindTool calls
    pass before the Lua "finishes", since the real Execute can return early;
    `unwired` = the Merge is built but never reaches MediaOut."""

    def __init__(self, tool, lag=0, unwired=False, carried=False):
        self.tool, self.depth = tool, 0
        self.tools = {tool.name: tool}
        self.mediaout = MediaOut(tool)
        self.lag, self.unwired, self.pending, self.lua = lag, unwired, None, []
        self.data = {}
        if carried:
            # A template dragged in from an already highlighted caption: its
            # Highlight still lights that caption's second word.
            h = self.tools[rh.HIGHLIGHT_TOOL] = Highlight(self)
            h.exprs = dict(zip(("Start", "End"), rh.word_range(tool.name, 1)))
            self.tools[rh.HIGHLIGHT_MERGE] = self.mediaout.source = Named(rh.HIGHLIGHT_MERGE)

    def _settle(self):
        if self.pending:
            self.pending[0] -= 1
            if self.pending[0] <= 0:
                apply, self.pending = self.pending[1], None
                apply()

    def FindTool(self, name):
        self._settle()
        if name == "MediaOut1":
            return self.mediaout
        return self.tools.get(name)

    def FindToolByID(self, tid):
        return self.tool if tid == "TextPlus" else None

    def SetData(self, name, value):
        self.data[name] = value

    def GetData(self, name=None):
        return self.data.get(name)

    def Lock(self):
        self.depth += 1

    def Unlock(self):
        self.depth -= 1

    def Execute(self, code):
        self.lua.append(code)
        tname = re.search(r'local t = comp:FindTool\("(\w+)"\)', code).group(1)
        build = "if t ~= nil and h == nil then" in code
        start = re.search(r"h\.Start:SetExpression\(\[==\[(.*?)\]==\]\)", code, re.S).group(1)
        end = re.search(r"h\.End:SetExpression\(\[==\[(.*?)\]==\]\)", code, re.S).group(1)

        def apply():
            h = self.tools.get(rh.HIGHLIGHT_TOOL)
            if h is None and build and tname in self.tools:
                h = self.tools[rh.HIGHLIGHT_TOOL] = Highlight(self)
                merge = self.tools[rh.HIGHLIGHT_MERGE] = Named(rh.HIGHLIGHT_MERGE)
                if not self.unwired:
                    self.mediaout.source = merge
            if h is not None:
                h.exprs = {"Start": start, "End": end}
        if self.lag:
            self.pending = [self.lag, apply]
        else:
            apply()
        return True


class PoolItem(object):
    def __init__(self, name, props, uid, tool_args=None, comp_args=None):
        self.name, self.props, self.uid = name, props, uid
        self.tool_args = tool_args or {}
        self.comp_args = comp_args or {}

    def GetName(self):
        return self.name

    def GetUniqueId(self):
        return self.uid

    def GetClipProperty(self, key=None):
        return self.props.get(key, "")


class Item(object):
    def __init__(self, start, length, pool=None, comp=None, dead=False, left=0, name="clip"):
        self.start, self.length, self.pool, self.comp = start, length, pool, comp
        self.dead, self.left, self.name = dead, left, name

    def GetStart(self, sub=False):
        return None if self.dead else self.start

    def GetEnd(self, sub=False):
        return None if self.dead else self.start + self.length

    def GetDuration(self, sub=False):
        return None if self.dead else self.length

    def GetMediaPoolItem(self):
        return self.pool

    def GetFusionCompCount(self):
        return None if self.dead else (1 if self.comp else 0)

    def GetFusionCompByIndex(self, i):
        return self.comp

    def GetLeftOffset(self, sub=False):
        return self.left

    def GetSourceStartTime(self):
        return self.left / 30.0

    def GetName(self):
        return self.name


def caption(start, length, marked=True):
    """A Text+ title copy on a timeline. Resolve gives such a clip NO media pool
    item (GetMediaPoolItem() is None, measured 2026-10-15); `marked` = this panel
    placed it, as opposed to a caption made by hand or by another tool."""
    comp = Comp(Tool())
    if marked:
        comp.SetData(rh.CAPTION_MARK, 1)
    return Item(start, length, pool=None, comp=comp, name="Text+")


PLACED_END, RENDER_END = "01:00:30:00", "01:02:00:00"
NO_PLAYHEAD_ON = ("media", "fusion")
SLIPS = {"lost": 2, "reads": 6}


class Timeline(object):
    def __init__(self, fps="30", width=1080, height=1920, start=108000, minutes=2):
        self.fps, self.width, self.height = fps, width, height
        self.start, self.end = start, start + int(round(float(fps))) * 60 * minutes
        self.video, self.audio = {1: [], 2: []}, {1: []}
        self.locks, self.lock_log, self.tc = set(), [], "01:00:00:00"
        self.marks, self.lost, self.slips_at, self.frozen = {"video": {}, "audio": {}}, 0, 0, False
        self.names, self.muted, self.stuck, self.page = {}, set(), False, lambda: "edit"

    def GetName(self):
        return "Timeline 1"

    def GetSetting(self, key=None):
        return {"timelineFrameRate": self.fps,
                "timelineResolutionWidth": str(self.width),
                "timelineResolutionHeight": str(self.height),
                "timelineDropFrameTimecode": "0"}.get(key, "")

    def GetStartFrame(self):
        return self.start

    def GetEndFrame(self):
        return self.end

    def _pool(self, kind):
        return self.video if kind == "video" else self.audio

    def GetTrackCount(self, kind):
        return len(self._pool(kind))

    def GetItemListInTrack(self, kind, t):
        return list(self._pool(kind).get(t, []))

    def GetTrackName(self, kind, t):
        return self.names.get((kind, t)) or ("Video %d" % t if kind == "video" else "Audio %d" % t)

    def SetTrackName(self, kind, t, name):
        self.names[kind, t] = name
        return True

    def GetIsTrackEnabled(self, kind, t):
        return (kind, t) not in self.muted

    def SetTrackEnable(self, kind, t, on):
        if not self.stuck and self.page() != "deliver":
            (self.muted.discard if on else self.muted.add)((kind, t))
        return not self.stuck

    def AddTrack(self, kind, *rest):
        pool = self._pool(kind)
        pool[len(pool) + 1] = []
        return True

    def DeleteTrack(self, kind, t):
        pool = self._pool(kind)
        if t not in pool:
            return False
        rows = [pool[k] for k in sorted(pool) if k != t]
        kept = {k - (k > t): name for (own, k), name in self.names.items() if own == kind and k != t}
        self.names = {key: name for key, name in self.names.items() if key[0] != kind}
        self.names.update({(kind, k): name for k, name in kept.items()})
        pool.clear()
        for k, row in enumerate(rows, 1):
            pool[k] = row
        return True

    def DeleteClips(self, items, ripple=False):
        for pool in (self.video, self.audio):
            for t in pool:
                pool[t] = [it for it in pool[t] if it not in items]
        return True

    def GetIsTrackLocked(self, kind, t):
        return t in self.locks

    def SetTrackLock(self, kind, t, value):
        self.lock_log.append((t, bool(value)))
        (self.locks.add if value else self.locks.discard)(t)
        return True

    def GetCurrentTimecode(self):
        if self.slips_at:
            self.slips_at -= 1
            if not self.slips_at:
                self.tc = RENDER_END
        return None if self.page() in NO_PLAYHEAD_ON else self.tc

    def SetCurrentTimecode(self, tc):
        if self.page() in NO_PLAYHEAD_ON:
            return False
        if self.lost:
            self.lost -= 1
        elif not self.frozen:
            self.tc = tc
        return True

    def left_after_a_render(self):
        self.lost, self.slips_at = SLIPS["lost"], SLIPS["reads"]

    def GetMarkInOut(self):
        return {kind: dict(ends) for kind, ends in self.marks.items()}

    def SetMarkInOut(self, i, o, kind="all"):
        if self.page() == "deliver" and kind != "all":
            self.marks = {"video": {"in": i}, "audio": {"in": i}}
            return False
        for k in self.marks if kind == "all" else [kind]:
            self.marks[k].update({end: at for end, at in (("in", i), ("out", o)) if at is not None})
        return True

    def ClearMarkInOut(self, kind="all"):
        for k in self.marks if kind == "all" else [kind]:
            self.marks[k] = {}
        return True


class Folder(object):
    def __init__(self, clips, subs=()):
        self.clips, self.subs = list(clips), list(subs)

    def GetClipList(self):
        return list(self.clips)

    def GetSubFolderList(self):
        return list(self.subs)


class MediaPool(object):
    """AppendToTimeline as documented, plus the three ways it fails in practice."""

    def __init__(self, tl, items, refuse=(), late=0, dead_batch=False):
        self.tl, self.root = tl, Folder(items)
        self.refuse, self.late, self.dead_batch = set(refuse), late, dead_batch
        self.calls, self.to_edit = 0, lambda: None

    def GetRootFolder(self):
        return self.root

    def ImportFolderFromFile(self, path):
        return False

    def AppendToTimeline(self, infos):
        self.calls += 1
        keys = ("startFrame", "endFrame", "recordFrame", "trackIndex")
        if any(not isinstance(info[k], int) for info in infos for k in keys):
            return None                       # one float sinks the whole batch
        tl_fps = rh.exact_fps(self.tl.fps)
        out = []
        for info in infos:
            pool_item = info["mediaPoolItem"]
            tpl_fps = rh.exact_fps(pool_item.GetClipProperty("FPS"))
            length = int(round((info["endFrame"] - info["startFrame"]) / tpl_fps * tl_fps))
            rec, t = info["recordFrame"] + self.late, info["trackIndex"]
            row = self.tl.video[t]
            busy = any(it.start < rec + length and rec < it.start + it.length for it in row)
            text_key = (rec - self.late)
            if (self.dead_batch and len(infos) > 1) or t in self.tl.locks or busy \
                    or text_key in self.refuse:
                out.append(Item(rec, length, dead=True))
                continue
            # A title copy comes back with no pool item, as in Resolve 21.
            title = "Title" in (pool_item.GetClipProperty("Type") or "")
            item = Item(rec, length, pool=None if title else pool_item,
                        comp=Comp(Tool(**pool_item.tool_args), **pool_item.comp_args),
                        name=pool_item.GetName())
            row.append(item)
            out.append(item)
            self.to_edit()
            self.tl.tc = PLACED_END
            self.tl.ClearMarkInOut()
        return out


class Project(object):
    def __init__(self, tl, pool):
        self.tl, self.pool = tl, pool
        self.presets, self.jobs, self.heard, self.renders = ["Audio Only"], [], [], 99
        self.polls, self.jams, self.breaks, self.to_deliver = None, False, False, lambda: None

    def GetCurrentTimeline(self):
        return self.tl

    def GetMediaPool(self):
        return self.pool

    def GetSetting(self, key=None):
        return self.tl.GetSetting(key)

    def GetName(self):
        return "Project"

    def IsRenderingInProgress(self):
        if self.polls is None:
            return False
        self.polls += 1
        if self.polls == 4:
            self.polls = None
            with open(self.target, "wb"):
                return False
        return self.polls > 1

    def SaveAsNewRenderPreset(self, name):
        self.to_deliver()
        self.presets.append(name)
        return True

    def LoadRenderPreset(self, name):
        self.to_deliver()
        return name in self.presets

    def DeleteRenderPreset(self, name):
        self.presets.remove(name)
        return True

    def SetCurrentRenderFormatAndCodec(self, kind, codec):
        return True

    def SetRenderSettings(self, settings):
        self.settings = dict(settings)
        self.tl.ClearMarkInOut()
        return True

    def AddRenderJob(self):
        self.jobs.append(len(self.heard) + 1)
        return self.jobs[-1]

    def StartRendering(self, jobs, isInteractiveMode=False):
        if len(self.heard) >= self.renders:
            return False
        self.heard.append([t for t in sorted(self.tl.audio) if self.tl.GetIsTrackEnabled("audio", t)])
        self.target = os.path.join(self.settings["TargetDir"], self.settings["CustomName"] + ".wav")
        self.polls, self.tl.stuck, self.tl.tc = 0, self.tl.stuck or self.jams, RENDER_END
        return True

    def GetRenderJobStatus(self, job):
        if self.polls is not None:
            return {"JobStatus": "Rendering", "CompletionPercentage": 0}
        return ({"JobStatus": "Failed", "CompletionPercentage": 40} if self.breaks else
                {"JobStatus": "Complete", "CompletionPercentage": 100})

    def DeleteRenderJob(self, job):
        self.jobs.remove(job)
        return True


class Resolve(object):
    def __init__(self, project):
        self.project, self.page = project, "edit"
        project.tl.page, project.to_deliver = lambda: self.page, lambda: self.OpenPage("deliver")
        project.pool.to_edit = lambda: self.OpenPage("edit")

    def GetCurrentPage(self):
        return self.page

    def OpenPage(self, page):
        if self.page == "deliver" and page != "deliver" and self.project.heard:
            self.project.tl.left_after_a_render()
        self.page = page
        return True

    def GetProjectManager(self):
        return self

    def GetCurrentProject(self):
        return self.project


TEMPLATE = PoolItem("Text+", {"Type": "Fusion Title", "FPS": "30.000", "Frames": "900"}, "tpl-1")
FOOTAGE = PoolItem("take1.mp4", {"Type": "Video + Audio", "File Path": "D:\\rec\\take1.mp4",
                                 "FPS": "30.000"}, "vid-1")


def world(template=None, **pool_args):
    tl = Timeline()
    tl.video[1].append(Item(108000, 3600, pool=FOOTAGE, name="take1.mp4"))
    tl.audio[1].append(Item(108000, 3600, pool=FOOTAGE, left=90, name="take1.mp4"))
    pool = MediaPool(tl, [template or TEMPLATE, FOOTAGE], **pool_args)
    return tl, pool, Resolve(Project(tl, pool))


def template_with(**comp_args):
    """The same Text+ template, but every copy's comp behaves as `comp_args` say."""
    return PoolItem("Text+", dict(TEMPLATE.props), "tpl-1", comp_args=comp_args)


def manifest(workdir, items, target="textplus", style=None, position=None):
    path = os.path.join(workdir, "manifest_%d.json" % len(os.listdir(workdir)))
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"fps": 30.0, "target": target, "template": "mp:tpl-1",
                   "style": style or {"font": "Arial Black", "font_size": 205, "stroke": False},
                   "position": position, "items": items}, fh)
    return path


ITEMS = [{"text": "THE QUICK", "t0": 0.5, "t1": 1.2},
         {"text": "BROWN FOX", "t0": 1.2, "t1": 2.0},
         {"text": "JUMPS", "t0": 2.5, "t1": 3.1}]

# The same captions as run_job writes them with --highlight on: each word's start,
# on the timeline's clock. At 30 fps "QUICK" starts 9 frames into its caption.
WORDS = [dict(ITEMS[0], words=[0.5, 0.8]), dict(ITEMS[1], words=[1.2, 1.6]),
         dict(ITEMS[2], words=[2.5]),
         {"text": "CAFÉ CRÈME BRÛLÉE", "t0": 3.5, "t1": 5.0, "words": [3.5, 4.0, 4.5]}]
HIGHLIGHT_STYLE = {"font": "Arial Black", "font_size": 68, "stroke": True,
                   "stroke_pct": 10.5, "highlight": True}


# ---------------------------------------------------------------------------
# 1. pure maths
# ---------------------------------------------------------------------------

def check_pure():
    ok(abs(rh.exact_fps("29.97") - 30000 / 1001.0) < 1e-12, "29.97 is restored to 30000/1001")
    ok(abs(rh.exact_fps("59.94 DF") - 60000 / 1001.0) < 1e-12, "a suffix after the rate is ignored")
    ok(rh.exact_fps("25") == 25.0, "an integer rate stays as it is")
    ok(raises(rh.exact_fps, ""), "an empty rate is refused, not read as zero (known-bad)")

    f = 30000 / 1001.0
    ok(rh.tc_to_frames("01:00:00:00", f) == 108000, "29.97 NDF 01:00:00:00 = frame 108000")
    ok(rh.tc_to_frames("01:00:00;00", f) == 107892, "29.97 DF 01:00:00;00 = frame 107892")
    ok(rh.tc_to_frames("00:01:00;02", f) == 1800, "29.97 DF 00:01:00;02 = frame 1800")
    ok(rh.tc_to_frames("00:10:00;00", f) == 17982, "29.97 DF 00:10:00;00 = frame 17982")
    ok(rh.tc_to_frames("01:00:00;00", 60000 / 1001.0) == 215784, "59.94 DF drops 4 per minute")
    ok(rh.tc_to_frames("01:00:00:00", f) != rh.tc_to_frames("01:00:00;00", f),
       "a DF code read as NDF lands elsewhere, so the separator matters (known-bad)")

    plan, notes = rh.plan_clips(ITEMS, 30.0, 108000, 108000 + 3600, 30.0)
    ok([(p["record"], p["length"]) for p in plan] == [(108015, 21), (108036, 24), (108075, 18)],
       "plan at 30 fps: exact frames %s" % [(p["record"], p["length"]) for p in plan])
    ok(all(isinstance(p[k], int) for p in plan for k in ("record", "length", "source")),
       "every planned frame is an int")

    over = [{"t0": 0.0, "t1": 1.0}, {"t0": 0.98, "t1": 2.0}]
    plan, notes = rh.plan_clips(over, 30.0, 0, None, 30.0)
    ok(plan[0]["record"] + plan[0]["length"] <= plan[1]["record"],
       "an overlap shortens the EARLIER caption so the later starts on its word")
    ok(any("trimmed" in n for n in notes), "...and says so")

    plan, _ = rh.plan_clips([{"t0": 0.0, "t1": 7 / 60.0}], 60.0, 0, None, 30.0)
    ok(plan[0]["source"] == 3 and plan[0]["length"] == 6,
       "a coarser template never makes a caption LONGER (7 frames @60 -> 6, not 8)")

    ntsc = 30000 / 1001.0
    plan, _ = rh.plan_clips([{"t0": 0.0, "t1": 5 / ntsc}], ntsc, 0, None, ntsc)
    ok(plan[0]["source"] == 5 and plan[0]["length"] == 5,
       "NTSC on both sides is exact (5 frames stay 5)")
    plan, _ = rh.plan_clips([{"t0": 0.0, "t1": 5 / ntsc}], ntsc, 0, None, 29.97)
    ok(plan[0]["source"] == 4,
       "known-bad: the template rate left ROUNDED loses a frame, which is why "
       "resolve_host restores it with exact_fps")

    plan, notes = rh.plan_clips([{"t0": -2, "t1": -1}, {"t0": -0.5, "t1": 1}, {"t0": 99, "t1": 100}],
                                30.0, 0, 30 * 60, 30.0)
    ok(len(plan) == 1 and plan[0]["record"] == 0, "outside the timeline: dropped, or clipped to its start")
    ok(any("outside" in n for n in notes), "...and counted")

    plan, notes = rh.plan_clips([{"t0": 0, "t1": 10}], 30.0, 0, None, 30.0, tpl_frames=150)
    ok(plan[0]["source"] == 150 and any("longer than the template" in n for n in notes),
       "a caption longer than the template is cut to it and reported")

    same = [{"t0": 1.0, "t1": 1.01}, {"t0": 1.001, "t1": 2.0}]
    plan, notes = rh.plan_clips(same, 30.0, 0, None, 30.0)
    ok(len(plan) == 1 and any("same frame" in n for n in notes),
       "two captions on one frame: the earlier is dropped and reported")

    # The skit fixture's own 20 ms "YOU", on a 60 fps timeline with a 30 fps
    # template: its 1-frame slot is half a template frame. Stretched to a whole
    # one it overlapped "MET ME" and Resolve refused the run (review, 10-10).
    tiny = [{"t0": 0.16, "t1": 0.18}, {"t0": 0.18, "t1": 1.0}]
    for tpl in (30.0, 24.0):
        plan, notes = rh.plan_clips(tiny, 60.0, 0, None, tpl)
        clear = all(a["record"] + a["length"] <= b["record"] for a, b in zip(plan, plan[1:]))
        ok(clear and any("shorter than one frame" in n for n in notes),
           "a slot under one template frame (%g fps) is left out, never stretched into "
           "the next caption: %s" % (tpl, [(p["record"], p["length"]) for p in plan]))

    # The two measured calibration points (01_traps.md 50.11, Resolve 21.0.2, 1920x1080):
    # Arial Black 68 px <-> Size 0.06295, and a 7 px outline past the letters at
    # that size <-> Thickness2 0.1112. 10.5 % of 68 px is the panel's 7 px.
    look = {"font": "Arial Black", "font_size": 68, "stroke": True, "stroke_pct": 10.5}
    inp = rh.textplus_inputs(look, 1080, None, (0.5, 0.5), None, (1, 1, 1), False)
    ok(abs(inp["Size"] - 0.06295) < 1e-4,
       "Size = em px / frame HEIGHT: 68 px at 1080p -> %.5f (measured 0.06295)" % inp["Size"])
    ok(abs(68 / 1920.0 - 0.06295) > 0.02,
       "known-bad: the old rule, em px / frame WIDTH, misses the measurement by 1.78x")
    ok(abs(inp["Thickness2"] - 0.1112) < 2e-4,
       "a 7 px outline at 68 px -> Thickness2 %.4f (measured 0.1112)" % inp["Thickness2"])
    ok(abs(7 / 1920.0 - 0.1112) > 0.05,
       "known-bad: the old rule, outline px / frame width, is 30x too thin")
    big = rh.textplus_inputs(dict(look, font_size=136), 2160, None, None, None, None, False)
    ok(abs(big["Size"] - inp["Size"]) < 1e-9 and abs(big["Thickness2"] - inp["Thickness2"]) < 1e-3,
       "the same look at 4K (136 px, 14 px outline) writes the same Text+ numbers: "
       "Fusion is resolution-independent")
    style = {"font": "Arial Black", "font_size": 205, "stroke": True, "stroke_pct": 8.0}
    inp = rh.textplus_inputs(style, 1920, None, (0.5, 0.5), None, (1, 1, 1), False)
    ok(abs(inp["Size"] - 205 / 1920.0) < 1e-9, "portrait: Size = font px / the 1920 frame HEIGHT")
    ok(inp["Font"] == "Arial Black" and inp["Style"] == "Regular", "the measured font is written")
    ok(inp["Center"] == rh.CAPTION_CENTER, "a stock (mid-frame) Text+ is moved to the caption position")
    ok(inp["Enabled2"] == 1 and (inp["Red2"], inp["Green2"], inp["Blue2"]) == (0, 0, 0),
       "white text gets a BLACK outline")
    ok(abs(inp["Thickness2"] * 205 * rh.OUTLINE_PX_PER_THICKNESS_EM - style_mogrt.stroke_px(205, 8.0)) < 1e-9,
       "the outline reaches stroke_px past the letters, Premiere's percent-of-text rule")
    dark = rh.textplus_inputs(style, 1920, None, None, None, (0, 0, 0), False)
    ok((dark["Red2"], dark["Green2"], dark["Blue2"]) == (1, 1, 1),
       "dark text gets a WHITE outline (the outline never equals the fill)")

    own = rh.textplus_inputs({"font_size": 205}, 1920, None, (0.5, 0.3), None, None, False)
    ok("Center" not in own, "a template the user positioned keeps its own place (stock = send nothing)")
    moved = rh.textplus_inputs({"font_size": 205}, 1920, (0.45, 0.55), (0.5, 0.3), None, None, False)
    ok(abs(moved["Center"][0] - 0.45) < 1e-9 and abs(moved["Center"][1] - 0.25) < 1e-9,
       "trims: x moves right with x, y moves DOWN with y (Fusion's y is up)")
    off_tpl = rh.textplus_inputs({"font_size": 205, "stroke": False}, 1920, None, None, None, None, True)
    ok(off_tpl.get("Enabled2") == 0, "outline off + a template that draws one -> switched off")
    off_none = rh.textplus_inputs({"font_size": 205, "stroke": False}, 1920, None, None, None, None, False)
    ok("Enabled2" not in off_none, "outline off + a template without one -> nothing written")
    shrunk = rh.textplus_inputs({"font_size": 205}, 1920, None, None, 150, None, False)
    ok(abs(shrunk["Size"] - 150 / 1920.0) < 1e-9, "a caption shrunk to fit gets its own size")

    check_highlight_pure()

    ok(rh.is_caption_item(False, True, True),
       "a Text+ this panel placed (its comp marked) is a caption the panel may clear")
    ok(not rh.is_caption_item(True, True, True), "anything with a source FILE is footage (known-bad)")
    ok(not rh.is_caption_item(False, True, False), "a title without Text+ is not ours either")
    ok(not rh.is_caption_item(False, False, True),
       "an UNMARKED Text+ (a title card, a caption made by hand) is never cleared")



def lit(text, switches, frame):
    """The characters the Highlight's Write On draws at comp `frame`, worked out
    by evaluating the Lua resolve_host writes, as Fusion would."""
    s = lua_eval(rh.switch_expr("Template", switches, 0), text, frame)
    e = lua_eval(rh.switch_expr("Template", switches, 1), text, frame)
    n = len(text)
    return text[int(round(s * n)):int(round(e * n))]


def check_highlight_pure():
    sw = rh.word_switches([1.0, 1.5, 2.2], 30, 60, 30.0, 0)
    ok(sw == [[0, 0], [15, 1], [36, 2]], "word switches: each word from its own frame, in comp "
                                          "frames from the clip's start: %s" % sw)
    sw = rh.word_switches([0.5, 0.8, 1.5], 30, 60, 30.0, 0)
    ok(sw == [[0, 1], [15, 2]],
       "a clip trimmed at its head lights the word already being said from frame 0: %s" % sw)
    sw = rh.word_switches([1.0, 2.9, 3.0], 30, 60, 30.0, 0)
    ok(sw == [[0, 0], [57, 1]], "a word starting at the clip's end never lights: %s" % sw)
    sw = rh.word_switches([1.0, 1.01, 1.5], 30, 60, 30.0, 0)
    ok(sw == [[0, 1], [15, 2]], "two words on one frame: the later one is lit: %s" % sw)
    sw = rh.word_switches([0.0, 0.5], 0, 120, 60.0, 0, 30.0)
    ok(sw == [[0, 0], [15, 1]], "a 30 fps template on a 60 fps timeline counts in ITS frames: %s" % sw)
    sw = rh.word_switches([0.5, 1.0], 108015, 30, 30.0, 108000)
    ok(sw == [[0, 0], [15, 1]], "the timeline's start frame is honoured: %s" % sw)

    text, sw = "THE QUICK BROWN", [[0, 0], [15, 1], [36, 2]]
    got = [lit(text, sw, f) for f in (0, 14, 15, 35, 36, 99)]
    ok(got == ["THE", "THE", "QUICK", "QUICK", "BROWN", "BROWN"],
       "evaluated like Fusion: each word lit from its switch frame, never a frame early: %s" % got)
    bad = rh.switch_expr("Template", sw, 0).replace("time < 15", "time <= 15")
    ok(abs(lua_eval(bad, text, 15) - lua_eval(rh.switch_expr("Template", sw, 0), text, 15)) > 0.1,
       "calibration: an off-by-one switch evaluates differently at the switch frame (known-bad)")
    ok(lit("  HELLO   WORLD", [[0, 0], [5, 1]], 5) == "WORLD",
       "leading and doubled spaces do not shift the word")
    ok(lit("THE QUIKC BROWN", sw, 20) == "QUIKC",
       "the yellow follows the text as it is NOW: a typo fixed in the Inspector keeps its word")
    uni = "CAFÉ CRÈME BRÛLÉE"
    ok([lit(uni, [[0, 0], [5, 1], [9, 2]], f) for f in (0, 5, 9)] == ["CAFÉ", "CRÈME", "BRÛLÉE"],
       "accented text: Write On counts LETTERS, and so does the expression")
    for sample in ("THE QUICK BROWN", uni, "  HELLO   WORLD", "JUMPS"):
        words = sample.split()
        same = all(abs(lua_eval(rh.word_range("Template", n)[k], sample, 0)
                       - rh.word_fraction(sample, n)[k]) < 1e-12
                   for n in range(len(words)) for k in (0, 1))
        ok(same, "word_fraction (the read-back's expectation) = the Lua, on %a" % sample)

    real = rh._lua_chars
    rh._lua_chars = lambda s: "#" + s
    try:
        byte_frac = lua_eval(rh.word_range("Template", 2)[0], uni, 0)
    finally:
        rh._lua_chars = real
    ok(abs(byte_frac - rh.word_fraction(uni, 2)[0]) > 0.01,
       "known-bad: counting BYTES puts accented text's yellow off its word")

    lua = rh.highlight_lua("Template", [[0, 0], [9, 1]])
    ok('comp:AddTool("TextPlus"' in lua and "LoadSettings(t:SaveSettings())" in lua
       and 'SetExpression("Template." .. id)' in lua,
       "the Highlight is a Text+ copied from the Template, layout inputs linked to it")
    ok(all(" %s = true" % k in lua for k in ("Red", "Green", "Blue", "Alpha", "Start", "End")),
       "...except its colour and its own Write On range")
    ok("h.Red1 = 1; h.Green1 = 0.8666667; h.Blue1 = 0" in lua
       and 'for k = 2, 8 do pcall(function() h["Enabled" .. k] = 0 end) end' in lua,
       "yellow 255/221/0, every other shading element (outline, shadow) off")
    ok('comp:FindTool("MediaOut1").Input = m.Output' in lua and "m.Background = t.Output" in lua,
       "a Merge puts the Highlight over the Template and feeds the output")
    off = rh.highlight_lua("Template", None)
    ok("if false then" in off and "SetExpression([==[0]==])" in off,
       "style off: nothing is built, a Highlight already there is silenced")
    ok(raises(rh.highlight_lua, "Text 1", [[0, 0]]),
       "a tool name an expression cannot refer to is refused, not sent")


def lit_on(comp, frame):
    h = comp.tools[rh.HIGHLIGHT_TOOL]
    text = comp.tool.inputs["StyledText"]
    s, e = h.GetInput("Start", frame), h.GetInput("End", frame)
    return text[int(round(s * len(text))):int(round(e * len(text)))]


def check_place_highlight(workdir):
    # The fake's slowest comp settles after 3 reads (~0.1 s); the cases that must
    # FAIL would otherwise each sit out the live 3 s wait.
    rh.HIGHLIGHT_WAIT = 0.5
    tl, pool, resolve = world()
    r = rh.ac_place(resolve, manifest(workdir, WORDS, style=HIGHLIGHT_STYLE), -1)
    row = tl.video.get(3, [])
    notes = r.get("notes", [])
    ok(r.get("ok") and any("Yellow spoken word: 4 of 4" in n for n in notes),
       "highlight on: every caption read back with its yellow word (%s)" % (r.get("error") or notes[-1:]))
    ok(all(it.comp.mediaout.source is it.comp.tools.get(rh.HIGHLIGHT_MERGE) for it in row),
       "every caption's output is the Merge of Highlight over Template")
    got = [lit_on(row[0].comp, f) for f in (0, 8, 9, 20)] + \
          [lit_on(row[3].comp, f) for f in (0, 14, 15, 30)]
    ok(got == ["THE", "THE", "QUICK", "QUICK", "CAFÉ", "CAFÉ", "CRÈME", "BRÛLÉE"],
       "the yellow word moves on the frames its words are said: %s" % got)
    size = row[0].comp.tool.inputs["Size"]
    ok(abs(size - 68 / float(tl.height)) < 1e-9,
       "the caption's own Text+ gets the height-based Size")

    tl, pool, resolve = world(template_with(lag=3))
    r = rh.ac_place(resolve, manifest(workdir, WORDS[:2], style=HIGHLIGHT_STYLE), -1)
    ok(any("2 of 2" in n for n in r.get("notes", [])),
       "a comp whose Lua finishes after Execute returns is waited for, not misreported")
    tl, pool, resolve = world(template_with(lag=3))
    rh.ac_place(resolve, manifest(workdir, WORDS[:1], style=dict(HIGHLIGHT_STYLE, highlight=False)), -1)
    comp = tl.video[3][0].comp
    comp.Execute(rh.highlight_lua("Template", [[0, 0], [9, 1]]))
    ok(rh.highlight_state(comp) != "",
       "calibration: read straight after Execute, a lagging comp is NOT yet right -- the wait matters")

    tl, pool, resolve = world(template_with(unwired=True))
    r = rh.ac_place(resolve, manifest(workdir, WORDS[:2], style=HIGHLIGHT_STYLE), -1)
    note = [n for n in r.get("notes", []) if "Yellow" in n]
    ok(r.get("ok") and note and "0 of 2" in note[0] and "not fed by the Highlight" in note[0],
       "a Highlight that never reaches the output is REPORTED, captions kept: %s" % note)

    real = rh.switch_expr
    rh.switch_expr = lambda t, s, w: real(t, s, w).replace("time < ", "time <= ")
    try:
        tl, pool, resolve = world()
        r = rh.ac_place(resolve, manifest(workdir, WORDS[:1], style=HIGHLIGHT_STYLE), -1)
    finally:
        rh.switch_expr = real
    note = [n for n in r.get("notes", []) if "Yellow" in n]
    ok(note and "0 of 1" in note[0] and "frame 9" in note[0],
       "known-bad: a yellow word a frame late is caught by the read-back: %s" % note)

    real = rh._lua_chars
    rh._lua_chars = lambda s: "#" + s
    try:
        tl, pool, resolve = world()
        r = rh.ac_place(resolve, manifest(workdir, WORDS[3:], style=HIGHLIGHT_STYLE), -1)
    finally:
        rh._lua_chars = real
    note = [n for n in r.get("notes", []) if "Yellow" in n]
    ok(note and "0 of 1" in note[0],
       "known-bad: byte-counted accents are caught by the read-back: %s" % note)

    tl, pool, resolve = world()
    r = rh.ac_place(resolve, manifest(workdir, ITEMS[:1], style=HIGHLIGHT_STYLE), -1)
    note = [n for n in r.get("notes", []) if "Yellow" in n]
    ok(note and "no word times" in note[0], "a manifest without word times says so: %s" % note)

    tl, pool, resolve = world(template_with(carried=True))
    r = rh.ac_place(resolve, manifest(workdir, WORDS[:1], style=dict(HIGHLIGHT_STYLE, highlight=False)), -1)
    comp = tl.video[3][0].comp
    ok(comp.tools[rh.HIGHLIGHT_TOOL].exprs == {"Start": "0", "End": "0"}
       and not any("Yellow" in n for n in r.get("notes", [])),
       "highlight off + a template carrying a Highlight: it is silenced, not left on a stale word")
    tl, pool, resolve = world(template_with(carried=True))
    r = rh.ac_place(resolve, manifest(workdir, WORDS[:1], style=HIGHLIGHT_STYLE), -1)
    comp = tl.video[3][0].comp
    ok([lit_on(comp, f) for f in (0, 9)] == ["THE", "QUICK"] and len(comp.lua) == 1,
       "highlight on + a carried Highlight: re-timed in place, no second one built")

    tl, pool, resolve = world()
    r = rh.ac_place(resolve, manifest(workdir, WORDS[:2]), -1)
    ok(r.get("ok") and all(rh.HIGHLIGHT_TOOL not in it.comp.tools for it in tl.video[3])
       and not any(it.comp.lua for it in tl.video[3]),
       "highlight off (the default): no Lua runs, captions are plain Text+")


# ---------------------------------------------------------------------------
# 2. placement against the fake
# ---------------------------------------------------------------------------

def steady_view(tl):
    spots = {tl.GetCurrentTimecode() for _ in range(2 * SLIPS["reads"])}
    return spots.pop() if len(spots) == 1 else sorted(spots, key=str), tl.GetMarkInOut()


def complaints(reply):
    return [n for n in reply.get("notes", []) if "did not put the playhead" in n]


def check_view(workdir):
    rh.RENDER_POLL, rh.VIEW_POLL = 0.01, 0.002
    rh.AFTER_RENDER, rh.AFTER_PLACING = rh.Settling(2, 0.05), rh.Settling(0.2, 0)
    folder = os.path.join(workdir, "view")
    jobs = (("placing", lambda resolve: rh.ac_place(resolve, manifest(workdir, ITEMS), -1)),
            ("rendering the voices", lambda resolve: rh.ac_render_voices(resolve, folder, [1])),
            ("rendering the timeline", lambda resolve: rh.ac_render_audio(resolve, folder + "/a.wav")))
    marks = {"video": {"in": 10, "out": 99}, "audio": {"in": 20}}
    tl = Timeline()
    tl.marks = {"video": {"in": 1, "out": 5}, "audio": {"in": 1, "out": 5}}
    rh.set_view(tl, ("01:00:00:00", {"video": (10, None), "audio": (None, None)}))
    ok(tl.marks == {"video": {"in": 10}, "audio": {}}, "marks that were not there before are taken away again: %s" % tl.marks)
    for name, job in jobs:
        for page in ("edit", "color", "fusion", "deliver"):
            tl, pool, resolve = two_voices()
            tl.tc, resolve.page = "01:00:07:12", page
            tl.marks = {kind: dict(ends) for kind, ends in marks.items()}
            r = job(resolve)
            left_on, resolve.page = resolve.page, "edit"
            seen = steady_view(tl)
            ok(r.get("ok") and not complaints(r) and left_on == page and seen == ("01:00:07:12", marks),
               "%s from the %s page: page, playhead and marks are as before, also a lone In: %s %s %s"
               % (name, page, r.get("error", "ok"), left_on, seen))
        tl, pool, resolve = two_voices()
        tl.tc, tl.frozen = "01:00:07:12", True
        r = job(resolve)
        ok(r.get("ok") and complaints(r), "%s: a playhead that will not go back is said, and is no error (known-bad)" % name)


def check_place(workdir):
    tl, pool, resolve = world()
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), -1)
    ok(r.get("ok") and r.get("trackIndex") == 2 and tl.GetTrackCount("video") == 3,
       "New track: a track is added and the reply names it (%s)" % r.get("error", "ok"))
    row = tl.video.get(3, [])
    ok([(it.start, it.length) for it in row] == [(108015, 21), (108036, 24), (108075, 18)],
       "every caption sits on its planned frames")
    ok([it.comp.tool.inputs["StyledText"] for it in row] == [i["text"] for i in ITEMS],
       "every caption holds its own text, in order")
    ok(all(it.comp.depth == 0 for it in row), "every comp lock is released")
    ok(any("Text+ now holds" in n for n in r.get("notes", [])),
       "the reply reports what the Text+ HOLDS, read back")
    ok(not any("off their planned" in n for n in r.get("notes", [])),
       "on time -> no timing complaint (known-good for the read-back)")

    tl, pool, resolve = world(late=1)
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), -1)
    ok(any("off their planned" in n for n in r.get("notes", [])),
       "a clip Resolve put a frame late is REPORTED (known-bad for the read-back)")

    tl, pool, resolve = world()
    before = list(tl.video[1])
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), 0)
    ok(not r.get("ok") and "never cleared" in r.get("error", ""),
       "a track holding footage is refused, not cleared")
    ok(tl.video[1] == before, "...and the footage is untouched")

    tl, pool, resolve = world()
    tl.video[2] = [caption(108000, 10), caption(108010, 10)]
    old = list(tl.video[2])
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), 1)
    ok(r.get("ok") and not any(it in tl.video[2] for it in old) and len(tl.video[2]) == 3,
       "a track of captions is replaced by the new ones")

    tl, pool, resolve = world()
    first = rh.ac_place(resolve, manifest(workdir, ITEMS[:1]), -1)
    ok(all(it.comp.GetData(rh.CAPTION_MARK) for it in tl.video[3]),
       "every caption the panel places carries the mark, read back")
    again = rh.ac_place(resolve, manifest(workdir, ITEMS), first.get("trackIndex"))
    ok(again.get("ok") and len(tl.video[3]) == 3 and tl.GetTrackCount("video") == 3,
       "Preview, then Generate on the SAME track: the panel replaces its own clip (%s) -- "
       "refused before 10-15, when a title copy's missing pool item made nothing a caption"
       % (again.get("error") or "ok"))
    c = rh.ac_context(resolve)
    ok(c["tracks"][2]["keep"] == 0 and "will be replaced" in c["tracks"][2]["note"],
       "...and the context offers that track as captions: %s" % c["tracks"][2]["note"])

    tl, pool, resolve = world()
    hand = [caption(108000, 10, marked=False), caption(108010, 10, marked=False)]
    tl.video[2] = list(hand)
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), 1)
    ok(not r.get("ok") and tl.video[2] == hand,
       "captions made by hand or by another tool (unmarked) are never cleared (known-bad)")

    tl, pool, resolve = world()
    card = Item(108000, 60, pool=None, comp=Comp(Tool()), name="Fusion Composition")
    tl.video[2] = [caption(108100, 10), card]
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), 1)
    ok(not r.get("ok") and card in tl.video[2] and len(tl.video[2]) == 2,
       "a Fusion title card (a Text+ that is not a Media Pool title) blocks the clear")
    c = rh.ac_context(resolve)
    ok([t["keep"] for t in c["tracks"]] == [1, 1],
       "...and the context counts it as a clip the panel keeps, so the track is not offered")

    tl, pool, resolve = world()
    tl.locks.add(2)
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), 1)
    ok(r.get("ok") and tl.lock_log == [(2, False), (2, True)],
       "a locked track is unlocked for the append and locked again (%s)" % tl.lock_log)

    tl, pool, resolve = world(dead_batch=True)
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), -1)
    ok(r.get("ok") and len(tl.video[3]) == 3 and pool.calls == 1 + len(ITEMS),
       "a batch that comes back dead is retried one caption at a time")

    tl, pool, resolve = world(refuse={108036})
    tracks_before = tl.GetTrackCount("video")
    r = rh.ac_place(resolve, manifest(workdir, ITEMS), -1)
    ok(not r.get("ok") and "caption 2 of 3" in r.get("error", "") and "BROWN FOX" in r.get("error", ""),
       "a refused caption fails the run and NAMES it: %s" % r.get("error"))
    ok(tl.GetTrackCount("video") == tracks_before and r.get("rolledBack") == 1,
       "...the placed one is rolled back and the track made for the run removed")

    tl, pool, resolve = world()
    r = rh.ac_place(resolve, manifest(workdir, ITEMS, target="mogrt"), -1)
    ok(not r.get("ok") and tl.GetTrackCount("video") == 2,
       "a Premiere manifest is refused before anything is touched")

    keys = ("startFrame", "endFrame", "recordFrame", "trackIndex")
    tl, pool, resolve = world()
    bad = [{"mediaPoolItem": TEMPLATE, "startFrame": 0, "endFrame": 20.5, "mediaType": 1,
            "trackIndex": 2, "recordFrame": 108000}]
    ok(pool.AppendToTimeline(bad) is None and all(k in bad[0] for k in keys),
       "calibration: the fake sinks a batch holding one float frame, as Resolve 21 does")

    tl, pool, resolve = world()
    tl.tc = "01:00:01:00"
    c = rh.ac_context(resolve)
    notes = dict((t["name"], t["note"]) for t in c["tracks"])
    ok("never cleared" in notes["V1"] and notes["V2"] == " (empty)",
       "context labels the footage track and the empty one: %s" % notes)
    sel = c.get("selectedClip") or {}
    ok(sel.get("path") == "D:/rec/take1.mp4" and abs(sel.get("in", -1) - 3.0) < 1e-9
       and abs(sel.get("start", -1)) < 1e-9 and sel.get("kind") == "audio",
       "clip under the playhead: the audio clip, its trim from GetLeftOffset (%s)" % sel)
    ok(c.get("srtDir") == "D:/rec", "the .srt goes beside the footage")
    picture = PoolItem("logo.png", {"Type": "Still", "File Path": "D:\\pics\\logo.png", "FPS": "30.000"}, "pic-1")
    tl.video[1].insert(0, Item(107000, 150, pool=picture, name="logo.png"))
    ok(rh.ac_context(resolve).get("srtDir") == "D:/rec", "...also when the timeline opens on a picture from another folder")


WHITE, PINK, YELLOW = [1, 1, 1], [1, 0.41, 0.71], [1, 0.8667, 0]
VOICES = [{"name": "Ann", "track": 1, "fill": WHITE, "spoken": YELLOW},
          {"name": "Ben", "track": 3, "fill": PINK, "spoken": WHITE}]


def two_voices(**pool_args):
    tl, pool, resolve = world(**pool_args)
    tl.audio[2] = [Item(108000, 3600, pool=FOOTAGE, name="music")]
    tl.audio[3] = [Item(108000, 3600, pool=FOOTAGE, name="ben")]
    tl.audio[4] = []
    tl.names["audio", 1], tl.names["audio", 3] = "Ann", "Ben"
    tl.muted = {("audio", 2)}
    return tl, pool, resolve


def said(voice, text, t0, t1, stops=False):
    count = len(text.split())
    return {"voice": voice, "text": text, "t0": t0, "t1": t1, "said": t1, "stops": stops,
            "starts": [round(t0 + k * (t1 - t0) / count, 3) for k in range(count)]}


def voices_manifest(workdir, captions):
    class Job(object):
        fps, template, height = 30.0, "mp:tpl-1", 1920
    Job.workdir = tempfile.mkdtemp(dir=workdir)
    style, budget = run_job.resolve_style_textplus(1080, 1920, "Arial Black", 6.3, True, 10.5, True)
    path, items = run_job.build_textplus(Job, turns.share_the_screen(captions), style, budget,
                                         (0.5, 0.57), 0.0, float("inf"), VOICES)
    return path, items


def preview_manifest(workdir, voices=None):
    folder = tempfile.mkdtemp(dir=workdir)
    more = []
    if voices:
        more = ["--voices", os.path.join(folder, "voices.json")]
        with open(more[1], "w", encoding="utf-8") as f:
            json.dump(voices, f)
    out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "preview_clip.py"), "--target", "textplus",
                          "--template", "mp:tpl-1", "--width", "1080", "--height", "1920", "--font", "Arial Black",
                          "--workdir", folder, "--at", "1"] + more, capture_output=True, text=True)
    return json.loads(out.stdout)["manifest"]


def texts_on(tl):
    return {t: [it.comp.tool.inputs["StyledText"] for it in row] for t, row in tl.video.items() if t > 2}


def check_tracks(workdir):
    whole, by_voice = manifest(workdir, ITEMS), voices_manifest(workdir, [said(0, "WELL", 0.5, 1.2, True),
                                                                          said(1, "NO WAY", 1.5, 2.2, True)])[0]
    spoken = [i["text"] for i in ITEMS]
    tl, pool, resolve = two_voices()
    ok(rh.ac_context(resolve)["usualTrack"] == 1, "an empty track on top is the usual place for captions")
    tl.DeleteTrack("video", 2)
    ok(rh.ac_context(resolve)["usualTrack"] == -1, "with footage on top it is a new track")
    tl.AddTrack("video")
    rh.ac_place(resolve, by_voice, -1)
    ok(rh.ac_context(resolve)["usualTrack"] == -1, "a voice's finished captions are never the usual place (known-bad)")
    placed = rh.ac_place(resolve, whole, rh.ac_context(resolve)["usualTrack"])
    ok(texts_on(tl) == {3: ["WELL"], 4: ["NO WAY"], 5: spoken}, "...so a run on the whole timeline leaves them: %s" % texts_on(tl))
    ok(rh.ac_context(resolve)["usualTrack"] == placed["trackIndex"] == 4, "the whole timeline's own captions are, for its next run")
    for name, usual in (("Video 5", 4), ("Subtitles, corrected", -1), ("Captions", 4)):
        tl.names["video", 5] = name
        ok(rh.ac_context(resolve)["usualTrack"] == usual, "captions on a track called %r: %s" % (name, "a new track is proposed" if usual < 0 else "replaced by the next run"))

    preview = rh.ac_place(resolve, preview_manifest(workdir), 4)
    ok(preview["track"] == "V6" and preview["trackIndex"] == -1 and texts_on(tl)[5] == spoken and len(tl.video[6]) == 1,
       "a preview never lands on the chosen captions, it gets its own track: %s" % preview["track"])
    ok(rh.ac_context(resolve)["usualTrack"] == 4, "...and is not taken for them")
    tl.AddTrack("video")
    again = rh.ac_place(resolve, manifest(workdir, ITEMS[:1]), 6)
    ok(again.get("track") == "V6" and texts_on(tl) == {3: ["WELL"], 4: ["NO WAY"], 5: spoken, 6: spoken[:1]},
       "the next run removes the preview and still finds a chosen track above it: %s" % texts_on(tl))
    rh.ac_place(resolve, preview_manifest(workdir), -1)
    onto = rh.ac_place(resolve, manifest(workdir, ITEMS[:2]), 6)
    ok(onto.get("track") == "V7" and texts_on(tl)[7] == spoken[:2] and tl.GetTrackName("video", 7) == "Captions",
       "with the preview itself chosen the captions go to a new track: %s" % onto.get("track"))


def message_of(call, *args):
    try:
        call(*args)
    except rh.HostError as e:
        return str(e)
    return ""


def check_voices(workdir):
    tl, pool, resolve = two_voices()
    sounds = rh.ac_context(resolve)["sounds"]
    ok([(s["track"], s["name"], s["captions"]) for s in sounds] == [(1, "Ann", 0), (2, "A2", 0), (3, "Ben", 0)],
       "context lists the audio tracks that hold sound, by their own names: %s" % sounds)

    folder = os.path.join(workdir, "voices")
    rh.RENDER_POLL = 0.01
    r = rh.ac_render_voices(resolve, folder, [1, 3])
    project = resolve.project
    ok(r.get("ok") and project.heard == [[1], [3]] and [os.path.basename(p) for p in r["paths"]]
       == ["voice_1.wav", "voice_3.wav"], "each voice is rendered with every other track muted: %s" % project.heard)
    ok(tl.muted == {("audio", 2)} and resolve.page == "edit" and project.jobs == []
       and project.presets == ["Audio Only"],
       "...and mutes, page, render queue and presets are back as they were")
    project.renders = 3
    ok(raises(rh.ac_render_voices, resolve, folder, [1, 3]) and tl.muted == {("audio", 2)}
       and project.jobs == [] and resolve.page == "edit",
       "a render that fails half-way still unmutes every track")
    tl.stuck = True
    ok(raises(rh.ac_render_voices, resolve, folder, [1]) and len(project.heard) == 3,
       "tracks that will not mute stop the run: a mix is never captioned as one voice (known-bad)")
    tl.stuck, project.renders, project.breaks = False, 99, True
    ok("Failed" in message_of(rh.ac_render_voices, resolve, folder, [1]) and tl.muted == {("audio", 2)},
       "a render that breaks off is an error, not a short voice, and the mutes come back")
    project.breaks, project.jams = False, True
    told = message_of(rh.ac_render_voices, resolve, folder, [1])
    ok("audio track 3, 4" in told, "mutes that cannot be put back are named: %s" % told)

    talk = [said(0, "LOOK AT", 0.5, 1.2), said(0, "THIS", 1.2, 2.0, True), said(0, "WELL", 6.0, 6.5, True),
            said(1, "NO WAY", 1.5, 2.2), said(1, "REALLY", 2.2, 3.0, True), said(1, "YES", 4.0, 4.5, True)]
    path, items = voices_manifest(workdir, talk)
    places = [(i["text"], i.get("position", [0.5, 0.57])[1]) for i in items if i["voice"] == 1]
    step = run_job.ROW_HEIGHT * 121 / 1920.0
    ok(all("position" not in i for i in items if i["voice"] == 0)
       and all(abs(y - (0.57 - step * (text != "YES"))) < 1e-3 for text, y in places),
       "both talk: the second voice moves up a row for its whole sentence, then back down: %s" % places)

    tl, pool, resolve = two_voices()
    r = rh.ac_place(resolve, path, -1)
    rows = {t: [it.comp.tool.inputs["StyledText"] for it in tl.video[t]] for t in (3, 4)}
    ok(r.get("ok") and rows == {3: ["LOOK AT", "THIS", "WELL"], 4: ["NO WAY", "REALLY", "YES"]}
       and [tl.GetTrackName("video", t) for t in (3, 4)] == ["Ann captions", "Ben captions"],
       "each voice gets a track of its own, named after it: %s" % (r.get("error") or r.get("track")))
    fills = [tuple(tl.video[t][0].comp.tool.inputs["%s1" % c] for c in ("Red", "Green", "Blue")) for t in (3, 4)]
    ok(fills == [tuple(WHITE), tuple(PINK)], "...in its own colour: %s" % fills)
    lit = [tl.video[t][0].comp.lua[0] for t in (3, 4)]
    ok("h.Red1 = 1; h.Green1 = 0.8667; h.Blue1 = 0;" in lit[0] and "h.Red1 = 1; h.Green1 = 1; h.Blue1 = 1;" in lit[1],
       "...with its own colour for the spoken word")
    ok(any(n.startswith("Ben: Lit spoken word: 3 of 3") for n in r["notes"]),
       "...read back for each voice: %s" % [n for n in r["notes"] if "spoken" in n])

    waiting = [(s["name"], s["on"], s["captions"]) for s in rh.ac_context(resolve)["sounds"]]
    ok(waiting == [("Ann", "V3", 3), ("A2", "", 0), ("Ben", "V4", 3)],
       "context says which captions each voice's next run would replace: %s" % waiting)

    before = tl.video[3] + tl.video[4]
    r = rh.ac_place(resolve, voices_manifest(workdir, [c for c in talk if c["voice"] == 0])[0], -1)
    ok(r.get("ok") and tl.GetTrackCount("video") == 4 and len(tl.video[3]) == 3 and tl.video[4] == []
       and not any(it in tl.video[3] for it in before),
       "a second run replaces both tracks and adds none, also when a voice has gone quiet")

    tl, pool, resolve = two_voices()
    rh.ac_place(resolve, path, -1)
    finished = tl.video[3] + tl.video[4]
    previews = [rh.ac_place(resolve, preview_manifest(workdir, VOICES), -1) for _ in range(2)]
    ok([r.get("track") for r in previews] == ["V5", "V5"] and len(tl.video[5]) == 1
       and tl.video[3] + tl.video[4] == finished,
       "a preview gets a track of its own and leaves finished captions alone: %s" % [r.get("track") for r in previews])
    r = rh.ac_place(resolve, path, -1)
    ok(r.get("ok") and tl.GetTrackCount("video") == 4 and r["track"] == "V3 and V4",
       "...and the next run takes the preview away: %s" % r.get("track"))

    tl, pool, resolve = two_voices()
    tl.names["audio", 3] = "Ann"
    twins = [s["name"] for s in rh.ac_context(resolve)["sounds"]]
    ok(twins == ["Ann A1", "A2", "Ann A3"], "audio tracks with the same name stay apart: %s" % twins)

    tl, pool, resolve = two_voices()
    tl.AddTrack("video")
    tl.names["video", 3] = "Ann captions"
    tl.video[3] = [Item(108000, 60, pool=FOOTAGE)]
    r = rh.ac_place(resolve, path, -1)
    ok(r.get("ok") and len(tl.video[3]) == 1 and r["track"] == "V4 and V5",
       "a track with the right name that holds footage is left alone (%s)" % r.get("track"))

    tl, pool, resolve = two_voices(refuse={108000 + 45})
    r = rh.ac_place(resolve, path, -1)
    ok(not r.get("ok") and "NO WAY" in r.get("error", "") and tl.GetTrackCount("video") == 2
       and r.get("rolledBack") == 3, "a refused caption of the second voice takes both new tracks away again: %s"
       % r.get("error"))


# ---------------------------------------------------------------------------
# 3. the Resolve manifests
# ---------------------------------------------------------------------------

def check_manifests(workdir):
    style, budget = run_job.resolve_style_textplus(1080, 1920, "Arial Black", 10.7, True, 8.0)
    ok(style["font_size"] == 205 and abs(budget.limit - 1080 * run_job._POINT_TEXT_MARGIN) < 1e-6,
       "Resolve budget: 205 px over the frame width less the point-text margin")
    ok(style["stroke_width"] == style_mogrt.stroke_px(205, 8.0), "the outline px follows the size")
    ok(raises(run_job.resolve_style_textplus, 1080, 1920, None, 10.7),
       "no font -> refused before transcription (never a size we cannot measure)")

    class Job(object):
        fps, template = 30.0, "mp:tpl-1"
    Job.workdir = workdir
    chunks = [{"text": "HELLO", "t0": 1.0, "t1": 1.0},
              {"text": "PNEUMONOULTRAMICROSCOPIC", "t0": 2.0, "t1": 3.0}]
    path, items = run_job.build_textplus(Job, chunks, style, budget, None, 5.0, float("inf"))
    ok(items[0]["t0"] == 6.0 and items[0]["t1"] > items[0]["t0"],
       "times are offset to the timeline and never zero-length")
    ok("font_size" in items[1] and items[1]["font_size"] < style["font_size"]
       and "font_size" not in items[0], "only the over-wide caption is sized down")
    data = json.load(open(path, encoding="utf-8"))
    ok(data["target"] == "textplus" and data["template"] == "mp:tpl-1" and data["style"]["font"] == "Arial Black",
       "the manifest says it is for Resolve and carries the template reference")
    ok(data["style"]["highlight"] is False, "the highlight is OFF unless asked for")
    lit_style, _ = run_job.resolve_style_textplus(1920, 1080, "Arial Black", 6.3, True, 10.5, True)
    ok(lit_style["highlight"] is True and lit_style["font_size"] == 68 and lit_style["stroke_width"] == 7,
       "the yellow-word look at 1080p: 68 px, a 7 px outline, highlight on")

    import chunk as chunker
    words = [{"w": "hello", "t0": 1.0, "t1": 1.3}, {"w": " there", "t0": 1.4, "t1": 1.7},
             {"w": "...", "t0": 1.75, "t1": 1.8}]
    got = chunker.chunk_words(words, mode="line", case="upper")
    ok(len(got) == 1 and got[0]["text"].split() == ["HELLO", "THERE"]
       and got[0]["starts"] == [1.0, 1.4],
       "chunk starts: one per WORD OF THE TEXT, a punctuation-only word dropped with its "
       "text: %s" % [(c["text"], c["starts"]) for c in got])
    chunks = [dict(c, starts=[c["t0"]] * len(c["text"].split())) for c in chunks]
    path, items = run_job.build_textplus(Job, chunks, style, budget, None, 5.0, float("inf"))
    ok(items[0]["words"] == [6.0] and len(items[1]["words"]) == 1,
       "manifest word times are on the timeline's clock, like t0 and t1")

    out = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "preview_clip.py"),
                          "--target", "textplus", "--template", "mp:tpl-1", "--width", "1080",
                          "--height", "1920", "--font", "Arial Black", "--workdir", workdir,
                          "--at", "12.5", "--stroke", "on", "--highlight", "on"],
                         capture_output=True, text=True)
    try:
        d = json.loads(out.stdout)
        m = json.load(open(d["manifest"], encoding="utf-8"))
        it = m["items"][0]
        good = (m["target"] == "textplus" and it["t0"] == 12.5
                and it["t1"] == 15.5 and budget(it["text"])
                and d["stroke"].startswith("asked for"))
        lit_ok = (m["style"]["highlight"] is True and len(it["words"]) == len(it["text"].split())
                  and it["words"][0] == 12.5 and it["words"] == sorted(it["words"])
                  and it["words"][-1] < it["t1"])
    except Exception:
        good = lit_ok = False
    ok(good, "preview_clip --target textplus: one caption at the playhead, the longest that "
             "fits, outline reported as ASKED FOR (%s)" % (out.stderr.strip()[-120:] or "ok"))
    ok(lit_ok, "preview_clip --highlight on: its words take turns across the preview, so the "
               "yellow word is seen moving")


# ---------------------------------------------------------------------------
# 4. the JS bridge
# ---------------------------------------------------------------------------

def check_bridge():
    js = open(MAIN_JS, encoding="utf-8").read()
    listed = re.search(r"var HOST_CALLS = \[(.*?)\];", js, re.S)
    names = set(re.findall(r"'(ac\w+)'", listed.group(1))) if listed else set()
    sent = set(re.findall(r"host\(\s*'(ac\w+)\s*\(", js))
    ok(bool(names) and sent <= names,
       "every host() call main.js makes is in HOST_CALLS (missing: %s)" % sorted(sent - names))
    ok(names == set(rh.CALLS), "HOST_CALLS and resolve_host.CALLS name the same calls "
                               "(%s)" % sorted(names ^ set(rh.CALLS)))
    cscript = shutil.which("cscript")
    if not cscript:
        ok(False, "cscript (Windows Script Host) not found -- the JS parser is unchecked")
        return
    proc = subprocess.run([cscript, "//nologo", "//E:jscript", HARNESS, MAIN_JS],
                          capture_output=True, text=True)
    for line in proc.stdout.splitlines():
        print("      js: " + line)
    # cscript exits 0 on a JScript runtime error (01_traps.md 48.4), so the
    # summary line is required, not just the exit code.
    ok(proc.returncode == 0 and re.search(r"\d+ passed, 0 failed", proc.stdout),
       "main.js parseHostCall under JScript")


def check_pipe():
    """The real process boundary, without Resolve: an unknown call is refused
    before anything connects, and its NAME comes back in the error -- so a name
    holding non-ASCII text proves the payload survived stdin, the PYTHONHOME
    re-run and the reply. Sent as raw UTF-8, which is what JSON.stringify in
    Electron produces. Piped stdin used to decode with the Windows code page:
    "ü" came back as "Ã¼", and a CJK character did not decode at all (review,
    10-10)."""
    name = u"acJürgen字"
    proc = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "resolve_host.py")],
                          input=json.dumps({"call": name, "args": []},
                                           ensure_ascii=False).encode("utf-8"),
                          capture_output=True, timeout=120)
    try:
        reply = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    except Exception:
        reply = {}
    # %a, not %r: this file's output must stay ASCII, because check_all reads it
    # back in the console's code page.
    ok(name in (reply.get("error") or ""),
       "non-ASCII text survives the pipe and the re-run: %a" % (reply.get("error") or
                                                             proc.stderr[-200:]))


def main():
    workdir = tempfile.mkdtemp(prefix="autocaption_check_")
    try:
        check_pure()
        check_view(workdir)
        check_place(workdir)
        check_place_highlight(workdir)
        check_voices(workdir)
        check_tracks(workdir)
        check_manifests(workdir)
        check_bridge()
        check_pipe()
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    print("\n%d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
