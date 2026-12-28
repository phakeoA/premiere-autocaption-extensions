/* AutoCaption host script - Premiere Pro 14.x (ExtendScript / ES3).

   Each caption is its own Motion Graphics clip, so a wrong word is fixed by
   double-clicking it in Premiere and retyping. Text and duration are baked into
   each template by tools/style_mogrt.py before placement.

   🔻 THE BUG THAT COST THIS PROJECT THE MOST TIME, named by a one-click bisect:
   a script-placed template renders fine untouched, and goes INVISIBLE the moment
   the text is written with setValue() on "Source Text". That property is a
   structured text document, not a string -- hence the stray character the
   unwritten value read back as. A bare string gets stored, getValue() echoes it
   back, and the renderer cannot lay it out, so the clip draws nothing.
   ⛔ NEVER call setValue on Source Text on 14.1. Bake the text into
   definition.json's clientControls instead, where duration already works.

   The old acBisect() is gone: tools/style_matrix.py supersedes it, isolating more
   variables and writing none of them with setValue. Three of acBisect's four
   cells used exactly the call this file warns against.

   Measured facts that still apply on 14.1:
     - TrackItem has no setName, so a placed clip cannot be tagged. The panel
       therefore OWNS a whole track; clearing it is the only reliable identity.
     - exportAsMediaDirect needs a NATIVE (backslash) path from File().fsName,
       even though File() itself accepts forward slashes.
     - ES3: no JSON object, and `native` is a reserved word. Run
       tools/check_jsx.py after editing; a Chrome parser will not catch either. */

var AC_WAV_PRESET = "C:/Program Files/Adobe/Adobe Premiere Pro 2020/MediaIO/systempresets/3F3F3F3F_57415645/Waveform Audio 48kHz 16-bit.epr";
var AC_TICKS_PER_SECOND = 254016000000;

/* ---- minimal JSON out (ExtendScript ES3 has no JSON object) -------------- */

function acEsc(s) {
    s = String(s);
    s = s.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
    s = s.replace(/[\r\n]+/g, " ");
    return s;
}

function acFail(msg) { return '{"ok":false,"error":"' + acEsc(msg) + '"}'; }

function acSeq() {
    try { return app.project.activeSequence; } catch (e) { return null; }
}

function acNative(p) {
    return new File(p).fsName;
}

/* Seconds -> the ticks STRING importMGT wants (02_premiere_api.md: it refuses a
   Time object).

   ⛔ THIS FUNCTION WAS MISSING. acPlace() called it and nothing defined it, so
   every placement threw "acTicks is undefined", was swallowed by the try/catch
   around importMGT, and came back as "Placing caption 1 of N failed" with a full
   rollback. Generate and the diagnostics strip were both dead end to end.
   Three checkers passed the whole time: check_jsx.py lints ES3 syntax, not
   symbols. tools/check_jsx.py now also resolves ac* calls -- see that file.

   `ticksPerFrame` is seq.timebase, an exact integer (fps = ticks/sec ÷ timebase),
   so snapping here is integer arithmetic with no float drift. Premiere snaps the
   start to the frame grid regardless -- acTicks(2.0) at 29.97 landed at 2.002 s
   (01_traps.md) -- so doing it here means the clip starts on the frame we chose
   rather than wherever the snap lands, and consecutive captions cannot overlap
   by a part-frame. */
function acTicks(seconds, ticksPerFrame) {
    var frames = Math.round(seconds * AC_TICKS_PER_SECOND / ticksPerFrame);
    if (!(frames > 0)) frames = 0;          // also catches NaN
    return String(frames * ticksPerFrame);
}

/* ---- the selected TIMELINE clip ------------------------------------------ *

   ⛔ THIS USED TO READ THE PROJECT PANEL, AND THAT WAS A CORRECTNESS BUG.
   getProjectViewSelection() hands back a project ITEM, whose media path is the
   whole source file. The transcript was therefore timed from the start of that
   FILE while acPlace() places every caption at raw sequence time -- which agree
   only for a clip sitting at 00:00:00:00, untrimmed. A clip dropped 5 s into the
   sequence put every caption 5 s early, and a project item cannot even say where
   it was dropped, or how many times.

   A TIMELINE clip knows both numbers, so ask it instead:

       heard at  =  clip.start + (media time - clip.inPoint)

   so the offset is (start - inPoint), and only media between inPoint and
   outPoint is audible at all -- captions outside that range belong to audio the
   edit has trimmed away and must be dropped, not placed.

   Audio tracks are searched first: captioning follows the voice, and a selected
   audio clip is the more specific intent when both are selected by a linked
   selection.                                                                  */

function acClipSeconds(value) {
    // Time objects expose .seconds; some builds hand back a string. Number()
    // covers both, and NaN is rejected by the caller rather than propagating
    // into a placement time.
    try { return Number(value.seconds); } catch (e) { return NaN; }
}

