/* AutoCaption host script - Premiere Pro 14.x (ExtendScript / ES3).

   Each caption is its own Motion Graphics clip, so a wrong word is fixed by
   double-clicking it in Premiere and retyping. Text and duration are baked into
   each template by tools/make_mogrt.py before placement.

   🔻 THE BUG THAT COST THIS PROJECT THE MOST TIME, finally named by acBisect():
   a script-placed template renders fine untouched, and goes INVISIBLE the moment
   the text is written with setValue() on "Source Text". That property is a
   structured text document, not a string -- hence the stray character the
   unwritten value read back as. A bare string gets stored, getValue() echoes it
   back, and the renderer cannot lay it out, so the clip draws nothing.
   ⛔ NEVER call setValue on Source Text on 14.1. Bake the text into
   definition.json's clientControls instead, where duration already works.

   acPlaceOverlay() is kept for the flattened-.mov path, which is not the default:
   the point of this project is editable captions, and Premiere's decoder choked
   on the qtrle file anyway.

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

    // A clip selected in the Project panel wins over the sequence, per the
    // "whichever is selected" rule. These APIs are not on every build, so this
    // degrades to the sequence rather than throwing.
    var picked = "";
    try {
        var ids = app.getProjectViewIDs ? app.getProjectViewIDs() : null;
        if (ids && ids.length) {
            var sel = app.getProjectViewSelection
                ? app.getProjectViewSelection(ids[0]) : null;
            if (sel && sel.length && sel[0].getMediaPath) picked = sel[0].getMediaPath();
        }
    } catch (e) { picked = ""; }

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
           ',"selectedMedia":"' + acEsc(picked) + '"' +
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
    if (trackIndex < 0 || trackIndex >= seq.videoTracks.numTracks)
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

function acFindImported(name) {
    // importFiles returns a boolean, not the item, so the bin is scanned backwards
    // for the newest match.
    var root = app.project.rootItem;
    for (var i = root.children.numItems - 1; i >= 0; i--) {
        var ch = root.children[i];
        var nm = "";
        try { nm = ch.name; } catch (e) {}
        if (nm === name) return ch;
    }
    return null;
}

function acPlaceOverlay(movPath, trackIndex) {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    if (trackIndex < 0 || trackIndex >= seq.videoTracks.numTracks)
        return acFail("Track V" + (trackIndex + 1) + " does not exist.");

    var f = new File(movPath);
    if (!f.exists) return acFail("Caption overlay not found: " + movPath);
    var baseName = decodeURI(f.name);

    try { app.project.importFiles([acNative(movPath)], true, app.project.rootItem, false); }
    catch (e) { return acFail("Importing the overlay failed: " + e.toString()); }

    var pi = acFindImported(baseName);
    if (!pi) return acFail("Premiere imported the overlay but it was not found in the project.");

    acClearTrack(trackIndex);

    // Track-level first, sequence-level second: which object carries overwriteClip
    // varies across builds and the DLL symbol does not say.
    var placed = false, how = "";
    try {
        seq.videoTracks[trackIndex].overwriteClip(pi, "0");
        placed = true; how = "track.overwriteClip";
    } catch (e1) {
        try {
            seq.videoTracks[trackIndex].insertClip(pi, "0");
            placed = true; how = "track.insertClip";
        } catch (e2) {
            return acFail("Could not place the overlay: " + e1.toString() +
                          " / " + e2.toString());
        }
    }

    var n = 0;
    try { n = seq.videoTracks[trackIndex].clips.numItems; } catch (e) {}
    if (!n) return acFail("Placement reported success but the track is empty.");

    return '{"ok":true,"track":"V' + (trackIndex + 1) + '","how":"' + how +
           '","clips":' + n + "}";
}

/* ---- editable caption clips --------------------------------------------- *
   Each caption is its own Motion Graphics clip, so a wrong word is fixed by
   double-clicking it in Premiere and typing. That is the whole reason for this
   path over a flattened overlay.

   🔻 THE BUG THAT WASTED THE MOST TIME, NAMED BY acBisect():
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
    if (trackIndex < 0 || trackIndex >= seq.videoTracks.numTracks)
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

    var placed = [];
    for (var i = 0; i < data.items.length; i++) {
        var it = data.items[i];
        var item = null;
        try { item = seq.importMGT(it.mogrt, acTicks(it.t0), trackIndex, 0); }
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

    return '{"ok":true,"placed":' + placed.length +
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

/* ---- MOGRT bisect -------------------------------------------------------- *
   Adobe's own Bold Web Caption, dragged onto a track by hand, rendered fine — so
   the template and the vertical sequence are both innocent and the old failure
   was in this code. Rather than guess again, place the variables one at a time on
   one track and LOOK:

     0s  placed by script, template untouched, no text written
     3s  placed by script, text written via Source Text
     6s  placed by script, text written, then Vector Motion Position moved
     9s  placed by script, text written, then Vector Motion Scale changed

   Whichever is the first invisible one names the culprit.                     */

