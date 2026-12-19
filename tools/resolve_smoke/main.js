/* A HIDDEN run of the Resolve panel, under DaVinci Resolve's own Electron.
   Started by tools/check_resolve_panel.py; not part of the plugin.

   Loads ../../index.html the way resolve/main.js does -- same preload, same web
   preferences -- waits until the panel has settled (blocked or showing its
   form), writes what it shows plus every console warning and error to the file
   named by AUTOCAPTION_SMOKE_OUT, and quits. userData goes beside that file, so
   nothing is written to AppData. */

const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');
const OUT = process.env.AUTOCAPTION_SMOKE_OUT;
app.setPath('userData', path.join(path.dirname(OUT), 'electron-userdata'));

const messages = [];

/* Runs INSIDE the page. Plain ES5, serialised with toString(). */
function snapshot() {
  var $ = function (id) { return document.getElementById(id); };
  var texts = function (sel) {
    return Array.prototype.map.call(sel.options, function (o) {
      return (o.disabled ? '[disabled] ' : '') + o.textContent;
    });
  };
  var blocked = !$('blocked').hidden, form = !$('form').hidden;
  var log = $('log').innerText;
  return {
    // The form appears after the context and BEFORE the template check, which
    // can still block it; the font list is the last thing a full load does.
    settled: blocked || (form && /fonts available|Could not read installed fonts/.test(log)),
    resolveFlag: !!window.AUTOCAPTION_RESOLVE,
    blocked: blocked,
    blockedWhy: $('blockedWhy').textContent,
    form: form,
    sources: texts($('source')),
    tracks: texts($('track')),
    templates: texts($('template')),
    bisectHidden: $('bisect').hidden,
    existingHidden: $('existing').hidden,
    highlightShown: !$('highlightRow').hidden && !$('look').hidden,
    log: log
  };
}

/* Runs INSIDE the page once it has settled: presses "Yellow-word look" and reads
   back what the controls -- and styleArgs(), the flags a run would send -- now
   hold. Nothing reaches Resolve: with no preview live, the button only moves
   controls. */
function pressLook() {
  var $ = function (id) { return document.getElementById(id); };
  if ($('form').hidden) return null;
  $('look').click();
  return {
    font: $('font').value, size: $('size').value, strokew: $('strokew').value,
    posy: $('posy').value, posx: $('posx').value, stroke: $('stroke').checked,
    highlight: $('highlight').checked, args: styleArgs()
  };
}

app.on('ready', function () {
  const win = new BrowserWindow({
    show: false,
    width: 400,
    height: 920,
    webPreferences: {
      preload: path.join(ROOT, 'resolve', 'preload.js'),
      nodeIntegration: true,
      contextIsolation: false,
      sandbox: false
    }
  });
  // Electron 36 passes the details on the event; older builds passed them as
  // arguments. Both are read so a level is never lost.
  win.webContents.on('console-message', function (e, level, message) {
    const lv = (e && e.level !== undefined) ? e.level : level;
    const text = (e && e.message) || message;
    if (lv === 'warning' || lv === 'error' || lv === 2 || lv === 3) {
      messages.push(String(lv) + ': ' + text);
    }
  });
  win.webContents.on('render-process-gone', function (e, details) {
    messages.push('render process gone: ' + JSON.stringify(details));
  });
  win.loadFile(path.join(ROOT, 'index.html'));

  let waited = 0;
  const timer = setInterval(function () {
    waited += 500;
    win.webContents.executeJavaScript('(' + snapshot.toString() + ')()').then(function (s) {
      if (!s.settled && waited < 60000) return;
      clearInterval(timer);
      s.timedOut = !s.settled;
      win.webContents.executeJavaScript('(' + pressLook.toString() + ')()').then(function (look) {
        s.look = look;
      }, function (err) {
        s.look = { error: String(err) };
      }).then(function () {
        s.messages = messages;
        fs.writeFileSync(OUT, JSON.stringify(s, null, 1));
        app.quit();
      });
    }, function (err) {
      if (waited < 60000) return;
      clearInterval(timer);
      fs.writeFileSync(OUT, JSON.stringify({ settled: false, error: String(err), messages: messages }));
      app.quit();
    });
  }, 500);
});