function acSelectedClip(seq) {
    var pools = [seq.audioTracks, seq.videoTracks];
    for (var p = 0; p < pools.length; p++) {
        var tracks = pools[p];
        var n = 0;
        try { n = tracks.numTracks; } catch (e) { continue; }
        for (var t = 0; t < n; t++) {
            var clips;
            try { clips = tracks[t].clips; } catch (e) { continue; }
            for (var c = 0; c < clips.numItems; c++) {
                var it = clips[c];
                var selected = false;
                try { selected = it.isSelected(); } catch (e) { selected = false; }
                if (!selected) continue;

                var path = "";
                try {
                    if (it.projectItem && it.projectItem.getMediaPath)
                        path = it.projectItem.getMediaPath();
                } catch (e) { path = ""; }
                if (!path) continue;

                var start = acClipSeconds(it.start);
                var inPoint = acClipSeconds(it.inPoint);
                var outPoint = acClipSeconds(it.outPoint);
                // A clip whose numbers cannot be read is worse than no clip: it
                // would place captions at an offset of NaN, i.e. at zero.
                if (!(start >= 0) || !(inPoint >= 0) || !(outPoint > inPoint)) continue;

                var nm = "";
                try { nm = it.name; } catch (e) {}
                return '{"path":"' + acEsc(path) + '","name":"' + acEsc(nm) +
                       '","start":' + start + ',"in":' + inPoint +
                       ',"out":' + outPoint +
                       ',"kind":"' + (p === 0 ? "audio" : "video") + '"}';
            }
        }
    }
    return "";
}

/* Playhead position in seconds, or -1 if this build will not say.

   ⚠️ `getPlayerPosition` IS in ScriptLayerPPro.dll -- calibrated against
   `createCaptionTrack`, which is known-absent and greps to 0, and against
   `importMGT`/`activeSequence`, which are known-present. But this DLL has LIED
   TWICE (`02_premiere_api.md`): `getMGTComponent` and `setEndTime` are both
   present as symbols and neither is usable. So the symbol is a reason to TRY it,
   never a reason to assume it worked.

   -1 means "unknown", and the panel places the preview at 0 and says so. A
   silent 0 would look like a playhead at the start of the sequence. */
function acPlayhead() {
    var seq = acSeq();
    if (!seq) return -1;
    try {
        var t = seq.getPlayerPosition();
        var s = Number(t.seconds);
        return (s >= 0) ? s : -1;
    } catch (e) {
        return -1;
    }
}

function acPlayheadJSON() {
    return '{"ok":true,"seconds":' + acPlayhead() + "}";
}

/* ---- context ------------------------------------------------------------- */

function acContext() {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open. Open one and try again.");

    var fps = AC_TICKS_PER_SECOND / seq.timebase;
    var tracks = [];
    for (var i = 0; i < seq.videoTracks.numTracks; i++) {
        var n = 0;
        try { n = seq.videoTracks[i].clips.numItems; } catch (e) {}
        tracks.push('{"index":' + i + ',"name":"V' + (i + 1) + '","clips":' + n + "}");
    }

    var picked = acSelectedClip(seq);

    var projPath = "";
    try { projPath = app.project.path; } catch (e) {}

    var dur = 0;
    try { dur = seq.end / AC_TICKS_PER_SECOND; } catch (e) {}

    return '{"ok":true,"sequence":"' + acEsc(seq.name) + '"' +
           ',"fps":' + fps +
           ',"width":' + seq.frameSizeHorizontal +
           ',"height":' + seq.frameSizeVertical +
           ',"duration":' + dur +
           ',"projectPath":"' + acEsc(projPath) + '"' +
           ',"selectedClip":' + (picked ? picked : "null") +
           ',"tracks":[' + tracks.join(",") + "]}";
}

/* ---- audio mixdown so an EDITED timeline can be captioned ---------------- */

function acFindWavPreset() {
    var f = new File(AC_WAV_PRESET);
    if (f.exists) return f.fsName;
    var roots = [
        "C:/Program Files/Adobe/Adobe Premiere Pro 2020/MediaIO/systempresets/3F3F3F3F_57415645",
        "C:/Program Files/Adobe/Adobe Media Encoder 2021/MediaIO/systempresets/3F3F3F3F_57415645"
    ];
    for (var i = 0; i < roots.length; i++) {
        var dir = new Folder(roots[i]);
        if (!dir.exists) continue;
        var eprs = dir.getFiles("*.epr");
        if (eprs.length) return eprs[0].fsName;
    }
    return null;
}

function acRenderAudio(outPath) {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    var preset = acFindWavPreset();
    if (!preset) return acFail("No WAV export preset found. Use Source = Selected clip instead.");
    try {
        // 0 = entire sequence, ignoring in/out points and work area.
        var ret = seq.exportAsMediaDirect(acNative(outPath), preset, 0);
        if (!new File(outPath).exists)
            return acFail("Audio export failed: " + ret);
        return '{"ok":true,"path":"' + acEsc(outPath) + '"}';
    } catch (e) {
        return acFail("Audio export threw: " + e.toString());
    }
}

function acRenderVoices() {
    return acFail("A colour for each voice works in DaVinci Resolve only.");
}

/* ---- track ownership ----------------------------------------------------- */

function acClearTrack(trackIndex) {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    /* Negated form so NaN is REJECTED. `NaN < 0` and `NaN >= n` are both false,
       so the positive form admits it and indexes videoTracks[NaN]. Every other
       numeric guard in this file is already written this way; this was the one
       that was not. */
    if (!(trackIndex >= 0) || !(trackIndex < seq.videoTracks.numTracks))
        return acFail("Track V" + (trackIndex + 1) + " does not exist.");

    var clips = seq.videoTracks[trackIndex].clips;
    var before = clips.numItems, removed = 0;
    for (var i = clips.numItems - 1; i >= 0; i--) {
        try { clips[i].remove(false, false); removed++; }
        catch (e) { break; }
    }
    return '{"ok":true,"removed":' + removed + ',"before":' + before + "}";
}