var AC_BISECT_MOGRT = "C:/Program Files/Adobe/Adobe Premiere Pro 2020/Essential Graphics/Captions and Subtitles/Bold Web Caption.mogrt";

function acBisectFindParam(item, matchName, paramName) {
    var comps;
    try { comps = item.components; } catch (e) { return null; }
    if (!comps) return null;
    for (var c = 0; c < comps.numItems; c++) {
        var mn = "";
        try { mn = comps[c].matchName; } catch (e) {}
        if (mn !== matchName) continue;
        var props = comps[c].properties, pn;
        try { pn = props.numItems; } catch (e) { continue; }
        for (var p = 0; p < pn; p++) {
            var dn = "";
            try { dn = props[p].displayName; } catch (e) {}
            if (dn === paramName) return props[p];
        }
    }
    return null;
}

function acBisect(trackIndex) {
    var seq = acSeq();
    if (!seq) return acFail("No sequence is open.");
    if (trackIndex < 0 || trackIndex >= seq.videoTracks.numTracks)
        return acFail("Track V" + (trackIndex + 1) + " does not exist.");
    if (!new File(AC_BISECT_MOGRT).exists)
        return acFail("Bold Web Caption.mogrt not found.");

    acClearTrack(trackIndex);
    var L = [];
    var labels = ["A untouched", "B text only", "C text+position", "D text+scale"];

    for (var i = 0; i < 4; i++) {
        var item = null;
        try { item = seq.importMGT(AC_BISECT_MOGRT, acTicks(i * 3), trackIndex, 0); }
        catch (e) { L.push(labels[i] + ": importMGT threw " + e.toString()); continue; }
        if (!item) { L.push(labels[i] + ": importMGT returned nothing"); continue; }

        if (i >= 1) {
            var tp = acBisectFindParam(item, "AE.ADBE Text", "Source Text");
            if (!tp) { L.push(labels[i] + ": no Source Text param"); continue; }
            try { tp.setValue(labels[i], true); }
            catch (e) { L.push(labels[i] + ": setValue threw " + e.toString()); continue; }
        }
        if (i === 2) {
            var pp = acBisectFindParam(item, "AE.ADBE Graphic Group", "Position");
            try { pp.setValue([0.5, 0.78], true); L.push(labels[i] + ": position set"); }
            catch (e) { L.push(labels[i] + ": position threw " + e.toString()); }
        }
        if (i === 3) {
            var sp = acBisectFindParam(item, "AE.ADBE Graphic Group", "Scale");
            try { sp.setValue(200, true); L.push(labels[i] + ": scale set"); }
            catch (e) { L.push(labels[i] + ": scale threw " + e.toString()); }
        }
        if (i < 2) L.push(labels[i] + ": placed");
    }

    L.push("NOW SCRUB V" + (trackIndex + 1) + " at 0s, 3s, 6s, 9s and say which are VISIBLE");
    return '{"ok":true,"report":"' + acEsc(L.join(" | ")) + '"}';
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
