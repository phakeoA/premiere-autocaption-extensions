/* The Resolve half of js/main.js's host() bridge, EXECUTED under Windows Script
   Host's JScript (an ES3 engine). Run by tools/check_resolve_host.py; not by hand.

       cscript //nologo //E:jscript tools/check_resolve_host.js js/main.js

   In Resolve, main.js PARSES each host('acX(...)') string into {call, args} for
   tools/resolve_host.py. This runs main.js's own parseHostCall -- cut out of the
   file between `var HOST_CALLS` and `function resolveHost`, never copied -- on
   call strings built exactly the way main.js builds them. */

function readUtf8(p) {
    var s = new ActiveXObject("ADODB.Stream");
    s.Type = 2;
    s.Charset = "utf-8";
    s.Open();
    s.LoadFromFile(p);
    var t = s.ReadText();
    s.Close();
    return t;
}

var passed = 0, failed = 0;
function ok(cond, msg) {
    if (cond) { passed++; WScript.Echo("ok    " + msg); }
    else { failed++; WScript.Echo("FAIL  " + msg); }
}

/* JScript has no JSON object; Electron does. The parse is the only part of
   JSON the parser uses, so it is supplied here and nothing else is. */
var JSON = { parse: function (s) { return eval("(" + s + ")"); } };

var src = readUtf8(WScript.Arguments(0));
var from = src.indexOf("var HOST_CALLS"), to = src.indexOf("function resolveHost");
if (from < 0 || to < from) {
    WScript.Echo("FAIL  main.js has no `var HOST_CALLS ... function resolveHost` span to test");
    WScript.Echo("0 passed, 1 failed");
    WScript.Quit(1);
}
eval(src.substring(from, to));

/* What JSON.stringify gives for a plain string: the only way main.js puts a
   string into a call. ES3 has no JSON, so it is spelled out. */
function q(s) { return '"' + s.replace(/\\/g, "\\\\").replace(/"/g, '\\"') + '"'; }

/* A canonical rendering of a parsed value, keys sorted, for exact comparison. */
function ser(v) {
    if (v === null) return "null";
    var t = typeof v;
    if (t === "number" || t === "boolean") return String(v);
    if (t === "string") return q(v);
    var parts = [], i;
    if (v instanceof Array) {
        for (i = 0; i < v.length; i++) parts.push(ser(v[i]));
        return "[" + parts.join(",") + "]";
    }
    var keys = [];
    for (var k in v) if (v.hasOwnProperty(k)) keys.push(k);
    keys.sort();
    for (i = 0; i < keys.length; i++) parts.push(q(keys[i]) + ":" + ser(v[keys[i]]));
    return "{" + parts.join(",") + "}";
}

var r = parseHostCall("acContext()");
ok(r.call === "acContext" && r.args.length === 0, "acContext() -> no arguments");

var manifest = "C:/Users/x/AppData/Local/Temp/autocaption_1696/manifest.json";
r = parseHostCall("acPlace(" + q(manifest) + ", " + 3 + ")");
ok(r.call === "acPlace" && r.args[0] === manifest && r.args[1] === 3,
   "acPlace(path, 3) -> the path and the track, untouched");

r = parseHostCall("acPlace(" + q(manifest) + ", " + parseInt("-1", 10) + ")");
ok(r.args[1] === -1, "acPlace(path, -1) keeps the New-track sentinel");

var awkward = 'D:\\tmp\\a "quoted" b\\mixdown.wav';
r = parseHostCall("acRenderAudio(" + q(awkward) + ")");
ok(r.call === "acRenderAudio" && r.args[0] === awkward,
   "quotes, spaces and backslashes in a path survive the round trip");

r = parseHostCall("acPopApply(2, [[0,1.5],[3,7.25]], " +
                  '{"frames":6,"bounce":0.1,"d":0.02,"win":0.6})');
ok(ser(r.args) === '[2,[[0,1.5],[3,7.25]],{"bounce":0.1,"d":0.02,"frames":6,"win":0.6}]',
   "nested arrays and objects arrive as data: " + ser(r.args));

/* Known-bad: a name outside HOST_CALLS must THROW here, so it can never reach
   Resolve as a call with no handler. If this passes, the stubs are leaking. */
var threw = false;
try { parseHostCall("acDiagnose()"); } catch (e) { threw = true; }
ok(threw, "a host call that is not in HOST_CALLS throws (known-bad)");

/* Known-good twin of the above, so the throw is about the NAME, not the parser. */
threw = false;
try { parseHostCall("acPlayheadJSON()"); } catch (e) { threw = true; }
ok(!threw, "a listed call with the same shape does not throw (known-good)");

WScript.Echo(passed + " passed, " + failed + " failed");
WScript.Quit(failed ? 1 : 0);