/* ---- place the overlay --------------------------------------------------- */

function acRootCount() {
    try { return app.project.rootItem.children.numItems; } catch (e) { return -1; }
}

/* ---- editable caption clips --------------------------------------------- *
   Each caption is its own Motion Graphics clip, so a wrong word is fixed by
   double-clicking it in Premiere and typing. That is the whole reason for this
   path over a flattened overlay.

   🔻 THE BUG THAT WASTED THE MOST TIME, NAMED BY A ONE-CLICK BISECT:
   a script-placed template renders fine untouched, and goes INVISIBLE the moment
   the text is written with setValue() on "Source Text". That property is a
   structured text document, not a string -- hence the stray character the
   unwritten value read back as. A bare string is stored, getValue() echoes it
   back, and the renderer cannot lay it out, so the clip draws nothing.
   The text is therefore baked into each template's definition.json instead.
   ⛔ NEVER call setValue on Source Text on 14.1.                              */

function acRollback(placed, why) {
    var undone = 0;
    for (var i = placed.length - 1; i >= 0; i--) {
        try { placed[i].remove(false, false); undone++; } catch (e) {}
    }
    return '{"ok":false,"error":"' + acEsc(why) + '","rolledBack":' + undone + "}";
}

function acPlace(manifestPath, trackIndex) {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    /* Negated form so NaN is REJECTED. `NaN < 0` and `NaN >= n` are both false,
       so the positive form admits it and indexes videoTracks[NaN]. Every other
       numeric guard in this file is already written this way; this was the one
       that was not. */
    if (!(trackIndex >= 0) || !(trackIndex < seq.videoTracks.numTracks))
        return acFail("Track V" + (trackIndex + 1) + " does not exist.");

    var f = new File(manifestPath);
    if (!f.exists) return acFail("Manifest not found: " + manifestPath);

    var data;
    try {
        f.open("r");
        var raw = f.read();
        f.close();
        data = eval("(" + raw + ")");   // our own file, written seconds ago
    } catch (e) {
        return acFail("Could not read manifest: " + e.toString());
    }
    if (!data || !data.items || !data.items.length)
        return acFail("Manifest contains no captions.");

    acClearTrack(trackIndex);

    // Exact integer ticks per frame, straight from the sequence. Guarded because
    // a zero or missing timebase would make every start time NaN, and NaN ticks
    // place silently at 0 -- 38 captions stacked on frame 1.
    var tpf = Number(seq.timebase);
    if (!(tpf > 0)) return acFail("Sequence has no usable timebase.");

    var rootBefore = acRootCount();
    var placed = [];
    for (var i = 0; i < data.items.length; i++) {
        var it = data.items[i];
        var item = null;
        try { item = seq.importMGT(it.mogrt, acTicks(it.t0, tpf), trackIndex, 0); }
        catch (e) {
            return acRollback(placed, "Placing caption " + (i + 1) + " of " +
                              data.items.length + " failed: " + e.toString());
        }
        if (!item)
            return acRollback(placed, "Premiere refused caption " + (i + 1) + ".");
        placed.push(item);
        // No setValue here, deliberately. Each template already carries its own
        // text; writing Source Text afterwards is exactly what made every caption
        // render blank. Placing is now the only thing this loop does.
    }

    // Does importMGT leave a source item in the Project panel? Nothing had ever
    // checked, and 38 captions could mean 38 strays against the "no mess left
    // behind" rule. Reported on EVERY run rather than as a one-off diagnostic,
    // because the answer could differ by template or by Premiere build.
    return '{"ok":true,"placed":' + placed.length +
           ',"projectItemsBefore":' + rootBefore +
           ',"projectItemsAfter":' + acRootCount() +
           ',"track":"V' + (trackIndex + 1) + '"}';
}

function acTemplates() {
    // Premiere 2020 ships 10 caption templates, so there are working options
    // before you author your own. File.name is URI-encoded: decode it or
    // "%20" leaks into every path built from it.
    var dirs = [
        "C:/Program Files/Adobe/Adobe Premiere Pro 2020/Essential Graphics/Captions and Subtitles",
        Folder.userData.fsName.replace(/\\/g, "/") + "/Adobe/Common/Motion Graphics Templates"
    ];
    var out = [];
    for (var d = 0; d < dirs.length; d++) {
        var dir = new Folder(dirs[d]);
        if (!dir.exists) continue;
        var files = dir.getFiles("*.mogrt");
        for (var i = 0; i < files.length; i++) {
            var name = decodeURI(files[i].name).replace(/\.mogrt$/i, "");
            out.push('{"name":"' + acEsc(name) + '","path":"' +
                     acEsc(files[i].fsName.replace(/\\/g, "/")) + '"}');
        }
    }
    return '{"ok":true,"templates":[' + out.join(",") + "]}";
}

/* ---- diagnosis ----------------------------------------------------------- */

