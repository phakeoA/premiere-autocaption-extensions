(function () {
  function by(id) { return document.getElementById(id); }
  function pick(id, value) { by(id).value = value; by(id).onchange(); }
  function look() {
    return { voices: !by('voices').hidden, track: !by('trackRow').hidden, status: by('status').textContent,
             hint: by('hint').textContent, rows: voicePicks().length };
  }
  function rested(then) {
    setTimeout(function () { if (busy || by('go').disabled) rested(then); else then(); }, 20);
  }

  var out = { seen: SEEN };
  var steps = [
    function () { out.opened = look(); out.chosen = by('track').value; out.sources = [].map.call(by('source').options, function (o) { return o.value; }); },
    function () {
      pick('source', 'voices');
      out.voices = look();
      out.nobody = ['go', 'preview'].map(function (id) {
        by('recheck').click();
        by(id).click();
        return look().status;
      });
      out.early = SEEN.jobs.length + SEEN.previews.length;
    },
    function () {
      pick('voice1', 'white');
      pick('voice2', 'pink');
      by('names').value = 'Zoltan, Mira Voss';
      by('names').onchange();
      by('stars').checked = true;
      by('stars').onchange();
      by('look').click();
      out.look = { mode: by('mode').value, words: by('case').value };
      out.warned = look().hint;
      by('go').click();
      out.running = { names: by('names').disabled, voice: by('voice1').disabled };
    },
    function () { out.done = look(); out.log = by('log').textContent; out.after = { names: by('names').disabled, voice: by('voice1').disabled }; },
    function () { by('preview').click(); },
    function () { loadContext(); },
    function () { out.again = [].map.call(voicePicks(), function (p) { return p.value; }); },
    function () { pick('source', 'sequence'); pick('track', '1'); out.whole = look(); by('go').click(); },
    function () { out.last = look(); out.kept = remembered('voices', null); }
  ];

  function next() {
    if (steps.length) {
      try { steps.shift()(); } catch (e) { out.error = String(e); steps = []; }
      return rested(next);
    }
    var result = document.createElement('pre');
    result.id = 'result';
    result.textContent = JSON.stringify(out);
    document.body.appendChild(result);
  }
  by('track').onchange = function () {};
  rested(next);
})();
