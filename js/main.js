/* AutoCaption panel logic.

   CEP 9 (Premiere 14.1) runs Node 8, so: no fs.rmSync, no fs.promises. The temp
   cleanup below is hand-rolled for that reason, not by preference.

   CSInterface.js is not shipped: window.__adobe_cep__ exposes evalScript and
   getSystemPath directly, which is all this needs. */

var cep = window.__adobe_cep__ || null;
var cp = require('child_process');
var fs = require('fs');
var path = require('path');
var os = require('os');

var $ = function (id) { return document.getElementById(id); };
var logEl = $('log');
var ctx = null;
var busy = false;
var fontsLoaded = false;

/* ---- plumbing ------------------------------------------------------------ */

function say(text, cls) {
  var line = document.createElement('div');
  if (cls) line.className = cls;
  line.textContent = text;
  logEl.appendChild(line);
  logEl.scrollTop = logEl.scrollHeight;
}

function extPath() {
  if (!cep) return '';
  var p = decodeURI(cep.getSystemPath('extension'));
  return p.replace(/^file:\/{2,3}/, '').replace(/\\/g, '/');
}
var EXT = extPath();

/* ⛔ pythonw.exe, NEVER python.exe. This is the whole fix for the panel stealing
   focus, and it is a property of the BINARY, not of any spawn option:

   python.exe is a CONSOLE-subsystem executable, so Windows allocates a console
   window for it. That window takes the foreground, which alt-tabs the user out of
   Premiere -- once per spawn, and the diagnostics strip spawns on every click.
   pythonw.exe is the GUI-subsystem build of the same interpreter: no console is
   allocated, so there is no window to take focus and nothing to race against.

   MEASURED IDENTICAL over pipes -- same stdout bytes, same stderr bytes, same
   exit code, the full faster-whisper/ctranslate2 stack imports, and both
   run_job.py and list_fonts.py behave exactly as before. Node always spawns with
   stdio pipes, which is the case where pythonw's stdio is fully wired up. */
var PYTHON = EXT + '/.venv/Scripts/pythonw.exe';

/* host.jsx is re-read on every call: CEP only evaluates the manifest's
   ScriptPath at panel load, so without this every edit needs a full restart. */
function host(call) {
  return new Promise(function (resolve, reject) {
    if (!cep) return reject(new Error('No CEP bridge.'));
    var wrapped =
      '(function(){' +
      '  try { $.evalFile(new File(' + JSON.stringify(EXT + '/jsx/host.jsx') + ')); }' +
      '  catch (e) { return \'{"ok":false,"error":"host.jsx failed to load: \' + e + \'"}\'; }' +
      '  try { return ' + call + '; }' +
      '  catch (e) { return \'{"ok":false,"error":"\' + e + \'"}\'; }' +
      '})()';
    cep.evalScript(wrapped, function (res) {
      if (res === 'EvalScript error.') return reject(new Error('host.jsx failed to parse.'));
      try { resolve(JSON.parse(res)); }
      catch (e) { reject(new Error('Unreadable reply from Premiere: ' + String(res).slice(0, 120))); }
    });
  });
}

/* ⛔ `windowsHide: true` USED TO BE HERE AND DID ABSOLUTELY NOTHING. Do not add
   it back. CEP 9.4's bundled Node is **v8.6.0**; `windowsHide` was added to
   child_process in **v8.8.0**, so it is an unrecognised key on a plain options
   object -- never read, never warned about. Verified by probing node.dll: the
   string `windowsHide` does not appear, while `detached`, `stdio`, `shell`,
   `argv0`, `killSignal` and `windowsVerbatimArguments` all do.

   It was recorded as the fix for the focus-stealing bug and shipped as one. The
   console window kept appearing because nothing had changed. See the PYTHON
   constant above for what actually fixes it. */
var SPAWN_OPTS = { cwd: EXT };