function acDiagnose() {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    var L = [];
    L.push("sequence " + seq.frameSizeHorizontal + "x" + seq.frameSizeVertical);
    L.push("higher V number renders ON TOP");
    for (var t = seq.videoTracks.numTracks - 1; t >= 0; t--) {
        var clips = seq.videoTracks[t].clips;
        var line = "V" + (t + 1) + ": " + clips.numItems + " clips";
        for (var c = 0; c < clips.numItems && c < 4; c++) {
            var nm = "?";
            try { nm = clips[c].name; } catch (e) {}
            line += (c ? ", " : "  [") + nm +
                    " " + clips[c].start.seconds.toFixed(1) + "-" +
                    clips[c].end.seconds.toFixed(1) + "s";
        }
        if (clips.numItems) line += "]";
        L.push(line);
    }
    return '{"ok":true,"report":"' + acEsc(L.join(" | ")) + '"}';
}

/* ---- POP-IN: animate captions that are ALREADY on a track --------------- *

   The one feature in this file that writes to clips it did not just place --
   usually captions someone has already corrected by hand -- so it is built to
   be harmless to them:

     - It keyframes the clip's MOTION effect (Scale + Position) and nothing
       else. It never reads or writes Source Text (see the top of this file),
       never clears a track and never removes a clip.
     - A clip whose Scale or Position already has keyframes OUTSIDE the pop
       window is somebody's own animation, and is left alone in both
       directions: acPopApply will not overwrite it, acPopRemove will not strip
       it.
     - acPopRemove() puts every keyed param back to the value it holds after
       the pop, so a run is undone with one click rather than a thousand
       Ctrl+Z steps (every key written is its own undo entry).

   ⚠️ WHY POSITION IS KEYED AS WELL AS SCALE. Motion scales about its anchor,
   which sits at the centre of the FRAME, while a caption sits low in it.
   Keying Scale alone would fly every caption in from the middle of the screen.
   With
       position(f) = rest + (1 - f) * d        d = caption centre - rest position
   the caption's own centre stays put at every scale f, so it grows out of its
   own middle. `d` is the one number a script cannot read -- Premiere exposes
   no bounding box -- so the panel supplies it (the Centre slider).

   ⚠️ KEY TIMES ARE SOURCE TIME, NOT SEQUENCE TIME: clip.inPoint + offset.
   Synthetic media starts at ONE HOUR -- Adobe's own forum has a keyframe on a
   clip's first frame reading back as 3599.9964 s -- and the stock caption
   templates' inner clip has an InPoint of exactly 3600 s. A zero-based time
   would put every key an hour outside the clip: stored, read back perfectly,
   and invisible. 01_traps.md 1 in another costume, so the scan reports the
   in-point it used and the first run shows it. */

var AC_MOTION = "AE.ADBE Motion";

/* A number as JSON. NaN and Infinity are not JSON, and one of them in a reply
   makes JSON.parse throw on the panel side over a single unreadable clip. */
function acNum(v) {
    var n = Number(v);
    return isFinite(n) ? String(n) : "null";
}

function acTicksOf(t) {
    try { return Number(t.ticks); } catch (e) { return NaN; }
}

/* The message of a caught error. Not e.toString(): that is "Error: msg" in
   ExtendScript but "[object Error]" in other ES3 engines -- including the
   JScript one tools/check_pop.py runs this file under. */
function acErrText(e) {
    return (e && e.message) ? String(e.message) : String(e);
}

function acMotionOf(item) {
    var comps = null;
    try { comps = item.components; } catch (e) { return null; }
    if (!comps) return null;
    for (var i = 0; i < comps.numItems; i++) {
        var m = "";
        try { m = comps[i].matchName; } catch (e) {}
        if (m === AC_MOTION) return comps[i];
    }
    return null;
}

/* By displayName, never by index: component and param order are not
   guaranteed (02_premiere_api.md). A RegExp rather than a string because the
   uniform-scale checkbox has no usable name in the template XML (its <Name>
   there is a single space), so it is matched loosely on what Premiere calls
   it at run time. */
function acParamOf(comp, test) {
    var props = null;
    try { props = comp.properties; } catch (e) { return null; }
    if (!props) return null;
    for (var i = 0; i < props.numItems; i++) {
        var dn = "";
        try { dn = String(props[i].displayName); } catch (e) {}
        if (test.test(dn)) return props[i];
    }
    return null;
}

/* A param value as a plain number, boolean or array. Position comes back as a
   host array object; copying it means it can be compared and written back
   without depending on what that object is. */
function acPlain(v) {
    if (v !== null && typeof v === "object" && v.length !== undefined) {
        var a = [];
        for (var i = 0; i < v.length; i++) a.push(Number(v[i]));
        return a;
    }
    return (typeof v === "boolean") ? v : Number(v);
}

function acSame(a, b) {
    if (b !== null && typeof b === "object") {
        if (a === null || typeof a !== "object" || a.length !== b.length) return false;
        for (var i = 0; i < b.length; i++) if (!acSame(a[i], b[i])) return false;
        return true;
    }
    // Relative: Premiere may store a float32, and 54.93 read back as 54.9300003
    // is the same value, not a failed write.
    return Math.abs(Number(a) - Number(b)) <= 1e-3 * Math.max(1, Math.abs(Number(b)));
}

