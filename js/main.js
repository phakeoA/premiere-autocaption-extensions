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
var fontPaths = {};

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
var PYTHON = EXT + '/.venv/Scripts/python.exe';
var PREVIEW_PNG = path.join(os.tmpdir(), 'autocaption_preview.png').replace(/\\/g, '/');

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

function python(args) {
  return new Promise(function (resolve, reject) {
    var proc = cp.spawn(PYTHON, args, { cwd: EXT });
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
  busy = state;
  $('go').disabled = state;
  $('go').textContent = state ? 'Working...' : 'Generate captions';
  var ids = ['source', 'track', 'mode', 'case', 'template', 'font'];
  for (var i = 0; i < ids.length; i++) $(ids[i]).disabled = state;
}

/* ---- preview ------------------------------------------------------------- *
   Drawn by the SAME renderer that draws the real overlay, so what is shown is
   what lands on the timeline. Debounced: dragging a slider would otherwise spawn
   a Python process per pixel. */

function previewBox() {
  // Fit the preview to the panel as docked. A fixed box overflowed a narrow
  // dock on 16:9 and wasted space on 9:16.
  var avail = Math.max(120, $('previewWrap').clientWidth - 16);
  return { w: Math.min(avail, 520), h: 420 };
}

var previewTimer = null;
var previewRunning = false;
var previewPending = false;

function schedulePreview() {
  $('previewWrap').className = 'stale';
  if (previewTimer) clearTimeout(previewTimer);
  previewTimer = setTimeout(renderPreview, 180);
}

function renderPreview() {
  if (!ctx) return;
  if (previewRunning) { previewPending = true; return; }
  previewRunning = true;

  var args = [
    EXT + '/tools/render_captions.py', '--preview',
    '--text', 'IN A VERY CHINESE TIME',
    '--size-pct', '5.0',
    '--y', '0.78',
    '--width', String(ctx.width),
    '--height', String(ctx.height),
    '--fit-w', String(previewBox().w),
    '--fit-h', String(previewBox().h),
    '--out', PREVIEW_PNG
  ];
  var font = $('font').value;
  if (font && fontPaths[font]) args.push('--font', fontPaths[font]);

  python(args).then(function (out) {
    var d = {};
    try { d = JSON.parse(out); } catch (e) {}
    var img = $('preview');
    if (d.w && d.h) { img.width = d.w; img.height = d.h; }
    // Cache-buster: the path never changes, so the view would reuse the old image.
    img.src = 'file:///' + PREVIEW_PNG + '?t=' + Date.now();
    $('previewNote').textContent =
      ctx.width + 'x' + ctx.height + '  ' + (d.px || '?') + 'px text';
    $('previewWrap').className = '';
  }).catch(function (e) {
    $('previewNote').textContent = 'Preview failed: ' + e.message;
    $('previewWrap').className = '';
  }).then(function () {
    previewRunning = false;
    if (previewPending) { previewPending = false; renderPreview(); }
  });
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

function loadFonts() {
  if (Object.keys(fontPaths).length) return Promise.resolve();
  return python([EXT + '/tools/list_fonts.py']).then(function (out) {
    var d = JSON.parse(out);
    fontPaths = d.paths;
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
    say('Could not read installed fonts: ' + e.message, 'bad');
  });
}

/* The .srt goes beside the source video. A sequence mixdown has no source video,
   so it goes beside the project instead. Shown up front rather than discovered. */
function srtTarget() {
  if (!ctx) return null;
  if ($('source').value === 'selection' && ctx.selectedMedia) {
    return ctx.selectedMedia.replace(/\.[^.\\\/]+$/, '') + '.srt';
  }
  var dir = ctx.projectPath ? path.dirname(ctx.projectPath) : os.tmpdir();
  return (dir + '/' + ctx.sequence.replace(/[\\\/:*?"<>|]/g, '_') + '.srt').replace(/\\/g, '/');
}

function updateHint() {
  if (!ctx) return;
  if ($('source').value === 'selection' && !ctx.selectedMedia) {
    $('hint').textContent = 'No clip selected in the Project panel. Select one, or use Active sequence.';
    return;
  }
  $('hint').textContent = 'Subtitles saved to ' + path.basename(srtTarget()) +
                          '. Everything else is deleted when the run ends.';
}

/* ---- the run ------------------------------------------------------------- */

function runJob(args, onProgress) {
  return new Promise(function (resolve, reject) {
    var proc = cp.spawn(PYTHON, args, { cwd: EXT });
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
  if (source === 'selection' && !ctx.selectedMedia) {
    setStatus('Select a clip in the Project panel first.', 'err');
    return;
  }

  var workdir = path.join(os.tmpdir(), 'autocaption_' + Date.now()).replace(/\\/g, '/');
  var srt = srtTarget();

  setBusy(true);
  setProgress(0);
  setStatus('Preparing...');
  say('--- run started ---');

  var media = Promise.resolve(ctx.selectedMedia);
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
      '--height', String(ctx.height),
      '--duration', String(ctx.duration || 0)
    ];
    if (font) args.push('--font', font);
    return runJob(args, function (msg) {
      if (msg.pct != null) setProgress(msg.pct);
      if (msg.msg) { setStatus(msg.msg); say(msg.msg); }
    });
  }).then(function (done) {
    say(done.count + ' captions, ' + done.templates + ' templates, ' +
        done.seconds + 's transcribing', 'good');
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
$('bisect').onclick = function () {
  var t = parseInt($('track').value, 10);
  say('--- bisect on V' + (t + 1) + ' ---');
  host('acBisect(' + t + ')').then(function (r) {
    if (!r.ok) return say(r.error, 'bad');
    r.report.split(' | ').forEach(function (l) { say(l); });
  }).catch(function (e) { say(e.message, 'bad'); });
};
$('source').onchange = updateHint;
$('font').onchange = schedulePreview;
$('template').onchange = schedulePreview;

if (!cep) {
  showBlocked('This panel must run inside Premiere Pro.');
} else if (!fs.existsSync(PYTHON)) {
  showBlocked('Python environment missing at .venv. The speech engine is not installed.');
} else {
  loadContext();
}
