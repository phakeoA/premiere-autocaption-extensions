/* AutoCaption for DaVinci Resolve Studio -- a Workflow Integration plugin.

   Resolve starts this Electron app from Workspace > Workflow Integrations. It
   shows the SAME panel Premiere loads (../index.html, ../js/main.js); preload.js
   tells that panel it is inside Resolve, and its host() calls then go to
   tools/resolve_host.py instead of host.jsx.

   Compatibility mode (nodeIntegration on, contextIsolation off), deliberately:
   the panel spawns Python with child_process exactly as it does under CEP, and
   Blackmagic ships this mode for plugins like it (Developer/Workflow
   Integrations/Examples/CompatibleSamplePlugin). The window only ever loads this
   repo's own local files. */

const { app, BrowserWindow } = require('electron');
const fs = require('fs');
const path = require('path');

/* Resolve reaches this folder through a junction in its Workflow Integration
   Plugins folder (install.cmd). realpath finds the repo behind it: without it,
   '..' is the plugins folder, not the panel. */
const HERE = fs.realpathSync(__dirname);
const ROOT = path.dirname(HERE);

function createWindow() {
  const win = new BrowserWindow({
    width: 400,
    height: 920,
    useContentSize: true,
    title: 'AutoCaption',
    backgroundColor: '#2b2b2b',     // the panel's --bg, so it never flashes white
    webPreferences: {
      preload: path.join(HERE, 'preload.js'),
      nodeIntegration: true,
      contextIsolation: false,
      sandbox: false
    }
  });
  win.setMenu(null);
  win.on('close', function () { app.quit(); });
  win.loadFile(path.join(ROOT, 'index.html'));
}

app.on('ready', createWindow);
app.on('window-all-closed', function () { app.quit(); });