/* Key times in seconds (source time), or null if they cannot be read.
   Adobe's sample reads getKeys() as an array of Time objects; a bare number is
   accepted too rather than trusted not to happen. */
function acKeyTimes(param) {
    var keys = null;
    try { keys = param.getKeys(); } catch (e) { return null; }
    var out = [];
    if (!keys) return out;
    for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        out.push(typeof k === "number" ? k : Number(k.seconds));
    }
    return out;
}

/* "none"    static, never keyed
   "ours"    every key sits inside the pop window at the head of the clip
   "foreign" anything else -- INCLUDING keys that cannot be read, because a
             clip that cannot be inspected is a clip that must not be rewritten */
function acKeyState(param, inSec, frameSec, winSec) {
    var varying;
    try { varying = param.isTimeVarying(); } catch (e) { return "foreign"; }
    if (!varying) return "none";
    var ts = acKeyTimes(param);
    if (ts === null) return "foreign";
    for (var i = 0; i < ts.length; i++) {
        if (!(ts[i] >= inSec - frameSec) || !(ts[i] <= inSec + winSec)) return "foreign";
    }
    return "ours";
}

/* The value a param holds once any pop is over -- read at the clip's LAST
   frame, which is after every key a pop writes. That makes re-popping and
   removing both work from the caption's real resting state rather than from
   whatever frame of an old pop the playhead happens to be on. */
function acRest(param, restSec) {
    var varying = false;
    try { varying = param.isTimeVarying(); } catch (e) {}
    return acPlain(varying ? param.getValueAtTime(restSec) : param.getValue());
}

/* A clip's Motion params and timing, or an object with `why` set. Shared by
   the pop and the resize; says nothing about keyframes -- acPopTarget adds
   that, because only the pop needs to know whose keys they are. */
function acMotionTarget(item, tpf) {
    var mgt = true;
    try { mgt = item.isMGT(); } catch (e) { mgt = true; }
    if (mgt === false) return { why: "not a graphic clip", state: "skip" };

    var motion = acMotionOf(item);
    if (!motion) return { why: "no Motion effect", state: "skip" };
    var scale = acParamOf(motion, /^Scale$/);
    var pos = acParamOf(motion, /^Position$/);
    if (!scale || !pos) return { why: "Motion has no Scale or Position", state: "skip" };

    // With uniform scale OFF, Scale is height only and Scale Width is the
    // other half; keying one would squash the caption. Stock is uniform.
    var width = null;
    var uni = acParamOf(motion, /uniform/i);
    if (uni) {
        var on = true;
        try { on = (uni.getValue() !== false); } catch (e) { on = true; }
        if (!on) width = acParamOf(motion, /^Scale Width$/);
    }

    var inT = acTicksOf(item.inPoint), outT = acTicksOf(item.outPoint);
    if (!(outT > inT)) return { why: "unreadable in/out point", state: "skip" };

    return {
        scale: scale, pos: pos, width: width,
        inT: inT, inSec: inT / AC_TICKS_PER_SECOND,
        restSec: (outT - tpf / 2) / AC_TICKS_PER_SECOND,
        frames: Math.round((outT - inT) / tpf)
    };
}

/* Everything the pop needs from one clip, or an object with `why` set. */
function acPopTarget(item, tpf, winSec) {
    var t = acMotionTarget(item, tpf);
    if (t.why) return t;
    var frameSec = tpf / AC_TICKS_PER_SECOND;
    var params = t.width ? [t.scale, t.pos, t.width] : [t.scale, t.pos];
    t.state = "none";
    for (var p = 0; p < params.length; p++) {
        var s = acKeyState(params[p], t.inSec, frameSec, winSec);
        if (s === "foreign")
            return { why: "already has its own Scale/Position keyframes", state: "foreign" };
        if (s === "ours") t.state = "ours";
    }
    return t;
}

/* easeOutBack's constant for a requested overshoot. The curve's peak is
   exactly 1 + 4c^3 / (27 (c+1)^2) -- c = 1.70158 is the familiar 10 % -- and
   that is monotonic in c, so bisection finds it. The panel asks for the
   BOUNCE it wants instead of an opaque constant. */
function acBackConstant(bounce) {
    if (!(bounce > 0)) return 0;                 // plain ease-out, no overshoot
    var lo = 0, hi = 20;                         // hi peaks at ~270 %
    for (var i = 0; i < 60; i++) {
        var c = (lo + hi) / 2;
        if (4 * c * c * c / (27 * (c + 1) * (c + 1)) < bounce) lo = c; else hi = c;
    }
    return (lo + hi) / 2;
}

/* One scale factor per frame, k = 0..n, ending on exactly 1.
   Sampled from u = 1/(n+1), NOT from 0: at u = 0 the caption is scale 0, i.e.
   absent, which would hold every caption back by a frame after 01_traps.md 37
   spent a session making captions land ON the voice. The first frame is never
   zero: ~55 % at the default 6 frames (55 88 105 110 108 103 100 at 10 %),
   ~27 % at the slowest, 15. */
function acPopCurve(n, c) {
    var out = [];
    for (var k = 0; k <= n; k++) {
        var v = (k + 1) / (n + 1) - 1;
        out.push(1 + (c + 1) * v * v * v + c * v * v);
    }
    return out;
}

function acNear(list, t, tol) {
    for (var i = 0; i < list.length; i++) if (Math.abs(list[i] - t) < tol) return true;
    return false;
}

