/* The pop-in path of jsx/host.jsx, EXECUTED -- under Windows Script Host's
   JScript, which is an ES3 engine like ExtendScript's (no JSON, no .map), so
   the code runs in the language it ships in rather than a newer one that would
   forgive it (01_traps.md 4). Run by tools/check_pop.py; not by hand.

       cscript //nologo //E:jscript tools/check_pop.js jsx/host.jsx

   Premiere is replaced by a mock of the documented ComponentParam surface
   (isTimeVarying, setTimeVarying, getKeys, addKey, setValueAtKey, removeKey,
   getValueAtKey, getValueAtTime, getValue, setValue). The mock proves the
   LOGIC -- what gets keyed, what is left alone, what the numbers are. It
   cannot prove Premiere renders it; only scrubbing a real timeline does that.

   Every rule is checked on a known-good AND a known-bad case, so a pass means
   the check could have failed. */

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

eval(readUtf8(WScript.Arguments(0)));

var passed = 0, failed = 0;
function ok(cond, msg) {
    if (cond) { passed++; WScript.Echo("ok    " + msg); }
    else { failed++; WScript.Echo("FAIL  " + msg); }
}
function parse(reply) { return eval("(" + reply + ")"); }

/* ---- the curve ------------------------------------------------------------ */

function numericPeak(c) {
    var peak = 0;
    for (var u = 0; u <= 1; u += 1e-4) {
        var v = u - 1, y = 1 + (c + 1) * v * v * v + c * v * v;
        if (y > peak) peak = y;
    }
    return peak;
}

var c10 = acBackConstant(0.10);
ok(Math.abs(c10 - 1.70158) < 1e-3, "bounce 10% solves to c=" + c10 + " (easeOutBack's 1.70158)");
var f6 = acPopCurve(6, c10), pct = [];
for (var i = 0; i < f6.length; i++) pct.push(Math.round(f6[i] * 100));
ok(pct.join(" ") === "55 88 105 110 108 103 100", "6 frames at 10%: " + pct.join(" "));

var bounces = [0.05, 0.10, 0.20, 0.30];
for (i = 0; i < bounces.length; i++) {
    var got = numericPeak(acBackConstant(bounces[i])) - 1;
    ok(Math.abs(got - bounces[i]) < 1e-3,
       "asked for " + bounces[i] * 100 + "% bounce, the curve peaks at " + Math.round(got * 1000) / 10 + "%");
}
// Known-bad: the same measurement must notice a wrong constant.
ok(Math.abs(numericPeak(1.0) - 1.10) > 0.01, "calibration: a wrong constant (1.0) is NOT reported as 10%");

ok(acBackConstant(0) === 0, "bounce 0 is a plain ease-out");
var flat = acPopCurve(6, 0), mono = true;
for (i = 0; i < flat.length; i++) {
    if (flat[i] > 1 + 1e-12 || (i && flat[i] < flat[i - 1])) mono = false;
}
ok(mono, "bounce 0 never overshoots and never shrinks");

// The first frame must never be scale 0: that would hold every caption back a
// frame after 01_traps.md 37 made them land on the voice.
var nOk = true;
for (var n = 2; n <= 15; n++) {
    var f = acPopCurve(n, c10);
    if (f.length !== n + 1 || f[n] !== 1 || !(f[0] > 0)) nOk = false;
}
ok(nOk, "every length 2..15 frames: n+1 keys, ends on exactly 1, first frame visible");
// Known-bad: sampling from u = 0 (the obvious way to write it) IS scale 0.
ok(1 + (c10 + 1) * -1 + c10 * 1 === 0, "calibration: a curve sampled from u=0 starts at scale 0");

/* ---- acSame --------------------------------------------------------------- */

ok(acSame(54.9300003, 54.93) && acSame([0.5, 0.8], [0.5, 0.8000004]),
   "acSame accepts a float32 round-trip");
