import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import listen                        # noqa: E402

TOOLS = os.path.dirname(os.path.abspath(__file__))

SCRIPT = """So here is what happened. Zoltan went to the market, because the old kitchen was out of bread.
Why would anyone do that on a Monday? I told him to wait until the weekend, but he never listens to me.
When he came back, the whole street was dark, and nobody could find the keys. We looked under the table,
behind the door, and even inside the fridge. Then my neighbour laughed and pointed at the roof.
The keys were hanging from the chimney. Honestly, I still have no idea how they got there."""
NAMES = "Zoltan"

SPEAK = """
param([string]$text, [string]$wav, [string]$times)
Add-Type -AssemblyName System.Speech
$voice = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voice.SetOutputToWaveFile($wav, (New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, "Sixteen", "Mono")))
$said = New-Object System.Collections.ArrayList
$voice.add_SpeakProgress({ param($from, $now) [void]$said.Add(@{ word = $now.Text; at = $now.AudioPosition.TotalSeconds }) })
$voice.Speak((Get-Content -Raw -Encoding UTF8 $text))
$voice.Dispose()
[IO.File]::WriteAllText($times, (ConvertTo-Json -Compress $said))
"""

MOST_WRONG, HALF_WITHIN, MOST_WITHIN = 0.05, 0.06, 0.15


def speak(folder):
    script, text, wav, times = (os.path.join(folder, n) for n in ("say.ps1", "say.txt", "say.wav", "say.json"))
    with open(script, "w", encoding="utf-8") as f:
        f.write(SPEAK)
    with open(text, "w", encoding="utf-8") as f:
        f.write(" ".join(SCRIPT.split()))
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, text, wav, times],
                   capture_output=True, timeout=120)
    if not os.path.isfile(times):
        return None, []
    with open(times, encoding="utf-8") as f:
        return wav, [(plain(w["word"]), w["at"]) for w in json.load(f)]


def plain(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def captions_of(wav, folder):
    done = subprocess.run([sys.executable, os.path.join(TOOLS, "run_job.py"), "--media", wav, "--workdir", folder, "--srt",
                           os.path.join(folder, "out.srt"), "--mode", "long", "--case", "sentence", "--names", NAMES,
                           "--target", "textplus", "--font", "Arial", "--size-pct", "6", "--width", "1920", "--height", "1080"],
                          capture_output=True, text=True, encoding="utf-8")
    last = json.loads(done.stdout.strip().splitlines()[-1])
    if last["stage"] != "done":
        raise SystemExit("the run failed: %s" % last.get("msg"))
    with open(last["manifest"], encoding="utf-8") as f:
        return json.load(f)["items"]


def judge(truth, heard):
    same = SequenceMatcher(None, [w for w, _ in truth], [w for w, _ in heard], autojunk=False).get_matching_blocks()
    pairs = [(truth[b.a + k], heard[b.b + k]) for b in same for k in range(b.size)]
    off = sorted(abs(h[1] - t[1]) for t, h in pairs)
    wrong = max(len(truth), len(heard)) - len(pairs)
    return wrong / float(len(truth)), off[len(off) // 2], off[int(0.9 * len(off))]


def passes(verdict):
    wrong, half, most = verdict
    return wrong <= MOST_WRONG and half <= HALF_WITHIN and most <= MOST_WITHIN


def main():
    lacking = listen.missing("en")
    if lacking:
        print("SKIP  " + lacking)
        return 0
    folder = tempfile.mkdtemp(prefix="autocaption_listening_")
    try:
        wav, truth = speak(folder)
        if not truth:
            print("SKIP  Windows has no speech voice to make a test recording with")
            return 0
        items = captions_of(wav, folder)
    finally:
        shutil.rmtree(folder, ignore_errors=True)

    heard = [(plain(w), at) for i in items for w, at in zip(i["text"].split(), i["words"])]
    verdict = judge(truth, heard)
    checks = [
        ("%d words spoken, %.1f%% heard wrong; starts off by %.3f s for half of them, %.3f s for nine in ten"
         % ((len(truth), 100 * verdict[0]) + verdict[1:]), passes(verdict)),
        ("calibration: the same words 0.2 s late do not pass",
         not passes(judge(truth, [(w, at + 0.2) for w, at in heard]))),
        ("calibration: one word in ten swapped does not pass",
         not passes(judge(truth, [("x" if k % 10 == 5 else w, at) for k, (w, at) in enumerate(heard)]))),
        ("the name is spelled as asked: %s" % NAMES, any(NAMES in i["text"] for i in items)),
        ("captions come in order and never overlap", all(a["t1"] <= b["t0"] + 1e-6 for a, b in zip(items, items[1:]))),
    ]
    for what, good in checks:
        print("%-5s %s" % ("ok" if good else "FAIL", what))
    print("\n" + " / ".join(i["text"] for i in items))
    return 0 if all(good for _, good in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