function python(args) {
  return new Promise(function (resolve, reject) {
    var proc = cp.spawn(PYTHON, args, SPAWN_OPTS);
    var out = '', err = '';
    proc.stdout.on('data', function (b) { out += b.toString(); });
    proc.stderr.on('data', function (b) { err += b.toString(); });
    proc.on('error', function (e) { reject(new Error('Could not start Python: ' + e.message)); });
    proc.on('close', function (code) {
      if (code === 0) return resolve(out);
      reject(new Error(err.trim().split('\n').pop() || ('Python exited ' + code)));
    });
  });
}

function rmrf(target) {
  var st;
  try { st = fs.statSync(target); } catch (e) { return; }
  if (st.isDirectory()) {
    var entries = [];
    try { entries = fs.readdirSync(target); } catch (e) {}
    for (var i = 0; i < entries.length; i++) rmrf(path.join(target, entries[i]));
    try { fs.rmdirSync(target); } catch (e) {}
  } else {
    try { fs.unlinkSync(target); } catch (e) {}
  }
}

/* ---- states -------------------------------------------------------------- */

function showBlocked(why) {
  $('blocked').hidden = false;
  $('form').hidden = true;
  $('blockedWhy').textContent = why;
}

function setStatus(text, cls) {
  $('status').textContent = text;
  $('status').className = cls || '';
}

function setProgress(pct) {
  $('bar').className = pct === null ? '' : 'on';
  if (pct !== null) $('fill').style.width = Math.max(0, Math.min(100, pct)) + '%';
}

function setBusy(state) {
  $('go').disabled = state;
  $('go').textContent = state ? 'Working...' : 'Generate captions';
  var ids = ['source', 'track', 'mode', 'case', 'template', 'font',
             'stroke', 'preview', 'reset'];
  for (var i = 0; i < ids.length; i++) $(ids[i]).disabled = state;
  /* Set LAST of the two. This loop walks a hand-written id list, and a name that
     is not in index.html throws here -- with `busy` already true if it were set
     first, which wedges the panel on "Working..." with nothing in the log and no
     way back. Assigning after the loop means a throw leaves the flag untouched. */
  busy = state;
  /* ⚠️ AFTER `busy`, and that ordering is load-bearing. The slider rows have a
     SECOND reason to be disabled (an outline that is switched off, a value
     already at its default), so they are derived rather than set here -- and
     renderControls reads `busy`. Reading it one line earlier read the PREVIOUS
     state: at the end of a run `busy` was still true, the re-derive was a no-op,
     and the thickness slider came back enabled with the outline off. The bug the
     derive exists to prevent, caused by the ordering the comment above needs. */
  renderControls();
}

/* ---- the style sliders --------------------------------------------------- */

/* SIZE is the primary control and position is a fine trim, because that is what
   was measured: the stock template already places the caption correctly, and
   every y this project tried moved it away from right (01_traps.md 28).

   🔑 STOCK MEANS SEND NOTHING. A trim sitting at 0.5 does not transmit --x/--y at
   all, so the template's own Position param is never rewritten. That is the
   project's standing rule -- every field we do not write is one the template
   keeps, and the template has been right every time it was actually looked at.
   ⚠️ That difference used to be shown as the WORD "stock" in a read-only
   readout. The readout is a typeable field now, so it shows the number and says
   the same thing by going dim and italic with its revert button greyed out.
   Same meaning, different carrier -- see the note in index.html. */
/* ⛔ THE STYLE CONTROLS ARE DATA, NOT FIVE PARALLEL LISTS.
   Each of them needs the same six things: a default, a readout, a test for "is
   it at its default", a flag to send, a reset, and a debounced re-bake. Those
   used to be five hand-written lists -- STOCK, styleArgs, renderSliderLabels,
   resetSliders and the oninput array -- so adding one control meant editing all
   five, in five places, with nothing to catch the one you missed. Adding a
   per-control revert button and a typed value would have made it seven.
   One table means a new control is one row.

   `send` is the whole reason the shapes differ, and each value is a measured
   decision rather than a preference:
     'always'  the size is written on every run; there is no "leave it alone".
     'default' a trim at its default writes NOTHING, so the template's own
               Position is never rewritten (01_traps.md 28). Sending it only
               when it MOVED is what makes that true.
     'stroke'  sent only while the outline checkbox is on, because a thickness
               with no outline to apply it to is not a value at all.

   ⚠️ The outline COLOUR is deliberately not a control: every shipped template's
   stroke is ALREADY the same white as its fill, so the panel has to write one.
   run_job.py derives it from the template's own fill. */