ok(!acSame(50, 55) && !acSame([0.5, 0.8], [0.5, 0.9]) && !acSame(5, [5, 5]),
   "acSame rejects a real difference");

/* ---- a mock ComponentParam ------------------------------------------------ */

var touched = 0;                     // reads or writes of Source Text: must stay 0

function Param(name, value) {
    this.displayName = name; this.v = value; this.varying = false; this.k = [];
}
Param.prototype.find = function (t) {
    for (var i = 0; i < this.k.length; i++) if (Math.abs(this.k[i].t - t) < 1e-7) return i;
    return -1;
};
Param.prototype.sorted = function () {
    this.k.sort(function (a, b) { return a.t - b.t; });
    return this.k;
};
Param.prototype.isTimeVarying = function () { return this.varying; };
/* Switching the stopwatch on drops a key at the playhead, as Premiere's UI
   does; acKeyParam must clear it. */
Param.prototype.setTimeVarying = function (b) {
    this.varying = b;
    if (!b) this.k = [];
    else if (this.cti !== undefined && this.find(this.cti) < 0) this.k.push({ t: this.cti, v: this.v });
};
Param.prototype.getKeys = function () {
    if (this.brokenKeys) throw new Error("getKeys");
    var ks = this.sorted(), out = [];
    for (var i = 0; i < ks.length; i++) out.push({ seconds: ks[i].t });
    return out;
};
Param.prototype.valueAt = function (t) {
    var ks = this.sorted();
    if (!this.varying || !ks.length) return this.v;
    var v = ks[0].v;
    for (var i = 0; i < ks.length; i++) if (ks[i].t <= t + 1e-9) v = ks[i].v;
    return v;
};
Param.prototype.addKey = function (t) {
    if (this.refuse) throw new Error("addKey refused");
    if (!this.drop && this.find(t) < 0) this.k.push({ t: t, v: this.valueAt(t) });
    return 0;
};
Param.prototype.setValueAtKey = function (t, v) { var i = this.find(t); if (i >= 0) this.k[i].v = v; };
Param.prototype.removeKey = function (t) { var i = this.find(t); if (i >= 0) this.k.splice(i, 1); };
Param.prototype.getValue = function () {
    if (this.displayName === "Source Text") touched++;
    return this.v;
};
Param.prototype.setValue = function (v) {
    if (this.displayName === "Source Text") touched++;
    if (!this.varying) this.v = v;
};
Param.prototype.getValueAtKey = function (t) { var i = this.find(t); return i >= 0 ? this.k[i].v : undefined; };
Param.prototype.getValueAtTime = function (t) { return this.valueAt(t); };

var TPS = 254016000000, TPF = 8475667200;            // 29.97
var FRAME = TPF / TPS, IN = 3600, WIN = 0.6;          // synthetic media starts at one hour

function keyTimes(n) {
    var out = [];
    for (var k = 0; k <= n; k++) out.push((IN * TPS + k * TPF) / TPS);
    return out;
}
function scaled(n, rest) {
    var f = acPopCurve(n, c10), out = [];
    for (var k = 0; k < f.length; k++) out.push(rest * f[k]);
    return out;
}

/* ---- which keys are ours -------------------------------------------------- */

var p = new Param("Scale", 100);
ok(acKeyState(p, IN, FRAME, WIN) === "none", "a static param is 'none'");
p = new Param("Scale", 100); p.varying = true; p.k.push({ t: IN + 0.1, v: 1 });
ok(acKeyState(p, IN, FRAME, WIN) === "ours", "a key inside the pop window is 'ours'");
p = new Param("Scale", 100); p.varying = true; p.k.push({ t: IN + 2, v: 1 });
ok(acKeyState(p, IN, FRAME, WIN) === "foreign", "a key 2 s in is 'foreign' -- someone's own animation");
p = new Param("Scale", 100); p.varying = true; p.k.push({ t: IN - 1, v: 1 });
ok(acKeyState(p, IN, FRAME, WIN) === "foreign", "a key before the in-point is 'foreign'");
p = new Param("Scale", 100); p.varying = true; p.brokenKeys = true;
ok(acKeyState(p, IN, FRAME, WIN) === "foreign", "keys that cannot be read are 'foreign', never rewritten");
p = new Param("Scale", 100); p.varying = true; p.k.push({ t: 3599.9964, v: 1 });
ok(acKeyState(p, IN, FRAME, WIN) === "ours",
   "a key at 3599.9964 s (Adobe's forum case, a hair before the in-point) is 'ours'");

