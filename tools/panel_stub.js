var SEEN = { hosts: [], jobs: [], previews: [], files: [] };

(function () {
  var CONTEXT = {
    ok: true, host: 'resolve', sequence: 'Edit 1', project: 'Test', fps: 60, width: 1920, height: 1080,
    duration: 60, projectPath: '', srtDir: 'C:/clips', selectedClip: null,
    tracks: [{ index: 0, name: 'V1', clips: 4, keep: 4, note: ' (4 clips, not captions: never cleared)' },
             { index: 1, name: 'V2', clips: 0, keep: 0, note: ' (empty)' },
             { index: 2, name: 'V3 Ann captions', clips: 7, keep: 0, note: ' (7 captions, will be replaced)' }],
    usualTrack: -1,
    sounds: [{ track: 1, name: 'Ann', on: 'V3', captions: 7 },
             { track: 2, name: 'Ben with a very long track name', on: '', captions: 0 },
             { track: 3, name: 'A3', on: '', captions: 0 }]
  };
  var HOST = {
    acContext: function () { return CONTEXT; },
    acTemplates: function () { return { ok: true, templates: [{ name: 'Text+', path: 'mp:1' }] }; },
    acPlayheadJSON: function () { return { ok: true, seconds: 5 }; },
    acClearTrack: function () { return { ok: true, removed: 0, before: 0 }; },
    acRenderAudio: function (path) { return { ok: true, path: path }; },
    acRenderVoices: function (folder, tracks) {
      return { ok: true, paths: tracks.map(function (t) { return folder + '/voice_' + t + '.wav'; }), notes: ['the mutes are odd'] };
    },
    acPlace: function (manifest, track) {
      return track < 0 ? { ok: true, placed: 7, track: 'V3 and V4', trackIndex: -1, notes: ['Ann: placed'] }
                       : { ok: true, placed: 5, track: 'V2', trackIndex: 1, notes: [] };
    }
  };

  function answer(script, args, request) {
    if (/resolve_host/.test(script)) {
      SEEN.hosts.push(request);
      return HOST[request.call].apply(null, request.args);
    }
    if (/list_fonts/.test(script)) return { fonts: ['Arial', 'Arial Black'], count: 2 };
    if (/preview_clip/.test(script)) {
      SEEN.previews.push(args);
      return { manifest: 'C:/m.json', text: 'THE QUICK', font_size: 68, stroke: 'off', fits: 'yes' };
    }
    SEEN.jobs.push(args);
    return { stage: 'done', pct: 100, manifest: 'C:/m.json', srt: 'C:/clips/Edit 1.srt', count: 7, templates: 0, seconds: 1 };
  }

  function spawn(exe, args) {
    var heard = { data: [], close: [] }, waits = /resolve_host/.test(args[0]);
    function finish(request) {
      setTimeout(function () {
        var text = JSON.stringify(answer(args[0], args.slice(1), request)) + '\n';
        heard.data.forEach(function (f) { f(text); });
        heard.close.forEach(function (f) { f(0); });
      }, 1);
    }
    if (!waits) finish();
    return {
      stdout: { on: function (name, f) { heard.data.push(f); } },
      stderr: { on: function () {} },
      on: function (name, f) { if (name === 'close') heard.close.push(f); },
      stdin: { end: function (text) { finish(JSON.parse(text)); } }
    };
  }

  var MODULES = {
    child_process: { spawn: spawn },
    fs: {
      existsSync: function () { return true; },
      mkdirSync: function () {},
      statSync: function () { throw new Error('nothing there'); },
      writeFileSync: function (file, text) { SEEN.files.push(JSON.parse(text)); }
    },
    path: {
      join: function () { return Array.prototype.join.call(arguments, '/'); },
      basename: function (file) { return file.split('/').pop(); },
      dirname: function (file) { return file.split('/').slice(0, -1).join('/'); }
    },
    os: { tmpdir: function () { return 'C:/temp'; } }
  };
  window.require = function (name) { return MODULES[name]; };
  window.AUTOCAPTION_RESOLVE = { root: 'C:/addon' };
  window.onerror = function (message) { SEEN.error = String(message); };
})();