var CONTROLS = [
  { id: 'size',    num: 'sizeNum',    reset: 'sizeReset',
    flag: '--size-pct',   def: 10.7, dp: 1, send: 'always' },
  { id: 'strokew', num: 'strokewNum', reset: 'strokewReset',
    flag: '--stroke-pct', def: 8,    dp: 1, send: 'stroke' },
  { id: 'posy',    num: 'posyNum',    reset: 'posyReset',
    flag: '--y',          def: 0.5,  dp: 3, send: 'default' },
  { id: 'posx',    num: 'posxNum',    reset: 'posxReset',
    flag: '--x',          def: 0.5,  dp: 3, send: 'default' }
];

function controlValue(c) { return parseFloat($(c.id).value); }
function atDefault(c) { return controlValue(c) === c.def; }
function strokeOn() { return $('stroke').checked; }

/* Whether this control contributes its flag to the command line. The three
   answers above, in one place, so styleArgs and the readout can never disagree
   about which controls are live -- they ask the same function. */
function sends(c) {
  if (c.send === 'always') return true;
  if (c.send === 'stroke') return strokeOn();
  return !atDefault(c);
}

function styleArgs() {
  /* The outline itself is a checkbox, not a slider, and it is sent in BOTH
     states: a tick box reports the state of the thing it names, so unticking it
     has to switch a template's own outline off rather than merely decline to
     add one. run_job.py only writes it when the template actually has one. */
  var args = ['--stroke', strokeOn() ? 'on' : 'off'];
  for (var i = 0; i < CONTROLS.length; i++) {
    var c = CONTROLS[i];
    /* Compared as NUMBERS inside atDefault(). An input's .value is a string, so
       '0.5' === 0.5 is false and a stock trim would ship a position every run. */
    if (sends(c)) args.push(c.flag, $(c.id).value);
  }
  return args;
}

/* Derive every control's enabled/readout state from one pass. Each condition is
   computed here rather than written by whoever happened to change something --
   two conditions taking turns setting one boolean is how a control ends up
   enabled in a state neither of them meant, which is exactly what happened when
   setBusy and the checkbox handler each set the thickness slider themselves. */
function renderControls() {
  for (var i = 0; i < CONTROLS.length; i++) {
    var c = CONTROLS[i];
    var v = controlValue(c);
    var dead = busy || (c.send === 'stroke' && !strokeOn());
    $(c.id).disabled = dead;
    $(c.num).disabled = dead;
    /* The revert button is also the "is this at its default" indicator: greyed
       out means there is nothing to revert. That is what carries the meaning the
       words "stock" and "off" used to carry in the old read-only readout.
       ⚠️ `dead`, not just `busy`. Untick the outline after moving Thickness and
       the slider greys out while its revert stayed lit -- a live button on a
       dead row, offering to change a value nothing is reading. */
    $(c.reset).disabled = dead || atDefault(c);
    /* Only when the field is not focused. Rewriting .value under the caret
       resets the selection and eats a keystroke mid-type, so a typed "10." can
       never survive long enough to become "10.7". */
    if (document.activeElement !== $(c.num)) $(c.num).value = v.toFixed(c.dp);
    $(c.num).className = sends(c) ? '' : (c.send === 'stroke' ? 'off' : 'stock');
  }
}

/* Commit a typed number onto the slider, clamped to the slider's own range.
   ⚠️ Called ONLY from `change` and `blur` -- the events that mean the edit is
   over. See the wiring at the bottom for the two bugs that came from calling it
   on `input` instead.
   `parseFloat` of an empty or half-typed field is NaN; returning early leaves
   the control on its previous value, which is what makes an abandoned edit a
   no-op rather than a silent change. */