/* ---- the key writer ------------------------------------------------------- */

p = new Param("Scale", 100); p.cti = IN + 5;
acKeyParam(p, keyTimes(6), scaled(6, 100), FRAME);
var ks = p.getKeys(), exact = ks.length === 7;
for (i = 0; exact && i < 7; i++) exact = Math.abs(ks[i].seconds - keyTimes(6)[i]) < 1e-7;
ok(exact, "a fresh param gets exactly its 7 keys -- the stopwatch's key at the playhead is gone");
ok(p.getValueAtTime(IN + 3) === 100, "after the pop the param holds its resting value");

p = new Param("Scale", 100);
acKeyParam(p, keyTimes(12), scaled(12, 100), FRAME);
acKeyParam(p, keyTimes(4), scaled(4, 100), FRAME);
ok(p.getKeys().length === 5 && p.getValueAtTime(IN + 1) === 100,
   "re-popping 12 frames as 4 leaves exactly 5 keys and the same resting value");

// Known-bad: an API that accepts addKey and stores nothing must be CAUGHT.
p = new Param("Scale", 100); p.drop = true;
var threw = "";
try { acKeyParam(p, keyTimes(6), scaled(6, 100), FRAME); } catch (e) { threw = e.message; }
ok(/Premiere reports 0/.test(threw), "calibration: keys that silently fail to store throw (" + threw + ")");

/* ---- one clip: the caption's centre stays put ----------------------------- */

var t = { scale: new Param("Scale", 100), pos: new Param("Position", [0.5, 0.5]), width: null,
          inT: IN * TPS, restSec: IN + 3 };
ok(acPopClip(t, 6, c10, 0.34, TPF) === 14, "a clip gets 14 keys: 7 Scale + 7 Position");
var sk = t.scale.getKeys(), still = true, drift = 0;
for (i = 0; i < sk.length; i++) {
    var f_ = t.scale.getValueAtKey(sk[i].seconds) / 100;
    var y = t.pos.getValueAtKey(sk[i].seconds)[1];
    if (Math.abs(y + f_ * 0.34 - 0.84) > 1e-12) still = false;
    drift = Math.max(drift, Math.abs(0.5 + f_ * 0.34 - 0.84));   // Scale alone
}
ok(still, "with Position keyed, the caption's centre is at 84% on every frame of the pop");
ok(drift * 1920 > 100, "calibration: Scale alone would move it " + Math.round(drift * 1920) + " px at 1920");

t = { scale: new Param("Scale", 100), pos: new Param("Position", [0.5, 0.5]),
      width: new Param("Scale Width", 80), inT: IN * TPS, restSec: IN + 3 };
ok(acPopClip(t, 6, c10, 0.3, TPF) === 21 && t.width.getValueAtTime(IN + 3) === 80,
   "uniform scale OFF: Scale Width is popped too, back to its own 80");

/* ---- end to end: scan, apply, remove on a mock sequence ------------------- */