/* Write `values` at `times` on one param, leaving exactly those keys.
   Ours are added BEFORE the old ones are removed, so the param never passes
   through a keyless state -- what Premiere does with a stopwatch that is on
   and holds no keys is not something this needs to find out. "Old" includes
   the key a stopwatch can drop at the playhead when it is switched on.
   addKey is skipped only where a key already exists, and is never try/caught:
   a blanket catch turned Premiere's own refusal into "wrote 7 keys but
   Premiere reports 0", which names the symptom and hides the cause.
   Then it READS BACK -- the count and both ends -- and throws on any
   disagreement, rather than trusting calls that did not throw. */
function acKeyParam(param, times, values, frameSec) {
    if (!param.isTimeVarying()) param.setTimeVarying(true);
    var old = acKeyTimes(param) || [];
    var k, o;
    for (k = 0; k < times.length; k++) {
        if (!acNear(old, times[k], frameSec / 2)) param.addKey(times[k]);
        param.setValueAtKey(times[k], values[k], k === times.length - 1);
    }
    for (o = 0; o < old.length; o++) {
        if (!acNear(times, old[o], frameSec / 2)) param.removeKey(old[o]);
    }
    var now = acKeyTimes(param);
    if (!now || now.length !== times.length) {
        throw new Error("wrote " + times.length + " keys but Premiere reports " +
                        (now ? now.length : "none"));
    }
    var last = times.length - 1;
    if (!acSame(acPlain(param.getValueAtKey(times[0])), values[0]) ||
        !acSame(acPlain(param.getValueAtKey(times[last])), values[last])) {
        throw new Error("keys read back with different values");
    }
    return times.length;
}

/* Key one clip. Returns the number of keys written; throws on any refusal. */
function acPopClip(t, n, c, d, tpf) {
    var f = acPopCurve(n, c);
    var s0 = acRest(t.scale, t.restSec);
    var p0 = acRest(t.pos, t.restSec);
    var w0 = t.width ? acRest(t.width, t.restSec) : null;
    if (!(s0 > 0) || !p0 || !(p0.length >= 2) || !isFinite(p0[0]) || !isFinite(p0[1]))
        throw new Error("unreadable resting Scale/Position");

    var times = [], sv = [], pv = [], wv = [];
    for (var k = 0; k <= n; k++) {
        times.push((t.inT + k * tpf) / AC_TICKS_PER_SECOND);
        sv.push(s0 * f[k]);
        pv.push([p0[0], p0[1] + (1 - f[k]) * d]);
        if (w0 !== null) wv.push(w0 * f[k]);
    }
    var frameSec = tpf / AC_TICKS_PER_SECOND;
    var written = acKeyParam(t.scale, times, sv, frameSec);
    written += acKeyParam(t.pos, times, pv, frameSec);
    if (w0 !== null) written += acKeyParam(t.width, times, wv, frameSec);
    return written;
}

/* Shared guard for the three pop entry points: the reason they cannot run, or
   "" if they can. A message rather than a ready-made reply, so every caller
   visibly returns acFail(...) -- check_panel_args.py proves each host function
   the panel calls replies with JSON, and it cannot see through a variable. */
function acPopProblem(seq, trackIndex) {
    if (!seq) return "No sequence is open.";
    // Negated form so NaN is REJECTED -- see acClearTrack.
    if (!(trackIndex >= 0) || !(trackIndex < seq.videoTracks.numTracks))
        return "Track V" + (trackIndex + 1) + " does not exist.";
    if (!(Number(seq.timebase) > 0)) return "Sequence has no usable timebase.";
    return "";
}

/* READ-ONLY. Every clip on the track: where it is, whether it can be popped,
   and its resting Motion values -- the panel needs the typical resting height
   of the whole track to place the pivot, and a per-clip reason to report.
   Resting values are reported for a clip with animation of its own too: the
   pop leaves such a clip alone, but the resize scales it with the rest, and
   the Size slider reads the track's typical scale off this list. */
function acPopScan(trackIndex, winSec) {
    var seq = acSeq();
    var problem = acPopProblem(seq, trackIndex);
    if (problem) return acFail(problem);
    var clips = seq.videoTracks[trackIndex].clips;
    var tpf = Number(seq.timebase);

    var rows = [];
    for (var i = 0; i < clips.numItems; i++) {
        var it = clips[i];
        var row = '{"i":' + i + ',"start":' + acNum(acClipSeconds(it.start)) +
                  ',"end":' + acNum(acClipSeconds(it.end));
        var m = acMotionTarget(it, tpf);
        var t = m.why ? m : acPopTarget(it, tpf, winSec);
        row += ',"state":"' + t.state + '"';
        if (t.why) row += ',"why":"' + acEsc(t.why) + '"';
        if (!m.why) {
            var p = null, s = NaN;
            try { p = acRest(m.pos, m.restSec); s = acRest(m.scale, m.restSec); } catch (e) {}
            row += ',"frames":' + m.frames + ',"inPoint":' + acNum(m.inSec) +
                   ',"x":' + acNum(p ? p[0] : NaN) + ',"y":' + acNum(p ? p[1] : NaN) +
                   ',"scale":' + acNum(s) + ',"uniform":' + (m.width ? "false" : "true");
        }
        rows.push(row + "}");
    }
    return '{"ok":true,"track":"V' + (trackIndex + 1) + '","fps":' +
           acNum(AC_TICKS_PER_SECOND / tpf) + ',"clips":[' + rows.join(",") + "]}";
}