function applyTyped(c) {
  var v = parseFloat($(c.num).value);
  if (isNaN(v)) return;
  var lo = parseFloat($(c.id).min), hi = parseFloat($(c.id).max);
  $(c.id).value = Math.max(lo, Math.min(hi, v));
  schedulePreview();
}

/* Put the control's REAL value back in its field, whether or not it is focused,
   and re-derive the row. Called only from the events that mean "finished". */
function showTypedValue(c) {
  $(c.num).value = controlValue(c).toFixed(c.dp);
  renderControls();
}

function resetControl(c) {
  $(c.id).value = c.def;
  renderControls();
  schedulePreview();
}

function resetSliders() {
  $('stroke').checked = false;
  for (var i = 0; i < CONTROLS.length; i++) $(CONTROLS[i].id).value = CONTROLS[i].def;
  renderControls();
  schedulePreview();
}

/* ---- load context -------------------------------------------------------- */

function loadContext() {
  setStatus('');
  return host('acContext()').then(function (c) {
    if (!c.ok) { showBlocked(c.error); ctx = null; return; }
    ctx = c;
    $('blocked').hidden = true;
    $('form').hidden = false;

    var track = $('track');
    track.innerHTML = '';
    for (var i = c.tracks.length - 1; i >= 0; i--) {
      var o = document.createElement('option');
      o.value = c.tracks[i].index;
      o.textContent = c.tracks[i].name +
        (c.tracks[i].clips ? ' (' + c.tracks[i].clips + ' clips, will be cleared)' : ' (empty)');
      track.appendChild(o);
    }

    say('Sequence "' + c.sequence + '", ' + c.width + 'x' + c.height +
        ', ' + c.fps.toFixed(2) + ' fps');
    for (var k = c.tracks.length - 1; k >= 0; k--) {
      say('  ' + c.tracks[k].name + ': ' + c.tracks[k].clips + ' clips');
    }
    updateHint();
    return host('acTemplates()');
  }).then(function (t) {
    if (t && t.ok) {
      var sel = $('template');
      sel.innerHTML = '';
      for (var i = 0; i < t.templates.length; i++) {
        var o = document.createElement('option');
        o.value = t.templates[i].path;
        o.textContent = t.templates[i].name;
        if (/Bold Web Caption/i.test(t.templates[i].name)) o.selected = true;
        sel.appendChild(o);
      }
      say(t.templates.length + ' templates available');
    }
    return loadFonts();
  }).catch(function (e) {
    showBlocked(e.message);
  });
}

/* ⛔ Generate and Preview stay DISABLED until this settles. The font drives the
   caption width budget, and a run with no font used to bake the raised size
   anyway and fall back to a 24-character cap calibrated for the stock 105 px --
   01_traps.md 34's truncation, reached by racing the dropdown. run_job now
   refuses to bake a size it cannot measure, so this is belt and braces; the
   button should still not invite a click that cannot honour the slider. */
function loadFonts() {
  if (fontsLoaded) return Promise.resolve();
  $('go').disabled = true;
  $('preview').disabled = true;
  return python([EXT + '/tools/list_fonts.py']).then(function (out) {
    var d = JSON.parse(out);
    fontsLoaded = true;
    var sel = $('font');
    sel.innerHTML = '';
    for (var i = 0; i < d.fonts.length; i++) {
      var o = document.createElement('option');
      o.value = d.fonts[i];
      o.textContent = d.fonts[i];
      // A heavy display face is the sane default for short-form captions.
      if (d.fonts[i] === 'Arial Black') o.selected = true;
      sel.appendChild(o);
    }
    say(d.count + ' fonts available');
  }).catch(function (e) {
    /* A terminal state, not a stuck one. The select used to keep reading
       "Loading fonts..." for the rest of the session while nothing was
       loading. */
    $('font').innerHTML = '';
    var o = document.createElement('option');
    o.value = '';
    o.textContent = "Fonts unavailable - the template's own face will be used";
    $('font').appendChild(o);
    say('Could not read installed fonts: ' + e.message, 'bad');
  }).then(function () {
    if (!busy) { $('go').disabled = false; $('preview').disabled = false; }
  });
}