function coll(a) { var o = { numItems: a.length }; for (var i = 0; i < a.length; i++) o[i] = a[i]; return o; }
function T(sec) { return { seconds: sec, ticks: String(Math.round(sec * TPS)) }; }
function clip(startSec, frames, opt) {
    opt = opt || {};
    var inT = IN * TPS, outT = inT + frames * TPF;
    var props = [new Param("Position", [0.5, opt.y || 0.5]), new Param("Scale", opt.scale || 100),
                 new Param("Scale Width", 100), new Param("Uniform Scale", true),
                 new Param("Rotation", 0), new Param("Anchor Point", [0.5, 0.5])];
    if (opt.refuse) props[1].refuse = true;
    if (opt.ownKey) { props[1].varying = true; props[1].k.push({ t: IN, v: 100 }); props[1].k.push({ t: IN + 1.5, v: 120 }); }
    return {
        start: T(startSec), end: T(startSec + frames * FRAME),
        inPoint: { seconds: IN, ticks: String(inT) }, outPoint: { seconds: outT / TPS, ticks: String(outT) },
        isMGT: function () { return opt.mgt !== false; },
        components: coll([
            { matchName: "AE.ADBE Opacity", properties: coll([new Param("Opacity", 100)]) },
            { matchName: "AE.ADBE Motion", properties: coll(props) },
            { matchName: "AE.ADBE Text", properties: coll([new Param("Source Text", "x")]) }])
    };
}
function motionOf(c) { return c.components[1].properties; }
function sequence(clips) {
    var tracks = { numTracks: 8 };
    for (var i = 0; i < 7; i++) tracks[i] = { clips: coll([]) };
    tracks[7] = { clips: coll(clips) };
    return { timebase: String(TPF), videoTracks: tracks };
}

var v8 = [clip(0, 60), clip(3, 60, { ownKey: true }), clip(6, 4), clip(9, 60, { y: 0.55 }),
          clip(12, 60, { mgt: false }), clip(15, 60, { scale: 90 }), clip(18, 2)];
var app = { project: { activeSequence: sequence(v8) } };

var scan = parse(acPopScan(7, WIN));
var states = [];
for (i = 0; i < scan.clips.length; i++) states.push(scan.clips[i].state);
ok(scan.ok && states.join(",") === "none,foreign,none,none,skip,none,none",
   "scan reads each clip's state: " + states.join(","));
ok(scan.clips[3].y === 0.55 && scan.clips[5].scale === 90 && scan.clips[0].inPoint === IN,
   "scan reports resting Motion and the in-point keys are timed from");

var items = [];
for (i = 0; i < v8.length; i++) items.push([i, i * 3]);
var spec = { frames: 6, bounce: 0.1, d: 0.3, win: WIN };
var r = parse(acPopApply(7, items, spec));
var why = [];
for (i = 0; i < r.skipped.length; i++) why.push(r.skipped[i].i + ":" + r.skipped[i].why);
ok(r.ok && r.done === 4, "apply popped 4 of 7 (" + why.join("; ") + ")");
ok(motionOf(v8[1])[1].getKeys().length === 2 && motionOf(v8[1])[1].getValueAtTime(IN + 2) === 120,
   "the caption with its own Scale animation is untouched");
ok(!motionOf(v8[4])[1].isTimeVarying(), "a non-graphic clip on the track is untouched");
ok(motionOf(v8[2])[1].getKeys().length === 4, "a 4-frame caption gets a compressed 4-key pop");
ok(!motionOf(v8[6])[1].isTimeVarying(), "a 2-frame caption is too short and is left alone");
// Source time, not sequence time: synthetic media starts at one hour, so a
// zero-based key lands an hour off the clip -- stored, read back, invisible.
var k0 = motionOf(v8[0])[1].getKeys();
ok(k0.length && Math.abs(k0[0].seconds - IN) < 1e-7 &&
   Math.abs(k0[k0.length - 1].seconds - (IN + 6 * FRAME)) < 1e-7,
   "keys run from the clip's in-point (" + IN + " s source time) to 6 frames after it");