/* Pop the listed clips. `items` is [[clipIndex, startSeconds], ...]: the start
   is re-checked so a track edited between the scan and this call reports the
   clip as moved instead of popping whatever now sits at that index.
   `spec` is {frames, bounce, d, win}.

   If NOT ONE clip in the batch could be keyed and at least one threw, the
   whole call fails: that is the API refusing on this build, and the panel
   must stop rather than go on to hammer the other two hundred captions. */
function acPopApply(trackIndex, items, spec) {
    var seq = acSeq();
    var problem = acPopProblem(seq, trackIndex);
    if (problem) return acFail(problem);
    var clips = seq.videoTracks[trackIndex].clips;
    var tpf = Number(seq.timebase);
    var halfFrame = tpf / AC_TICKS_PER_SECOND / 2;
    var c = acBackConstant(Number(spec.bounce));
    var d = Number(spec.d), frames = Number(spec.frames), win = Number(spec.win);
    if (!isFinite(d) || !(frames >= 2) || !(win > 0)) return acFail("Bad pop settings.");

    var done = 0, keys = 0, skipped = [], firstError = "";
    for (var j = 0; j < items.length; j++) {
        var idx = items[j][0], why = "";
        try {
            if (!(idx >= 0) || !(idx < clips.numItems)) {
                why = "no longer on the track";
            } else if (!(Math.abs(acClipSeconds(clips[idx].start) - items[j][1]) < halfFrame)) {
                why = "moved since the scan";
            } else {
                var t = acPopTarget(clips[idx], tpf, win);
                var n = Math.min(frames, t.frames - 1);
                if (t.why) why = t.why;
                else if (!(n >= 2)) why = "too short to pop";
                else { keys += acPopClip(t, n, c, d, tpf); done++; }
            }
        } catch (e) {
            why = "failed: " + acErrText(e);
            if (!firstError) firstError = why;
        }
        if (why) skipped.push('{"i":' + idx + ',"why":"' + acEsc(why) + '"}');
    }
    if (!done && firstError)
        return acFail("Could not keyframe the caption: " + firstError);
    return '{"ok":true,"done":' + done + ',"keys":' + keys +
           ',"skipped":[' + skipped.join(",") + "]}";
}

/* Undo a pop: each keyed Motion param goes back to its resting value and
   stops being animated. Only clips whose keys are ALL inside the pop window
   are touched, so hand-made animation survives. */
function acPopRemove(trackIndex, items, winSec) {
    var seq = acSeq();
    var problem = acPopProblem(seq, trackIndex);
    if (problem) return acFail(problem);
    var clips = seq.videoTracks[trackIndex].clips;
    var tpf = Number(seq.timebase);

    var done = 0, skipped = [], firstError = "";
    for (var j = 0; j < items.length; j++) {
        var idx = items[j][0], why = "";
        try {
            if (!(idx >= 0) || !(idx < clips.numItems)) {
                why = "no longer on the track";
            } else {
                var t = acPopTarget(clips[idx], tpf, winSec);
                if (t.why) why = t.why;
                else if (t.state !== "ours") why = "has no pop";
                else {
                    var params = t.width ? [t.scale, t.pos, t.width] : [t.scale, t.pos];
                    for (var p = 0; p < params.length; p++) {
                        if (!params[p].isTimeVarying()) continue;
                        var rest = acRest(params[p], t.restSec);
                        params[p].setTimeVarying(false);
                        params[p].setValue(rest, p === params.length - 1);
                        if (params[p].isTimeVarying() || !acSame(acPlain(params[p].getValue()), rest))
                            throw new Error("Premiere kept the keyframes");
                    }
                    done++;
                }
            }
        } catch (e) {
            why = "failed: " + acErrText(e);
            if (!firstError) firstError = why;
        }
        if (why) skipped.push('{"i":' + idx + ',"why":"' + acEsc(why) + '"}');
    }
    if (!done && firstError)
        return acFail("Could not remove the pop: " + firstError);
    return '{"ok":true,"done":' + done + ',"skipped":[' + skipped.join(",") + "]}";
}

/* ---- RESIZE: captions already on a track -------------------------------- *

   Same ground rules as the pop above -- Motion only, never Source Text, never
   a track clear -- because it is for the same captions: already placed, and
   already corrected by hand, so re-generating them at a new size would throw
   the corrections away. Re-baking mFontSize is not an option either: that
   lives inside Source Text (01_traps.md 1).

   🔑 A RESIZE IS A SIMILARITY ABOUT THE CAPTION'S OWN CENTRE C:
       scale'    = g * scale
       position' = C + g * (position - C)
   Motion draws a layer point q at  position + scale * (q - anchor),  so
   scaling everything it draws about C by g is exactly that pair -- whatever
   the anchor, whatever the rotation. Applied to EVERY key as well as to a
   static value, which is what lets it compose with a pop that is already
   there (or someone's own animation): each frame of the animation is resized
   about the same point, so it keeps its shape and still lands where it did.
   It also means a pop applied AFTER a resize comes out right, because the
   pop reads its resting values off the clip.

   C is the pop's pivot: x = the caption's resting Motion x (captions are
   centred on it), y = resting y + dy, where dy comes from the panel's Centre
   slider. A wrong Centre moves a caption by (1 - g) * error: 11 px for a 3 %
   error at 80 % size, where the pop, which starts from ~55 %, would show it. */