/* The .srt goes beside the source video. A sequence mixdown has no source video,
   so it goes beside the project instead. Shown up front rather than discovered. */
function srtTarget() {
  if (!ctx) return null;
  if ($('source').value === 'selection' && ctx.selectedClip) {
    return ctx.selectedClip.path.replace(/\.[^.\\\/]+$/, '') + '.srt';
  }
  var dir = ctx.projectPath ? path.dirname(ctx.projectPath) : os.tmpdir();
  return (dir + '/' + ctx.sequence.replace(/[\\\/:*?"<>|]/g, '_') + '.srt').replace(/\\/g, '/');
}

function updateHint() {
  if (!ctx) return;
  if ($('source').value === 'selection' && !ctx.selectedClip) {
    $('hint').textContent = 'No clip selected in the timeline. Click one, or use Active sequence.';
    return;
  }
  var note = '';
  /* The offset is now READ from the clip rather than assumed, so this reports it
     instead of warning about it. A stated number is also how a wrong one gets
     noticed: 'from 0.0s' on a clip that plainly starts later is visible, where a
     silent zero was not. */
  if ($('source').value === 'selection' && ctx.selectedClip) {
    var c = ctx.selectedClip;
    note = ' Captioning the ' + c.kind + ' clip "' + c.name + '" from ' +
           c.start.toFixed(2) + 's on the timeline (trim ' + c['in'].toFixed(2) +
           '-' + c.out.toFixed(2) + 's).';
  }
  $('hint').textContent = 'Subtitles saved to ' + path.basename(srtTarget()) +
                          '. Everything else is deleted when the run ends.' + note;
}

/* ---- the preview clip ---------------------------------------------------- *

   A REAL CLIP, placed on the owned track at the playhead, at the current
   settings. 01_traps.md 9 said a truthful preview and editable layers were
   mutually exclusive -- true only because the old preview was drawn by PIL, i.e.
   a different renderer. A clip Premiere renders cannot lie about what Premiere
   will render.

   It needs no cleanup of its own: acPlace() clears the owned track before every
   placement, so Generate wipes it, and so does the next preview.               */

var previewTimer = null;
var previewLive = false;

/* Slider moves arrive continuously while dragging. Re-baking per event would
   queue dozens of Python spawns and place them out of order, so the last move
   wins after a short quiet period. Only ever scheduled once a preview EXISTS --
   dragging a slider must not conjure a clip onto the user's timeline. */
/* Anything that clears the owned track invalidates the preview. Without this,
   previewLive stayed true across a completed Generate run, and because
   acPlace() clears the track before placing, one nudge of a slider 300 ms later
   replaced all 38 captions with a single preview clip -- no click, no warning,
   and a green status line still claiming a preview was live. */
function dropPreview() {
  previewLive = false;
  if (previewTimer) { clearTimeout(previewTimer); previewTimer = null; }
  $('preview').textContent = 'Preview at playhead';
}

function schedulePreview() {
  if (!previewLive) return;
  if (previewTimer) clearTimeout(previewTimer);
  previewTimer = setTimeout(function () { previewTimer = null; placePreview(); }, 300);
}

function placePreview() {
  if (busy || !ctx) return;
  var trackIndex = parseInt($('track').value, 10);
  var workdir = path.join(os.tmpdir(), 'autocaption_preview_' + Date.now())
    .replace(/\\/g, '/');

  setBusy(true);
  host('acPlayheadJSON()').then(function (p) {
    var at = (p && p.seconds >= 0) ? p.seconds : 0;
    if (!p || p.seconds < 0) {
      say('playhead unreadable on this build; previewing at 0:00', 'bad');
    }
    var args = [
      EXT + '/tools/preview_clip.py',
      '--template', $('template').value,
      '--workdir', workdir,
      '--at', String(at),
      '--fps', String(ctx.fps),
      '--height', String(ctx.height)
    ].concat(styleArgs());
    if ($('font').value) args.push('--font', $('font').value);
    return python(args);
  }).then(function (out) {
    var d = JSON.parse(out);
    say('preview: ' + d.font_size + ' px, outline ' + d.stroke + ', ' + d.fits);
    return host('acPlace(' + JSON.stringify(d.manifest) + ', ' + trackIndex + ')');
  }).then(function (r) {
    if (!r.ok) throw new Error(r.error);
    previewLive = true;
    $('preview').textContent = 'Update preview';
    setStatus('Preview on ' + r.track + '. Move a slider to update it.', 'ok');
  }).catch(function (e) {
    setStatus(e.message, 'err');
    say(e.message, 'bad');
  }).then(function () {
    rmrf(workdir);
    setBusy(false);
  });
}

/* ---- the run ------------------------------------------------------------- */

function runJob(args, onProgress) {
  return new Promise(function (resolve, reject) {
    var proc = cp.spawn(PYTHON, args, SPAWN_OPTS);
    var last = null, tail = '', errTail = '';
    proc.stdout.on('data', function (buf) {
      tail += buf.toString();
      var lines = tail.split('\n');
      tail = lines.pop();
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i].trim();
        if (!line) continue;
        try { last = JSON.parse(line); onProgress(last); }
        catch (e) { say(line); }
      }
    });
    proc.stderr.on('data', function (b) { errTail += b.toString(); });
    proc.on('error', function (e) { reject(new Error('Could not start Python: ' + e.message)); });
    proc.on('close', function (code) {
      if (code === 0 && last && last.stage === 'done') return resolve(last);
      if (last && last.stage === 'error') return reject(new Error(last.msg));
      reject(new Error(errTail.trim().split('\n').pop() || ('Python exited ' + code)));
    });
  });
}

function generate() {
  if (busy || !ctx) return;

  var trackIndex = parseInt($('track').value, 10);
  var source = $('source').value;
  if (source === 'selection' && !ctx.selectedClip) {
    setStatus('Select a clip in the timeline first.', 'err');
    return;
  }

  var workdir = path.join(os.tmpdir(), 'autocaption_' + Date.now()).replace(/\\/g, '/');
  var srt = srtTarget();

  setBusy(true);
  setProgress(0);
  setStatus('Preparing...');
  say('--- run started ---');

  var media = Promise.resolve(ctx.selectedClip ? ctx.selectedClip.path : null);
  if (source === 'sequence') {
    try { fs.mkdirSync(workdir); } catch (e) {}
    setStatus('Rendering sequence audio...');
    media = host('acRenderAudio(' + JSON.stringify(workdir + '/mixdown.wav') + ')')
      .then(function (r) {
        if (!r.ok) throw new Error(r.error);
        return r.path;
      });
  }

  media.then(function (mediaPath) {
    say('source: ' + path.basename(mediaPath));
    var font = $('font').value;
    var args = [
      EXT + '/tools/run_job.py',
      '--media', mediaPath,
      '--workdir', workdir,
      '--srt', srt,
      '--mode', $('mode').value,
      '--case', $('case').value,
      '--fps', String(ctx.fps),
      '--template', $('template').value,
      '--height', String(ctx.height)
    ].concat(styleArgs());
    if (font) args.push('--font', font);
    /* Only for a timeline clip. The mixdown IS the sequence, so its defaults of
       0 are correct there and passing them would just be noise. */
    if (source === 'selection' && ctx.selectedClip) {
      var c = ctx.selectedClip;
      args.push('--clip-start', String(c.start),
                '--clip-in', String(c['in']),
                '--clip-out', String(c.out));
      say('clip at ' + c.start.toFixed(2) + 's, trim ' + c['in'].toFixed(2) +
          '-' + c.out.toFixed(2) + 's -> captions offset by ' +
          (c.start - c['in']).toFixed(2) + 's');
    }
    return runJob(args, function (msg) {
      if (msg.pct != null) setProgress(msg.pct);
      if (msg.msg) { setStatus(msg.msg); say(msg.msg); }
    });
  }).then(function (done) {
    say(done.count + ' captions, ' + done.templates + ' templates, ' +
        done.seconds + 's transcribing', 'good');
    dropPreview();          // this run now owns the track
    setStatus('Placing ' + done.count + ' caption clips...');
    setProgress(92);
    return host('acPlace(' + JSON.stringify(done.manifest) + ', ' + trackIndex + ')')
      .then(function (r) { return { r: r, done: done }; });
  }).then(function (out) {
    if (!out.r.ok) {
      throw new Error(out.r.error +
        (out.r.rolledBack ? ' Removed ' + out.r.rolledBack + ' clips; timeline restored.' : ''));
    }
    setProgress(100);
    setStatus(out.r.placed + ' editable captions on ' + out.r.track + '.', 'ok');
    say('placed ' + out.r.placed + ' clips on ' + out.r.track, 'good');
    say('subtitles: ' + out.done.srt, 'good');
  }).catch(function (e) {
    setProgress(null);
    setStatus(e.message, 'err');
    say(e.message, 'bad');
    // The overlay is one clip, so "roll back" is just clearing the track we own.
    dropPreview();
    host('acClearTrack(' + trackIndex + ')').catch(function () {});
  }).then(function () {
    // Runs on success AND failure. The rule is no mess left behind.
    rmrf(workdir);
    say('temp cleared');
    setBusy(false);
    loadContext();
  });
}

/* ---- wiring -------------------------------------------------------------- */

$('go').onclick = generate;
$('recheck').onclick = loadContext;
/* Places a strip of captions, each adding exactly ONE variable, and reuses
   acPlace() to do it -- the matrix is just a manifest, so it needs no host code
   of its own.
   ⚠️ EACH CELL SET CALIBRATES DIFFERENTLY, so the expectation is printed at the
   end of the run rather than stated here: in the `ladder` set cell 7 must be
   INVISIBLE, while in the `stroke` set cell 7 must be visibly HEAVIER than
   cell 0 and cell 8 is the invisible one. An absolute written here is how the
   backwards instruction got into the strip in the first place. */
$('bisect').onclick = function () {
  if (busy) return;
  // ctx is read below to size the matrix; without it the args array throws
  // before the promise chain exists, which would strand the panel busy.
  if (!ctx) return say('No sequence context yet - press Recheck.', 'bad');
  var t = parseInt($('track').value, 10);
  var workdir = path.join(os.tmpdir(), 'autocaption_matrix_' + Date.now())
    .replace(/\\/g, '/');
  /* Bisect what is actually switched on. With the outline off, the useful strip
     is the width ladder; with it on, the outline is the newest and least-proven
     thing on the clip and its own strip answers three questions at once -- does
     a baked stroke render, which width reads, and which draw order is right. */
  var cellSet = $('stroke').checked ? 'stroke' : 'ladder';
  setBusy(true);
  dropPreview();
  say('--- style matrix (' + cellSet + ') on V' + (t + 1) + ' ---');

  var args = [
    EXT + '/tools/style_matrix.py',
    '--template', $('template').value,
    '--workdir', workdir,
    '--height', String(ctx.height),
    '--fps', String(ctx.fps),
    '--cells', cellSet
  ];
  if ($('font').value) args.push('--font', $('font').value);

  python(args).then(function (out) {
    var d = JSON.parse(out);
    say('font under test: ' + (d.font || 'none resolved'));
    d.cells.forEach(function (c) {
      say(c.at + '  ' + c.label + (c.blob_rewritten ? '   [blob rewritten]' : ''));
    });
    return host('acPlace(' + JSON.stringify(d.manifest) + ', ' + t + ')');
  }).then(function (r) {
    if (!r.ok) throw new Error(r.error);
    say('placed ' + r.placed + ' cells, one every 3s', 'good');
    // Nothing had ever checked whether importMGT litters the Project panel.
    var added = r.projectItemsAfter - r.projectItemsBefore;
    say('project panel: ' + r.projectItemsBefore + ' -> ' + r.projectItemsAfter +
        ' (' + (added ? '+' + added + ' LEFT BEHIND' : 'no items added') + ')',
        added ? 'bad' : 'good');
    /* Each cell set calibrates differently, so the instruction has to name the
       right cell AND the right expectation. A generic "cell 7 must be invisible"
       is worse than no instruction beside a strip where cell 7 must instead be
       VISIBLY HEAVIER -- it declares the run calibrated exactly when nothing
       worked. */
    say('NOW SCRUB V' + (t + 1) + '. ' + (cellSet === 'stroke'
        ? 'Cell 8 at 24s MUST be invisible. Cell 7 at 21s is a WHITE outline '
          + 'on WHITE text: it must look HEAVIER than cell 0 at 0s, with no '
          + 'dark rim. If 7 and 0 look identical, the outline write never '
          + 'reached the renderer and cells 1-6 mean nothing.'
        : 'Cell 7 at 21s MUST be invisible.'));
  }).catch(function (e) {
    say(e.message, 'bad');
  }).then(function () {
    rmrf(workdir);
    setBusy(false);
  });
};
$('source').onchange = updateHint;
$('preview').onclick = function () { if (!busy) placePreview(); };
$('reset').onclick = function () { if (!busy) resetSliders(); };
/* One wiring pass over the table, so a new control is a row and nothing else.
   `input` fires while dragging and on every keystroke; the readout has to track
   the handle live, so it updates on every event and only the expensive re-bake
   is debounced. */
for (var s = 0; s < CONTROLS.length; s++) {
  (function (c) {
    $(c.id).oninput = function () { renderControls(); schedulePreview(); };
    /* ⛔ THE NUMBER FIELD HAS NO `input` HANDLER, AND THAT IS THE FIX FOR TWO
       BUGS, NOT AN OMISSION.
       It used to call applyTyped on every keystroke, which wrote the clamped
       value straight onto the slider -- the control styleArgs actually reads.
       So an edit in progress was already the setting:

         - Backspacing "10.7" to retype it goes 10.7 -> 10 -> 1, and "1" clamps
           to the minimum. Change your mind, click away, and Size is silently 4 %.
           Generate then bakes 4 %.
         - Worse with a preview live: the 300 ms debounce fires MID-WORD, and
           setBusy(true) disables the field you are typing into. Chrome fires NO
           blur when focus leaves a disabled element, so the rest of your
           keystrokes go nowhere and a full bake lands on the timeline at the
           half-typed value.

       Typing is not a drag. It has an end, and `change`/`blur` are where it is.
       Nothing is committed until then, so an abandoned edit abandons cleanly. */
    /* ⚠️ `change` and `blur` both REWRITE the field, where `input` must not.
       renderControls refuses to touch a focused field -- otherwise a typed "10."
       is rewritten under the caret and can never become "10.7" -- but both of
       these events mean the user has FINISHED, so rewriting is right and not
       rewriting is a bug.

       MEASURED, not assumed: a range input snaps a typed value to its `step`
       grid, so typing 10.75 leaves the slider on 10.8 and the command line
       sending 10.8 while the field still reads 10.75. Blur alone did not close
       that -- pressing Enter fires `change` and keeps focus, so the field sat
       showing a number nothing was using for as long as the caret stayed there.
       Clamping does the same on its own: -5 displays as -5 beside a slider
       pinned at 4. */
    $(c.num).onchange = function () { applyTyped(c); showTypedValue(c); };
    $(c.num).onblur = function () { showTypedValue(c); };
    $(c.reset).onclick = function () { if (!busy) resetControl(c); };
  })(CONTROLS[s]);
}
/* ⚠️ The IIFE is not decoration. `var` is function-scoped, so a handler that
   closed over the loop variable would see the LAST control for every row --
   four revert buttons all resetting Horizontal. ES5 has no `let` here. */

/* A checkbox has no `input` drag to debounce, but it goes through the SAME
   debounce anyway: a click while a slider's 300 ms window is still open would
   otherwise start a second bake and the two would race onto the same track. */
$('stroke').onchange = function () { renderControls(); schedulePreview(); };
renderControls();

if (!cep) {
  showBlocked('This panel must run inside Premiere Pro.');
} else if (!fs.existsSync(PYTHON)) {
  showBlocked('Python environment missing at .venv. The speech engine is not installed.');
} else {
  loadContext();
}