var k3 = motionOf(v8[3])[0].getKeys()[0].seconds;
var y3 = motionOf(v8[3])[0].getValueAtKey(k3)[1], f3 = motionOf(v8[3])[1].getValueAtKey(k3) / 100;
ok(Math.abs(y3 + f3 * 0.3 - 0.85) < 1e-12, "a caption moved lower keeps its own pivot (85%, not 80%)");
ok(motionOf(v8[5])[1].getValueAtTime(IN + 1) === 90, "a caption scaled to 90% pops back to 90%, not 100%");
ok(touched === 0, "Source Text was never read or written");

var moved = parse(acPopApply(7, [[0, 1.5]], spec));
ok(moved.ok && moved.done === 0 && /moved/.test(moved.skipped[0].why),
   "a clip whose start changed since the scan is reported, not popped");

var rm = parse(acPopRemove(7, items, WIN));
ok(rm.ok && rm.done === 4, "remove took the pop off the 4 popped captions");
var back = !motionOf(v8[0])[1].isTimeVarying() && motionOf(v8[0])[1].getValue() === 100 &&
           acSame(motionOf(v8[3])[0].getValue(), [0.5, 0.55]) && motionOf(v8[5])[1].getValue() === 90;
ok(back, "every popped caption is back to exactly its resting Scale and Position");
ok(motionOf(v8[1])[1].getKeys().length === 2, "remove leaves hand-made animation alone");

/* ---- resize ---------------------------------------------------------------- */

// Where the caption's middle is on screen at one key (or the static value):
// Motion draws the layer point that sits `off` below the anchor at scale 100
// at position + (scale/100) * off. Here off = 0.3, so at rest it is 0.8.
function centreAt(m, t) {
    var pos = m[0], sc = m[1];
    var p = pos.isTimeVarying() ? pos.valueAt(t) : pos.getValue();
    var s = sc.isTimeVarying() ? sc.valueAt(t) : sc.getValue();
    return p[1] + (s / 100) * 0.3;
}
function everyKeyCentre(m) {
    var ts = m[1].isTimeVarying() ? m[1].getKeys() : [{ seconds: IN + 1 }], out = [];
    for (var i = 0; i < ts.length; i++) out.push(Math.round(centreAt(m, ts[i].seconds) * 1e9) / 1e9);
    return out;
}

var rz = [clip(0, 60), clip(3, 60, { ownKey: true }), clip(6, 60, { y: 0.55 }),
          clip(9, 60, { mgt: false }), clip(12, 60)];
app = { project: { activeSequence: sequence(rz) } };
var rItems = [];
for (i = 0; i < rz.length; i++) rItems.push([i, i * 3]);
ok(parse(acPopApply(7, [[4, 12]], spec)).done === 1, "setup: one caption popped before resizing");
var popBefore = everyKeyCentre(motionOf(rz[4]));

var rs = parse(acResizeApply(7, rItems, { g: 0.8, dy: 0.3 }));
ok(rs.ok && rs.done === 4 && rs.skipped.length === 1 && /not a graphic/.test(rs.skipped[0].why),
   "resize to 80%: 4 captions resized, the non-graphic clip left alone");
ok(acSame(motionOf(rz[0])[1].getValue(), 80) && acSame(motionOf(rz[0])[0].getValue(), [0.5, 0.56]),
   "a plain caption: Scale 100 -> 80, Position 50% -> 56%");
ok(Math.abs(centreAt(motionOf(rz[0]), IN + 1) - 0.8) < 1e-9,
   "...so its middle is still at 80% of the frame");
ok(Math.abs(motionOf(rz[2])[0].getValue()[1] + 0.8 * 0.3 - 0.85) < 1e-9,
   "a caption moved lower shrinks toward its OWN middle (85%), not the track's");
var own = motionOf(rz[1])[1].getKeys();
ok(own.length === 2 && acSame(motionOf(rz[1])[1].getValueAtKey(own[0].seconds), 80) &&
   acSame(motionOf(rz[1])[1].getValueAtKey(own[1].seconds), 96),
   "a caption with its own Scale animation is resized with it: 100->120 becomes 80->96");
