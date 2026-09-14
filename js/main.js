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
             'size', 'posy', 'posx', 'preview', 'reset'];
  for (var i = 0; i < ids.length; i++) $(ids[i]).disabled = state;
  /* Set LAST. This loop walks a hand-written id list, and a name that is not in
     index.html throws here -- with `busy` already true if it were set first,
     which wedges the panel on "Working..." with nothing in the log and no way
     back. Assigning after the loop means a throw leaves the flag untouched. */
  busy = state;
}

/* ---- the style sliders --------------------------------------------------- */

/* SIZE is the primary control and position is a fine trim, because that is what
   was measured: the stock template already places the caption correctly, and
   every y this project tried moved it away from right (01_traps.md 28).

   🔑 STOCK MEANS SEND NOTHING. A trim sitting at 0.5 does not transmit --x/--y at
   all, so the template's own Position param is never rewritten. That is the
   project's standing rule -- every field we do not write is one the template
   keeps, and the template has been right every time it was actually looked at.
   The readout says "stock" rather than "0.500" so the difference is visible. */
var STOCK = { size: 10.7, posy: 0.5, posx: 0.5 };

function styleArgs() {
  var args = [];
  args.push('--size-pct', $('size').value);
  /* Compared as NUMBERS. An input's .value is a string, so '0.5' === 0.5 is
     false and a stock slider would have sent a position on every run. */
  if (parseFloat($('posy').value) !== STOCK.posy) args.push('--y', $('posy').value);
  if (parseFloat($('posx').value) !== STOCK.posx) args.push('--x', $('posx').value);
  return args;
}

function renderSliderLabels() {
  $('sizeOut').textContent = parseFloat($('size').value).toFixed(1) + '%';
  var pairs = [['posy', 'posyOut'], ['posx', 'posxOut']];
  for (var i = 0; i < pairs.length; i++) {
    var v = parseFloat($(pairs[i][0]).value);
    var out = $(pairs[i][1]);
    var stock = v === STOCK[pairs[i][0]];
    out.textContent = stock ? 'stock' : v.toFixed(3);
    out.className = stock ? 'stock' : '';
  }
}

function resetSliders() {
  $('size').value = STOCK.size;
  $('posy').value = STOCK.posy;
  $('posx').value = STOCK.posx;
  renderSliderLabels();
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
    say('preview: ' + d.font_size + ' px, ' + d.fits);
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
      '--width', String(ctx.width),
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
   of its own. Cell 7 MUST be invisible; if it is not, position writes are inert
   and every other reading is void. */
$('bisect').onclick = function () {
  if (busy) return;
  // ctx is read below to size the matrix; without it the args array throws
  // before the promise chain exists, which would strand the panel busy.
  if (!ctx) return say('No sequence context yet - press Recheck.', 'bad');
  var t = parseInt($('track').value, 10);
  var workdir = path.join(os.tmpdir(), 'autocaption_matrix_' + Date.now())
    .replace(/\\/g, '/');
  setBusy(true);
  dropPreview();
  say('--- style matrix on V' + (t + 1) + ' ---');

  var args = [
    EXT + '/tools/style_matrix.py',
    '--template', $('template').value,
    '--workdir', workdir,
    '--width', String(ctx.width),
    '--height', String(ctx.height),
    '--fps', String(ctx.fps)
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
    say('NOW SCRUB V' + (t + 1) + '. Cell 7 at 21s MUST be invisible.');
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
/* `input` fires while dragging, `change` on keyboard and on release. The label
   must track the handle, so it is updated on every input event; only the
   expensive re-bake is debounced. */
var sliders = ['size', 'posy', 'posx'];
for (var s = 0; s < sliders.length; s++) {
  $(sliders[s]).oninput = function () { renderSliderLabels(); schedulePreview(); };
}
renderSliderLabels();

if (!cep) {
  showBlocked('This panel must run inside Premiere Pro.');
} else if (!fs.existsSync(PYTHON)) {
  showBlocked('Python environment missing at .venv. The speech engine is not installed.');
} else {
  loadContext();
}