function acFinite(v) {
    if (v !== null && typeof v === "object") {
        for (var i = 0; i < v.length; i++) if (!isFinite(v[i])) return false;
        return v.length > 0;
    }
    return isFinite(v);
}

/* Every new value for one Motion param -- one per key, or the static value --
   READ and computed, nothing written. A clip is planned in full before any of
   it is written, so a param that cannot be read stops the clip BEFORE its
   Scale has changed: otherwise a caption could come out shrunk but not
   re-centred -- half a resize, and the harder half to see. */
function acPlanParam(param, fn) {
    var i, ts = null, have = [];
    if (param.isTimeVarying()) {
        ts = acKeyTimes(param);
        if (ts === null) throw new Error("its keyframes could not be read");
        for (i = 0; i < ts.length; i++) have.push(acPlain(param.getValueAtKey(ts[i])));
    } else {
        have.push(acPlain(param.getValue()));
    }
    var wants = [];
    for (i = 0; i < have.length; i++) {
        if (!acFinite(have[i])) throw new Error("a value could not be read");
        wants.push(fn(have[i]));
    }
    return { param: param, times: ts, wants: wants };
}

/* The two halves of the similarity, as values for acPlanParam. Top-level
   factories rather than closures inside acResizeApply: check_panel_args.py
   proves every `return` in a bridge function is a JSON reply, and an inline
   `function (v) { return v * g; }` reads, to it, like one that is not. */
function acScaleBy(g) {
    return function (v) { return v * g; };
}

function acAbout(cx, cy, g) {
    return function (p) { return [cx + g * (p[0] - cx), cy + g * (p[1] - cy)]; };
}

/* Write a plan and read every value back. Returns how many values it wrote. */
function acCommitPlan(plan) {
    var i, p = plan.param, ts = plan.times, wants = plan.wants;
    if (ts === null) {
        p.setValue(wants[0], true);
        if (!acSame(acPlain(p.getValue()), wants[0]))
            throw new Error("Premiere did not take the new value");
        return 1;
    }
    for (i = 0; i < ts.length; i++) p.setValueAtKey(ts[i], wants[i], i === ts.length - 1);
    for (i = 0; i < ts.length; i++) {
        if (!acSame(acPlain(p.getValueAtKey(ts[i])), wants[i]))
            throw new Error("a keyframe read back with a different value");
    }
    return ts.length;
}

/* Resize the listed clips by `spec.g` about each one's own centre.
   `items` is [[clipIndex, startSeconds], ...] as for acPopApply; `spec` is
   {g, dy}. Unlike the pop, a clip with keyframes of its own IS resized: the
   similarity keeps its animation's shape, and leaving it big beside a track
   of smaller captions would be the one caption the resize visibly missed. */
function acResizeApply(trackIndex, items, spec) {
    var seq = acSeq();
    var problem = acPopProblem(seq, trackIndex);
    if (problem) return acFail(problem);
    var clips = seq.videoTracks[trackIndex].clips;
    var tpf = Number(seq.timebase);
    var halfFrame = tpf / AC_TICKS_PER_SECOND / 2;
    var g = Number(spec.g), dy = Number(spec.dy);
    if (!(g > 0) || !isFinite(g) || !isFinite(dy)) return acFail("Bad resize settings.");

    var done = 0, keys = 0, skipped = [], firstError = "";
    for (var j = 0; j < items.length; j++) {
        var idx = items[j][0], why = "";
        try {
            if (!(idx >= 0) || !(idx < clips.numItems)) {
                why = "no longer on the track";
            } else if (!(Math.abs(acClipSeconds(clips[idx].start) - items[j][1]) < halfFrame)) {
                why = "moved since the scan";
            } else {
                var t = acMotionTarget(clips[idx], tpf);
                if (t.why) {
                    why = t.why;
                } else {
                    // The pivot is read BEFORE anything is written: it is where
                    // the caption's middle is now, and must be where it stays.
                    var rest = acRest(t.pos, t.restSec);
                    if (!rest || !(rest.length >= 2) || !isFinite(rest[0]) || !isFinite(rest[1]))
                        throw new Error("unreadable resting Position");
                    var plans = [acPlanParam(t.scale, acScaleBy(g)),
                                 acPlanParam(t.pos, acAbout(rest[0], rest[1] + dy, g))];
                    if (t.width) plans.push(acPlanParam(t.width, acScaleBy(g)));
                    for (var q = 0; q < plans.length; q++) keys += acCommitPlan(plans[q]);
                    done++;
                }
            }
        } catch (e) {
            why = "failed: " + acErrText(e);
            if (!firstError) firstError = why;
        }
        if (why) skipped.push('{"i":' + idx + ',"why":"' + acEsc(why) + '"}');
    }
    if (!done && firstError)
        return acFail("Could not resize the caption: " + firstError);
    return '{"ok":true,"done":' + done + ',"keys":' + keys +
           ',"skipped":[' + skipped.join(",") + "]}";
}