var popAfter = everyKeyCentre(motionOf(rz[4]));
var still = popBefore.length === 7 && popAfter.length === 7;
for (i = 0; still && i < 7; i++) still = popBefore[i] === 0.8 && popAfter[i] === 0.8;
ok(still, "a popped caption keeps its middle at 80% on all 7 pop frames after resizing");
ok(acSame(motionOf(rz[4])[1].valueAt(IN + 1), 80) &&
   acSame(motionOf(rz[4])[1].getValueAtKey(motionOf(rz[4])[1].getKeys()[3].seconds), 88),
   "...and its pop now settles at 80% and overshoots to 88%");
ok(touched === 0, "Source Text was never read or written by the resize");

// Removing the pop AFTER a resize must land on the resized size, not 100.
ok(parse(acPopRemove(7, [[4, 12]], WIN)).done === 1 &&
   acSame(motionOf(rz[4])[1].getValue(), 80) && acSame(motionOf(rz[4])[0].getValue(), [0.5, 0.56]),
   "removing the pop after a resize leaves the caption at its resized 80% / 56%");
// ...and popping AFTER a resize must pop out of the same middle. The panel
// sends d = centre - typical resting height = 0.80 - 0.56.
parse(acPopApply(7, [[4, 12]], { frames: 6, bounce: 0.1, d: 0.24, win: WIN }));
var popLater = everyKeyCentre(motionOf(rz[4])), same = popLater.length === 7;
for (i = 0; same && i < 7; i++) same = popLater[i] === 0.8;
ok(same, "a pop applied after a resize grows out of the same 80% middle");

// 80% then 125% is the identity: every caption back exactly where it was.
parse(acResizeApply(7, rItems, { g: 1.25, dy: 0.24 }));
ok(acSame(motionOf(rz[0])[1].getValue(), 100) && acSame(motionOf(rz[0])[0].getValue(), [0.5, 0.5]) &&
   acSame(motionOf(rz[2])[0].getValue(), [0.5, 0.55]) &&
   acSame(motionOf(rz[1])[1].getValueAtKey(own[1].seconds), 120),
   "resizing back to 100% restores every caption, including the hand-animated one");

// Known-bad: WITHOUT the Position half, the same resize moves the caption.
ok(Math.abs((0.5 + 0.8 * 0.3) - 0.8) > 0.05,
   "calibration: scaling alone would move the caption's middle to 74%");

// A clip that cannot be fully READ is not written at all -- no half resize.
var bad = clip(0, 60);
motionOf(bad)[0].varying = true; motionOf(bad)[0].brokenKeys = true;
app = { project: { activeSequence: sequence([bad]) } };
var br = parse(acResizeApply(7, [[0, 0]], { g: 0.8, dy: 0.3 }));
ok(br.ok === false && /could not be read/.test(br.error) && motionOf(bad)[1].getValue() === 100,
   "a caption whose Position keys cannot be read is refused and its Scale is untouched (" +
   br.error + ")");

// Known-bad: an API that refuses every write must STOP the run, not report
// "0 popped" over two hundred captions.
app = { project: { activeSequence: sequence([clip(0, 60, { refuse: true }), clip(3, 60, { refuse: true })]) } };
var refused = parse(acPopApply(7, [[0, 0], [1, 3]], spec));
ok(refused.ok === false && /addKey refused/.test(refused.error),
   "calibration: a build that refuses addKey fails the call (" + refused.error + ")");

app = { project: { activeSequence: sequence([]) } };
ok(parse(acPopScan(NaN, WIN)).ok === false, "a NaN track index is refused, not indexed");

WScript.Echo("");
WScript.Echo(passed + " passed, " + failed + " failed");
WScript.Quit(failed ? 1 : 0);
