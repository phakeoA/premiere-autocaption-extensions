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
