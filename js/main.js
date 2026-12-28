/* AutoCaption panel logic.

   CEP 9 (Premiere 14.1) runs Node 8, so: no fs.rmSync, no fs.promises. The temp
   cleanup below is hand-rolled for that reason, not by preference.

   CSInterface.js is not shipped: window.__adobe_cep__ exposes evalScript and
   getSystemPath directly, which is all this needs. */

var cep = window.__adobe_cep__ || null;
/* Inside DaVinci Resolve (resolve/, a Workflow Integration plugin) this same
   panel runs in Electron. There is no CEP bridge there: resolve/preload.js names
   the repo, and host() answers through tools/resolve_host.py instead of host.jsx. */
var RESOLVE = window.AUTOCAPTION_RESOLVE || null;
var cp = require('child_process');
var fs = require('fs');
var path = require('path');
var os = require('os');

var $ = function (id) { return document.getElementById(id); };
var logEl = $('log');
var ctx = null;
var busy = false;
var fontsLoaded = false;
var preferTrack = null;     // Resolve: the track a "New track" run just made

/* ---- plumbing ------------------------------------------------------------ */

function say(text, cls) {
  var line = document.createElement('div');
  if (cls) line.className = cls;
  line.textContent = text;
  logEl.appendChild(line);
  logEl.scrollTop = logEl.scrollHeight;
}

