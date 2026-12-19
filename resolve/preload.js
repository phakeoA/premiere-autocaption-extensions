/* Runs in the panel's own window before ../index.html (contextIsolation is off),
   so this object is how js/main.js knows it is inside DaVinci Resolve, and where
   the repo -- its tools and its .venv -- actually is. */

const fs = require('fs');
const path = require('path');

window.AUTOCAPTION_RESOLVE = {
  root: path.dirname(fs.realpathSync(__dirname))
};