function extPath() {
  if (RESOLVE) return String(RESOLVE.root).replace(/\\/g, '/');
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
  if (RESOLVE) return resolveHost(call);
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

/* In Resolve a host() call string is never executed. It is split into its name
   and its argument list, and goes to tools/resolve_host.py as JSON. main.js only
   ever builds those arguments out of numbers and JSON.stringify -- the same
   strings host.jsx evaluates in Premiere -- so "[" + arguments + "]" is always
   valid JSON, and parsing it runs nothing. */
var HOST_CALLS = ['acContext', 'acTemplates', 'acRenderAudio', 'acRenderVoices', 'acPlace',
                  'acClearTrack', 'acPlayheadJSON', 'acPopScan', 'acPopApply',
                  'acPopRemove', 'acResizeApply'];

/* ES3 on purpose (a loop, not indexOf): tools/check_resolve_host.js runs this
   very function under Windows' JScript, as check_pop.js does with host.jsx. */
function parseHostCall(call) {
  var m = /^\s*(ac\w+)\s*\(([\s\S]*)\)\s*$/.exec(String(call));
  var known = false;
  for (var i = 0; m && i < HOST_CALLS.length; i++) known = known || HOST_CALLS[i] === m[1];
  if (!known) throw new Error('Not a host call: ' + String(call).slice(0, 80));
  return { call: m[1], args: JSON.parse('[' + m[2] + ']') };
}

function resolveHost(call) {
  return new Promise(function (done, reject) {
    var req;
    try { req = parseHostCall(call); }
    catch (e) { return reject(new Error('Bad host call: ' + String(call).slice(0, 80))); }
    var proc = cp.spawn(PYTHON, [EXT + '/tools/resolve_host.py']);
    var out = '', err = '';
    proc.stdout.on('data', function (b) { out += b.toString(); });
    proc.stderr.on('data', function (b) { err += b.toString(); });
    proc.on('error', function (e) { reject(new Error('Could not start Python: ' + e.message)); });
    proc.on('close', function (code) {
      var lines = out.trim().split('\n');
      try { return done(JSON.parse(lines[lines.length - 1])); }
      catch (e) {
        reject(new Error(err.trim().split('\n').pop() || ('Resolve helper exited ' + code)));
      }
    });
    proc.stdin.end(JSON.stringify(req));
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
  var ids = ['source', 'track', 'mode', 'case', 'names', 'stars', 'template', 'font',
             'stroke', 'highlight', 'look', 'preview', 'reset',
             'popTrack', 'popTest', 'popAll', 'popRemove', 'resizeAll'];
  for (var i = 0; i < ids.length; i++) $(ids[i]).disabled = state;
  var picks = voicePicks();
  for (var k = 0; k < picks.length; k++) picks[k].disabled = state;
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

/* The POP-IN controls. Same row shape as CONTROLS, so they get the same typed
   field, revert button and derived enabled state for free -- and
   check_panel_args.py checks their slider/field/default agreement the same way.
   They are a SEPARATE table because they are never command-line flags:
   styleArgs() walks CONTROLS only, and these feed host.jsx's acPopApply().
   `pop: true` routes a change to the pop test instead of the caption preview. */
var POP_CONTROLS = [
  { id: 'popLen',    num: 'popLenNum',    reset: 'popLenReset',
    def: 0.2, dp: 2, send: 'always', pop: true },
  { id: 'popBounce', num: 'popBounceNum', reset: 'popBounceReset',
    def: 10,  dp: 0, send: 'always', pop: true },
  { id: 'popCentre', num: 'popCentreNum', reset: 'popCentreReset',
    def: 80,  dp: 1, send: 'always', pop: true }
];
/* RESIZE, for the same captions. Its own table because it behaves differently
   from both others: a move applies nothing (resizing every caption on every
   drag would be hundreds of writes, and hundreds of undo steps, per second),
   and it is not remembered -- the slider is set FROM the track whenever the
   track is read, so it always states the size the captions actually are. */
var SIZE_CONTROLS = [
  { id: 'capSize', num: 'capSizeNum', reset: 'capSizeReset',
    def: 100, dp: 0, send: 'always', size: true }
];
var ALL_CONTROLS = CONTROLS.concat(POP_CONTROLS, SIZE_CONTROLS);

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
  for (var i = 0; i < ALL_CONTROLS.length; i++) {
    var c = ALL_CONTROLS[i];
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
  changed(c);
}

/* A style control re-bakes the preview clip; a pop control re-plays the pop
   test. Each only if one is live -- neither ever starts on a slider move. The
   size control does nothing until its button is pressed. */
function changed(c) {
  if (c.pop) { savePop(); schedulePopTest(); }
  else if (!c.size) schedulePreview();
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
  changed(c);
}

function resetSliders() {
  $('stroke').checked = false;
  $('highlight').checked = false;
  for (var i = 0; i < CONTROLS.length; i++) $(CONTROLS[i].id).value = CONTROLS[i].def;
  renderControls();
  schedulePreview();
}

/* The yellow-word look (Resolve), as values for the controls above -- so nothing
   here is a hidden style, and every number it sets can still be moved. Measured
   on Resolve 21 at 1920x1080:
   Arial Black 68 px = 6.3 % of the height; a 7 px outline past the letters =
   10.5 % of 68 px (stroke_px rounds 7.14 to 7); Text+ centre y 0.130 = the
   stock caption centre 0.2 moved down by a 0.570 trim (01_traps.md 50.11). */
var LOOK = { font: 'Arial Black', stroke: true, highlight: true,
             mode: 'long', words: 'sentence',
             values: { size: 6.3, strokew: 10.5, posy: 0.57, posx: 0.5 } };

function applyLook() {
  for (var i = 0; i < CONTROLS.length; i++) {
    var c = CONTROLS[i];
    if (LOOK.values.hasOwnProperty(c.id)) $(c.id).value = LOOK.values[c.id];
  }
  $('stroke').checked = LOOK.stroke;
  $('highlight').checked = LOOK.highlight;
  $('mode').value = LOOK.mode;
  $('case').value = LOOK.words;
  /* A select ignores a value it has no option for and goes blank, so the font
     is only claimed when the list really holds it. */
  var fonts = $('font').options, found = false;
  for (var k = 0; k < fonts.length; k++) {
    if (fonts[k].value === LOOK.font) { $('font').value = LOOK.font; found = true; }
  }
  say(found ? 'Yellow-word look set: ' + LOOK.font + ', size ' + LOOK.values.size +
              '%, outline ' + LOOK.values.strokew + '%, yellow spoken word, ' +
              'whole phrases in sentence case'
            : LOOK.font + ' is not installed; the rest of the look was set', found ? '' : 'bad');
  renderControls();
  schedulePreview();
}

var VOICE_COLOURS = [
  { id: 'white', name: 'White', fill: [1, 1, 1], spoken: [1, 0.8667, 0] },
  { id: 'pink', name: 'Pink', fill: [1, 0.41, 0.71], spoken: [1, 1, 1] },
  { id: 'yellow', name: 'Yellow', fill: [1, 0.87, 0.2], spoken: [1, 1, 1] },
  { id: 'blue', name: 'Blue', fill: [0.36, 0.75, 1], spoken: [1, 1, 1] },
  { id: 'green', name: 'Green', fill: [0.45, 0.93, 0.45], spoken: [1, 1, 1] },
  { id: 'orange', name: 'Orange', fill: [1, 0.6, 0.2], spoken: [1, 1, 1] },
  { id: 'purple', name: 'Purple', fill: [0.78, 0.56, 1], spoken: [1, 1, 1] }
];

function remember(key, value) {
  try { localStorage.setItem('autocaption.' + key, JSON.stringify(value)); } catch (e) {}
}

function remembered(key, otherwise) {
  try { return JSON.parse(localStorage.getItem('autocaption.' + key)) || otherwise; }
  catch (e) { return otherwise; }
}

function voicePicks() { return $('voices').getElementsByTagName('select'); }

function choice(value, text) {
  var o = document.createElement('option');
  o.value = value;
  o.textContent = text;
  return o;
}

function fillVoices(sounds) {
  var known = remembered('voices', {});
  $('voices').innerHTML = '';
  for (var i = 0; i < sounds.length; i++) {
    var row = document.createElement('div');
    var label = document.createElement('label');
    var pick = document.createElement('select');
    row.className = 'field voice';
    pick.id = 'voice' + sounds[i].track;
    label.htmlFor = pick.id;
    label.textContent = label.title = sounds[i].name;
    pick.setAttribute('data-track', sounds[i].track);
    pick.setAttribute('data-name', sounds[i].name);
    pick.appendChild(choice('', 'Not a voice'));
    for (var k = 0; k < VOICE_COLOURS.length; k++) {
      pick.appendChild(choice(VOICE_COLOURS[k].id, VOICE_COLOURS[k].name));
    }
    pick.value = known[sounds[i].name] || '';
    pick.onchange = function () { saveVoices(); updateHint(); schedulePreview(); };
    row.appendChild(label);
    row.appendChild(pick);
    $('voices').appendChild(row);
  }
}

function saveVoices() {
  var known = remembered('voices', {}), picks = voicePicks();
  for (var i = 0; i < picks.length; i++) known[picks[i].getAttribute('data-name')] = picks[i].value;
  remember('voices', known);
}

function byVoice() { return $('source').value === 'voices'; }

function pickedVoices() {
  var picks = voicePicks(), found = [];
  for (var i = 0; i < picks.length; i++) {
    for (var k = 0; k < VOICE_COLOURS.length; k++) {
      if (picks[i].value === VOICE_COLOURS[k].id) {
        found.push({ name: picks[i].getAttribute('data-name'),
                     track: parseInt(picks[i].getAttribute('data-track'), 10),
                     fill: VOICE_COLOURS[k].fill, spoken: VOICE_COLOURS[k].spoken });
      }
    }
  }
  return found;
}

function captionsBefore() {
  var voices = pickedVoices(), said = [];
  for (var i = 0; i < voices.length; i++) {
    for (var k = 0; k < ctx.sounds.length; k++) {
      var s = ctx.sounds[k];
      if (s.track === voices[i].track && s.captions) said.push(s.captions + ' captions on ' + s.on);
    }
  }
  return said.join(' and the ');
}

function destination() {
  if (!byVoice()) return { voices: [], track: parseInt($('track').value, 10) };
  var voices = pickedVoices();
  if (voices.length) return { voices: voices, track: -1 };
  setStatus('Give at least one voice a colour first.', 'err');
  return null;
}

function writeVoices(voices, workdir) {
  try { fs.mkdirSync(workdir); } catch (e) {}
  var file = workdir + '/voices.json';
  fs.writeFileSync(file, JSON.stringify(voices));
  return file;
}

function renderVoices(voices, workdir) {
  var tracks = [];
  for (var i = 0; i < voices.length; i++) tracks.push(voices[i].track);
  return host('acRenderVoices(' + JSON.stringify(workdir) + ', ' + JSON.stringify(tracks) + ')')
    .then(function (r) {
      if (!r.ok) throw new Error(r.error);
      for (var i = 0; i < voices.length; i++) voices[i].media = r.paths[i];
      return writeVoices(voices, workdir);
    });
}

function showSource() {
  $('voices').hidden = !byVoice();
  $('trackRow').hidden = byVoice();
}

/* ---- load context -------------------------------------------------------- */

function loadContext() {
  return host('acContext()').then(function (c) {
    if (!c.ok) { showBlocked(c.error); ctx = null; return; }
    ctx = c;
    $('blocked').hidden = true;
    $('form').hidden = false;

    var track = $('track');
    track.innerHTML = '';
    if (RESOLVE) {
      /* Resolve never clears a track holding footage (resolve_host.py), so a
         brand-new track is offered first and is the default whenever the top
         track already holds anything. */
      var fresh = document.createElement('option');
      fresh.value = '-1';
      fresh.textContent = 'New track on top';
      track.appendChild(fresh);
    }
    for (var i = c.tracks.length - 1; i >= 0; i--) {
      var o = document.createElement('option');
      o.value = c.tracks[i].index;
      /* The host can describe a track itself (Resolve says which tracks hold
         footage and are never cleared); Premiere's wording otherwise. */
      o.textContent = c.tracks[i].name + (c.tracks[i].note ||
        (c.tracks[i].clips ? ' (' + c.tracks[i].clips + ' clips, will be cleared)' : ' (empty)'));
      if (RESOLVE && c.tracks[i].keep) o.disabled = true;
      track.appendChild(o);
    }
    if (RESOLVE) {
      /* The top track if it holds nothing the panel may not clear (empty, or
         its own captions); else a new one. ⚠️ Setting a select's value picks a
         DISABLED option too, so the match is made by hand and a disabled
         track -- even the one a run just used -- falls back to a new track. */
      var top = c.tracks[c.tracks.length - 1];
      var want = preferTrack !== null ? String(preferTrack)
               : (top && !top.keep ? String(top.index) : '-1');
      track.value = '-1';
      for (var k = 0; k < track.options.length; k++) {
        if (track.options[k].value === want && !track.options[k].disabled) track.value = want;
      }
      preferTrack = null;
    }
    fillPopTracks(c.tracks);
    fillVoices(c.sounds || []);
    if (!RESOLVE) readTrackSize();

    say((RESOLVE ? 'Timeline "' : 'Sequence "') + c.sequence + '", ' + c.width +
        'x' + c.height + ', ' + c.fps.toFixed(2) + ' fps');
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
      /* Resolve: captions are copies of a Text+ in the Media Pool, so with none
         there is nothing to place, and the message names the one drag that fixes
         it. Check again re-reads the Media Pool. */
      if (RESOLVE && !t.templates.length) {
        showBlocked(t.message || 'No Text+ template in the Media Pool.');
        return;
      }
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
  /* Resolve keeps projects in a database, not a file, so its host names a folder
     instead: the footage's own. */
  var dir = ctx.projectPath ? path.dirname(ctx.projectPath) : (ctx.srtDir || os.tmpdir());
  return (dir + '/' + ctx.sequence.replace(/[\\\/:*?"<>|]/g, '_') + '.srt').replace(/\\/g, '/');
}

function updateHint() {
  if (!ctx) return;
  if ($('source').value === 'selection' && !ctx.selectedClip) {
    $('hint').textContent = RESOLVE
      ? 'No clip under the playhead. Park the playhead on the clip to caption, or use Whole timeline.'
      : 'No clip selected in the timeline. Click one, or use Active sequence.';
    return;
  }
  if (byVoice() && !pickedVoices().length) {
    $('hint').textContent = voicePicks().length
      ? 'Give each voice a colour. Leave the game, the music and the sounds on "Not a voice".'
      : 'No audio track of this timeline holds a clip.';
    return;
  }
  var before = byVoice() ? captionsBefore() : '';
  var note = !byVoice() ? '' : before ? ' This run replaces the ' + before + '.'
    : ' Each voice gets its own track of captions, which its next run replaces.';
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

/* Resolve may have made the track a placement used ("New track on top").
   Pointing the selector at it keeps the next preview or Generate on the SAME
   track, instead of stacking a fresh one per slider move. */
function adoptTrack(r) {
  if (!RESOLVE || !(r.trackIndex >= 0)) return;
  preferTrack = r.trackIndex;
  var sel = $('track');
  if (sel.value !== '-1') return;
  var o = document.createElement('option');
  o.value = r.trackIndex;
  o.textContent = r.track + ' (captions, will be replaced)';
  sel.insertBefore(o, sel.options[1] || null);
  sel.value = String(r.trackIndex);
}

/* What the host READ BACK after placing -- in Resolve, what the Text+ inputs and
   the clips' frames now hold -- as opposed to anything this panel asked for. */
function sayNotes(r) {
  var notes = (r && r.notes) || [];
  for (var i = 0; i < notes.length; i++) say(notes[i]);
}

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
  var to = destination();
  if (!to) return;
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
    if (RESOLVE) args.push('--target', 'textplus', '--width', String(ctx.width),
                           '--highlight', $('highlight').checked ? 'on' : 'off');
    if (to.voices.length) args.push('--voices', writeVoices(to.voices, workdir));
    return python(args);
  }).then(function (out) {
    var d = JSON.parse(out);
    say('preview: ' + d.font_size + ' px, outline ' + d.stroke + ', ' + d.fits);
    return host('acPlace(' + JSON.stringify(d.manifest) + ', ' + to.track + ')');
  }).then(function (r) {
    if (!r.ok) throw new Error(r.error);
    adoptTrack(r);
    sayNotes(r);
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

/* ---- pop-in: animate captions ALREADY on a track ------------------------- *

   For captions that are already placed and, usually, already corrected by
   hand -- so this never re-bakes, re-places or clears anything. It only
   keyframes each clip's Motion effect; host.jsx acPopApply() has the
   mechanism and the reasons.

   The one number a script cannot read is where on screen a caption's middle
   is: Premiere exposes no bounding box, and 01_traps.md 25-29 is a long record
   of that geometry defeating every attempt to work it out from the template
   file. So it is a CONTROL, not a calculation, and "Test at playhead" pops one
   caption so the answer is checked by eye before every caption gets it.
   Moving a pop slider while a test is live re-plays it, like the preview.

   ⚠️ The pivot is sent as an OFFSET from the track's typical resting Motion
   position (the median), not per clip. A caption moved on its own through
   Motion keeps its own resting position, so its pivot moves with it. */

var POP_BATCH = 8;          // clips per evalScript, so the bar moves and
                            // Premiere is never frozen for one long call
var popTestAt = null;       // {track, start} of the caption under test
var popTimer = null;

function popControl(id) {
  for (var i = 0; i < POP_CONTROLS.length; i++) {
    if (POP_CONTROLS[i].id === id) return POP_CONTROLS[i];
  }
  return null;
}

/* How far past a clip's head a key may sit and still count as a pop's.
   Derived from the Length slider's own maximum, so re-popping at any length
   recognises every earlier pop -- and any key beyond it is someone's own
   animation, which is left alone. */
function popWindow() {
  return parseFloat($('popLen').max) + 0.1;
}

/* Remembered between sessions: the Centre value is a one-time calibration per
   template and frame shape, and re-finding it every time the panel opens would
   be the repetitive work this feature exists to remove. Wrapped, because
   storage can be unavailable and the panel must still work without it. */
function savePop() {
  try {
    var s = { track: $('popTrack').value };
    for (var i = 0; i < POP_CONTROLS.length; i++) {
      s[POP_CONTROLS[i].id] = controlValue(POP_CONTROLS[i]);
    }
    localStorage.setItem('autocaption.pop', JSON.stringify(s));
  } catch (e) {}
}

function loadPop() {
  try { return JSON.parse(localStorage.getItem('autocaption.pop')) || {}; }
  catch (e) { return {}; }
}

function restorePop() {
  var s = loadPop();
  for (var i = 0; i < POP_CONTROLS.length; i++) {
    var c = POP_CONTROLS[i], v = parseFloat(s[c.id]);
    if (isNaN(v)) continue;
    var lo = parseFloat($(c.id).min), hi = parseFloat($(c.id).max);
    $(c.id).value = Math.max(lo, Math.min(hi, v));
  }
}

/* No "will be cleared" here, unlike the Track list: this never clears a track,
   and the word beside the track holding your finished captions would read as
   a threat. Defaults to the last track used, else the highest one that holds
   anything -- captions sit on top. */
function fillPopTracks(tracks) {
  var sel = $('popTrack');
  var keep = sel.value || loadPop().track;
  sel.innerHTML = '';
  var fallback = null;
  for (var i = tracks.length - 1; i >= 0; i--) {
    var o = document.createElement('option');
    o.value = tracks[i].index;
    o.textContent = tracks[i].name + ' (' + tracks[i].clips + ' clip' +
                    (tracks[i].clips === 1 ? '' : 's') + ')';
    sel.appendChild(o);
    if (fallback === null && tracks[i].clips) fallback = String(tracks[i].index);
  }
  var has = false;
  for (var k = 0; k < sel.options.length; k++) {
    if (sel.options[k].value === String(keep)) has = true;
  }
  if (has) sel.value = String(keep);
  else if (fallback !== null) sel.value = fallback;
}

function popScan(t) {
  return host('acPopScan(' + t + ', ' + popWindow() + ')').then(function (s) {
    if (!s.ok) throw new Error(s.error);
    return s;
  });
}

function median(xs) {
  var s = xs.slice().sort(function (a, b) { return a - b; });
  var m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/* The settings for acPopApply, from the sliders and one scan of the track.
   Length is sent in FRAMES of this sequence, so 0.20 s is 6 keys at 29.97 and
   12 at 59.94 -- the same duration at any frame rate. */
function popSpec(scan) {
  var ys = [];
  for (var i = 0; i < scan.clips.length; i++) {
    var c = scan.clips[i];
    if (c.y !== null && c.y !== undefined && !c.why) ys.push(c.y);
  }
  var rest = ys.length ? median(ys) : 0.5;
  var centre = controlValue(popControl('popCentre')) / 100;
  return {
    frames: Math.max(2, Math.round(controlValue(popControl('popLen')) * scan.fps)),
    bounce: controlValue(popControl('popBounce')) / 100,
    d: centre - rest,
    win: popWindow(),
    rest: rest
  };
}

/* What a scan found, said once in plain terms. The first clip's in-point is
   printed on purpose: it is the time base every key is written in, and a
   wrong one is invisible any other way (host.jsx, above acPopApply). */
function popDescribe(scan, spec) {
  var first = null;
  for (var i = 0; i < scan.clips.length && !first; i++) {
    if (!scan.clips[i].why) first = scan.clips[i];
  }
  // A null here is a value the host could not read -- printed as '?' rather
  // than thrown on, because this line exists to REPORT what came back.
  var fmt = function (v, k, dp) { return v === null ? '?' : (v * k).toFixed(dp); };
  if (first) {
    say(scan.track + ': key times from in-point ' + fmt(first.inPoint, 1, 3) +
        's; resting Motion ' + fmt(first.x, 100, 1) + '% / ' +
        fmt(first.y, 100, 1) + '%, scale ' + fmt(first.scale, 1, 1));
  }
  say('pop: ' + spec.frames + ' frames, ' + Math.round(spec.bounce * 100) +
      '% bounce, growing from ' + ((spec.rest + spec.d) * 100).toFixed(1) +
      '% down the frame');
}

/* Send `clips` through `fn` (apply or remove) in batches, one after another.
   Stops at the first batch the host refuses outright -- see acPopApply. */
function popBatches(t, clips, call) {
  var total = { done: 0, keys: 0, skipped: [] };
  var chain = Promise.resolve();
  var batches = Math.ceil(clips.length / POP_BATCH);
  for (var b = 0; b < batches; b++) {
    (function (b) {
      chain = chain.then(function () {
        if (batches > 1) setProgress(Math.round(100 * b / batches));
        var part = clips.slice(b * POP_BATCH, (b + 1) * POP_BATCH);
        var items = JSON.stringify(part.map(function (c) { return [c.i, c.start]; }));
        return call(items).then(function (r) {
          if (!r.ok) throw new Error(r.error);
          total.done += r.done;
          total.keys += r.keys || 0;
          for (var i = 0; i < r.skipped.length; i++) total.skipped.push(r.skipped[i]);
        });
      });
    })(b);
  }
  return chain.then(function () { return total; });
}

function popApplyTo(t, clips, spec) {
  var arg = JSON.stringify({ frames: spec.frames, bounce: spec.bounce,
                             d: spec.d, win: spec.win });
  return popBatches(t, clips, function (items) {
    return host('acPopApply(' + t + ', ' + items + ', ' + arg + ')');
  });
}

/* Grouped, so 30 clips skipped for one reason read as one line, not thirty. */
function saySkipped(skipped) {
  var by = {};
  for (var i = 0; i < skipped.length; i++) {
    var w = skipped[i].why;
    (by[w] = by[w] || []).push('#' + (skipped[i].i + 1));
  }
  for (var why in by) {
    say('  left alone, ' + why + ': ' + by[why].slice(0, 12).join(' ') +
        (by[why].length > 12 ? ' +' + (by[why].length - 12) + ' more' : ''), 'bad');
  }
}

function popFailed(e) {
  setProgress(null);
  setStatus(e.message, 'err');
  say(e.message, 'bad');
}

function dropPopTest() {
  popTestAt = null;
  if (popTimer) { clearTimeout(popTimer); popTimer = null; }
}

function schedulePopTest() {
  if (!popTestAt) return;
  if (popTimer) clearTimeout(popTimer);
  popTimer = setTimeout(function () { popTimer = null; runPopTest(null); }, 300);
}

/* Pop ONE caption: the one under the playhead (`at` in seconds), or -- when
   `at` is null -- the one already under test, found again by its start time. */
function runPopTest(at) {
  if (busy || !ctx) return;
  var t = at === null ? popTestAt.track : parseInt($('popTrack').value, 10);
  var want = at === null ? popTestAt.start : at;
  setBusy(true);
  popScan(t).then(function (scan) {
    var hit = null;
    for (var i = 0; i < scan.clips.length; i++) {
      var c = scan.clips[i];
      var inside = at === null ? Math.abs(c.start - want) < 1e-3
                               : c.start <= want + 1e-6 && want < c.end;
      if (inside) hit = c;
    }
    if (!hit) {
      dropPopTest();
      throw new Error(at === null
        ? 'The caption under test is no longer on ' + scan.track + '.'
        : 'No caption under the playhead on ' + scan.track +
          '. Park the playhead on one and press Test again.');
    }
    if (hit.why) throw new Error('That caption is ' + hit.why + ', so it is left alone.');
    var spec = popSpec(scan);
    if (at !== null) popDescribe(scan, spec);
    return popApplyTo(t, [hit], spec).then(function (r) {
      if (!r.done) throw new Error('Not popped: ' + (r.skipped[0] ? r.skipped[0].why : 'unknown'));
      popTestAt = { track: t, start: hit.start };
      setStatus('Popped the caption at ' + hit.start.toFixed(2) + 's on ' + scan.track +
                '. Scrub it: it should grow out of its own middle. If it grows ' +
                'from above or below, move Centre and it re-plays.', 'ok');
    });
  }).catch(popFailed).then(function () { setBusy(false); });
}

function popTest() {
  if (busy || !ctx) return;
  host('acPlayheadJSON()').then(function (p) {
    if (!p || !(p.seconds >= 0)) {
      throw new Error('Premiere did not report the playhead, so there is no caption ' +
                      'to test on. Use Pop every caption, then Remove if it is wrong.');
    }
    runPopTest(p.seconds);
  }).catch(popFailed);
}

function popAll() {
  if (busy || !ctx) return;
  var t = parseInt($('popTrack').value, 10);
  dropPopTest();
  setBusy(true);
  setProgress(0);
  popScan(t).then(function (scan) {
    var todo = [], skipped = [];
    for (var i = 0; i < scan.clips.length; i++) {
      var c = scan.clips[i];
      if (c.why) skipped.push(c); else todo.push(c);
    }
    if (!todo.length) {
      saySkipped(skipped);
      throw new Error('Nothing on ' + scan.track + ' can be popped.');
    }
    var spec = popSpec(scan);
    say('--- pop ' + todo.length + ' caption' + (todo.length === 1 ? '' : 's') +
        ' on ' + scan.track + ' ---');
    popDescribe(scan, spec);
    setStatus('Popping ' + todo.length + ' captions on ' + scan.track + '...');
    return popApplyTo(t, todo, spec).then(function (r) {
      for (var i = 0; i < r.skipped.length; i++) skipped.push(r.skipped[i]);
      setProgress(100);
      saySkipped(skipped);
      say('popped ' + r.done + ', ' + r.keys + ' keys', 'good');
      setStatus('Popped ' + r.done + ' caption' + (r.done === 1 ? '' : 's') + ' on ' +
                scan.track + (skipped.length ? ', ' + skipped.length + ' left alone (see log)' : '') +
                '. Remove undoes it.', 'ok');
    });
  }).catch(popFailed).then(function () { setBusy(false); });
}

function popRemove() {
  if (busy || !ctx) return;
  var t = parseInt($('popTrack').value, 10);
  dropPopTest();
  setBusy(true);
  setProgress(0);
  popScan(t).then(function (scan) {
    var todo = [];
    for (var i = 0; i < scan.clips.length; i++) {
      if (scan.clips[i].state === 'ours') todo.push(scan.clips[i]);
    }
    if (!todo.length) {
      setProgress(null);
      setStatus('No popped captions on ' + scan.track + '.', 'ok');
      return;
    }
    return popBatches(t, todo, function (items) {
      return host('acPopRemove(' + t + ', ' + items + ', ' + popWindow() + ')');
    }).then(function (r) {
      setProgress(100);
      saySkipped(r.skipped);
      say('removed the pop from ' + r.done + ' caption' + (r.done === 1 ? '' : 's'), 'good');
      setStatus('Removed the pop from ' + r.done + ' caption' + (r.done === 1 ? '' : 's') +
                ' on ' + scan.track + '.', 'ok');
    });
  }).catch(popFailed).then(function () { setBusy(false); });
}

/* ---- resize: captions ALREADY on a track --------------------------------- *

   Scales every caption about its own centre -- host.jsx acResizeApply() has
   the geometry -- using the SAME Centre the pop uses, so a Centre already
   checked with the pop test is already right here.

   ⚠️ The slider is the TRACK'S TYPICAL SIZE, not a per-clip value. Resizing
   multiplies every caption by target / median, so a caption someone sized on
   its own keeps its proportion to the rest instead of being flattened to the
   same number. It also makes the button idempotent -- pressing it twice at
   80 % gives 80 %, not 64 % -- and reversible: 100 puts every caption back. */

/* The typical resting scale of every caption on a track that has Motion to
   scale, and the typical resting height of those same captions. */
function sizeStats(scan) {
  var todo = [], scales = [], ys = [];
  for (var i = 0; i < scan.clips.length; i++) {
    var c = scan.clips[i];
    if (c.state === 'skip' || !(c.scale > 0) || c.y === null || c.y === undefined) continue;
    todo.push(c); scales.push(c.scale); ys.push(c.y);
  }
  return { todo: todo, scale: todo.length ? median(scales) : null,
           y: todo.length ? median(ys) : null };
}

/* Put the slider on the size the captions ARE. Silent when there is nothing
   to read -- an empty track has no size, and the default is the honest
   answer for captions that were never resized. */
function readTrackSize() {
  var t = parseInt($('popTrack').value, 10);
  if (!(t >= 0)) return Promise.resolve();
  return popScan(t).then(function (scan) {
    var s = sizeStats(scan);
    if (s.scale === null) return;
    var c = SIZE_CONTROLS[0];
    var lo = parseFloat($(c.id).min), hi = parseFloat($(c.id).max);
    $(c.id).value = Math.max(lo, Math.min(hi, s.scale));
    renderControls();
    if (Math.abs(s.scale - 100) > 0.05) {
      say(scan.track + ' captions are at ' + s.scale.toFixed(1) + '% size' +
          (s.scale < lo || s.scale > hi ? ' -- outside the slider, which shows the nearest end' : ''),
          s.scale < lo || s.scale > hi ? 'bad' : '');
    }
  }).catch(function () {});   // a read that fails leaves the slider alone; the
                              // resize itself re-scans and reports properly
}

function resizeAll() {
  if (busy || !ctx) return;
  var t = parseInt($('popTrack').value, 10);
  var target = controlValue(SIZE_CONTROLS[0]);
  dropPopTest();
  setBusy(true);
  setProgress(0);
  popScan(t).then(function (scan) {
    var s = sizeStats(scan);
    if (!s.todo.length) throw new Error('Nothing on ' + scan.track + ' can be resized.');
    var g = target / s.scale;
    if (Math.abs(g - 1) < 1e-4) {
      setProgress(null);
      setStatus(scan.track + ' captions are already at ' + target + '%.', 'ok');
      return;
    }
    var centre = controlValue(popControl('popCentre')) / 100;
    var arg = JSON.stringify({ g: g, dy: centre - s.y });
    say('--- resize ' + s.todo.length + ' caption' + (s.todo.length === 1 ? '' : 's') +
        ' on ' + scan.track + ': ' + s.scale.toFixed(1) + '% -> ' + target +
        '%, about ' + (centre * 100).toFixed(1) + '% down the frame ---');
    setStatus('Resizing ' + s.todo.length + ' captions on ' + scan.track + '...');
    return popBatches(t, s.todo, function (items) {
      return host('acResizeApply(' + t + ', ' + items + ', ' + arg + ')');
    }).then(function (r) {
      setProgress(100);
      saySkipped(r.skipped);
      say('resized ' + r.done + ', ' + r.keys + ' values', 'good');
      setStatus('Resized ' + r.done + ' caption' + (r.done === 1 ? '' : 's') + ' on ' +
                scan.track + ' to ' + target + '%' +
                (r.skipped.length ? ', ' + r.skipped.length + ' left alone (see log)' : '') +
                '. Set 100 and resize again to undo.', 'ok');
    });
  }).catch(popFailed).then(function () {
    setBusy(false);
    // Re-read, so the slider states what the captions now are -- including
    // after a partial failure, when that is not what was asked for.
    readTrackSize();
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

/* Resolve picks "the clip" by the playhead, which moves while the panel is open,
   so it is read again right before it is used instead of trusted from the last
   load. (Premiere's selection is read at load, as it always was.) */
function refreshSelection() {
  return host('acContext()').then(function (c) {
    if (c && c.ok && ctx) ctx.selectedClip = c.selectedClip;
  });
}

function generate() {
  if (busy || !ctx) return;
  if (RESOLVE && $('source').value === 'selection') {
    // Held busy while the playhead is re-read, so a second click cannot start
    // a second run; released just before the run takes the panel itself.
    setBusy(true);
    refreshSelection().then(function () {
      setBusy(false);
      updateHint();
      startGenerate();
    }, function (e) {
      setBusy(false);
      setStatus(e.message, 'err');
    });
    return;
  }
  startGenerate();
}

function startGenerate() {
  if (busy || !ctx) return;

  var source = $('source').value;
  var to = destination();
  if (!to) return;
  var voices = to.voices, trackIndex = to.track;
  if (source === 'selection' && !ctx.selectedClip) {
    setStatus(RESOLVE ? 'No clip under the playhead. Park it on the clip to caption.'
                      : 'Select a clip in the timeline first.', 'err');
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
  } else if (byVoice()) {
    setStatus('Rendering each voice on its own...');
    media = renderVoices(voices, workdir);
  }

  media.then(function (mediaPath) {
    for (var v = 0; v < voices.length; v++) say('voice: ' + voices[v].name);
    if (!voices.length) say('source: ' + path.basename(mediaPath));
    var font = $('font').value;
    var args = [
      EXT + '/tools/run_job.py',
      voices.length ? '--voices' : '--media', mediaPath,
      '--workdir', workdir,
      '--srt', srt,
      '--mode', $('mode').value,
      '--case', $('case').value,
      '--names', $('names').value,
      '--stars', $('stars').checked ? 'on' : 'off',
      '--fps', String(ctx.fps),
      '--template', $('template').value,
      '--width', String(ctx.width),
      '--height', String(ctx.height)
    ].concat(styleArgs());
    if (font) args.push('--font', font);
    if (RESOLVE) args.push('--target', 'textplus',
                           '--highlight', $('highlight').checked ? 'on' : 'off');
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
    say(done.count + ' captions' +
        (done.templates ? ', ' + done.templates + ' templates' : '') + ', ' +
        done.seconds + 's transcribing', 'good');
    dropPreview();          // this run now owns the track
    dropPopTest();          // and may be replacing the caption under test
    setStatus('Placing ' + done.count + ' caption clips...');
    setProgress(92);
    return host('acPlace(' + JSON.stringify(done.manifest) + ', ' + trackIndex + ')')
      .then(function (r) { return { r: r, done: done }; });
  }).then(function (out) {
    if (!out.r.ok) {
      throw new Error(out.r.error +
        (out.r.rolledBack ? ' Removed ' + out.r.rolledBack + ' clips; timeline restored.' : ''));
    }
    adoptTrack(out.r);
    sayNotes(out.r);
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
$('recheck').onclick = function () { setStatus(''); loadContext(); };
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
  dropPopTest();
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
$('source').onchange = function () {
  showSource();
  if (RESOLVE && !busy && $('source').value === 'selection') {
    refreshSelection().then(updateHint, updateHint);
  } else {
    updateHint();
  }
};
$('preview').onclick = function () { if (!busy) placePreview(); };
$('reset').onclick = function () { if (!busy) resetSliders(); };
$('popTest').onclick = popTest;
$('popAll').onclick = popAll;
$('popRemove').onclick = popRemove;
$('popTrack').onchange = function () { dropPopTest(); savePop(); readTrackSize(); };
$('resizeAll').onclick = resizeAll;
/* One wiring pass over the table, so a new control is a row and nothing else.
   `input` fires while dragging and on every keystroke; the readout has to track
   the handle live, so it updates on every event and only the expensive re-bake
   is debounced. */
for (var s = 0; s < ALL_CONTROLS.length; s++) {
  (function (c) {
    $(c.id).oninput = function () { renderControls(); changed(c); };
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
  })(ALL_CONTROLS[s]);
}
/* ⚠️ The IIFE is not decoration. `var` is function-scoped, so a handler that
   closed over the loop variable would see the LAST control for every row --
   four revert buttons all resetting Horizontal. ES5 has no `let` here. */

/* A checkbox has no `input` drag to debounce, but it goes through the SAME
   debounce anyway: a click while a slider's 300 ms window is still open would
   otherwise start a second bake and the two would race onto the same track. */
$('stroke').onchange = function () { renderControls(); schedulePreview(); };
$('highlight').onchange = function () { schedulePreview(); };
$('look').onclick = function () { if (!busy) applyLook(); };
$('names').value = remembered('names', '');
$('names').onchange = function () { remember('names', $('names').value); };
$('stars').checked = remembered('stars', false);
$('stars').onchange = function () { remember('stars', $('stars').checked); };
restorePop();
renderControls();

if (RESOLVE) {
  /* Resolve's API cannot read the timeline selection, so the second source is
     the clip under the playhead. Resize, pop-in and the style matrix have no
     Resolve side yet (resolve_host.py answers them with a refusal), so their
     controls are not shown rather than shown dead. */
  $('source').options[0].textContent = 'Whole timeline';
  $('source').options[1].textContent = 'Clip under playhead';
  $('source').appendChild(choice('voices', 'Voice tracks, a colour each'));
  $('bisect').hidden = true;
  $('existing').hidden = true;
  /* The yellow spoken word is a Text+ comp; a .mogrt caption has none. */
  $('highlightRow').hidden = false;
  $('look').hidden = false;
}

if (!cep && !RESOLVE) {
  showBlocked('This panel must run inside Premiere Pro or DaVinci Resolve.');
} else if (!fs.existsSync(PYTHON)) {
  showBlocked('Python environment missing at .venv. The speech engine is not installed.');
} else {
  loadContext();
}
