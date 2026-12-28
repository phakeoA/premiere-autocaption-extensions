import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
BROWSERS = [os.path.join(os.environ.get(root, ""), "Microsoft", "Edge", "Application", "msedge.exe")
            for root in ("ProgramFiles(x86)", "ProgramFiles")]

results = []


def ok(good, what, detail=""):
    results.append(bool(good))
    print("%-5s %s%s" % ("ok" if good else "FAIL", what, "" if good else ": %s" % (detail,)))


def address(path):
    return "file:///" + os.path.abspath(path).replace("\\", "/").replace(" ", "%20")


def write_page(folder, steps=True):
    with open(os.path.join(ROOT, "index.html"), encoding="utf-8") as f:
        page = f.read()
    scripts = [os.path.join(TOOLS, "panel_stub.js"), os.path.join(ROOT, "js", "main.js")]
    scripts += [os.path.join(TOOLS, "panel_steps.js")] if steps else []
    tags = "".join('<script src="%s"></script>' % address(s) for s in scripts)
    path = os.path.join(folder, "panel.html")
    with open(path, "w", encoding="utf-8") as f:
        f.write(page.replace('<script src="js/main.js"></script>', tags))
    return path


def browse(browser, folder, page, *more):
    return subprocess.run([browser, "--headless=new", "--disable-gpu", "--no-first-run", "--allow-file-access-from-files",
                           "--user-data-dir=" + os.path.join(folder, "profile"), "--virtual-time-budget=20000"]
                          + list(more) + [address(page)], capture_output=True, timeout=90)


def run_panel(browser):
    folder = tempfile.mkdtemp(prefix="autocaption_panel_")
    try:
        page = browse(browser, folder, write_page(folder), "--dump-dom").stdout.decode("utf-8", "replace")
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    found = re.search(r'<pre id="result">(.*?)</pre>', page, re.S)
    return json.loads(html.unescape(found.group(1))) if found else None


def flags(args):
    return {a: b for a, b in zip(args, args[1:]) if a.startswith("--")}


def main():
    browser = next((b for b in BROWSERS if os.path.isfile(b)), None)
    if not browser:
        print("SKIP  Microsoft Edge is not installed, and the panel is tested in it")
        return 0
    got = run_panel(browser)
    if not got:
        print("FAIL  the panel did not get through the test steps")
        return 1
    seen = got["seen"]
    ok(not got.get("error") and not seen.get("error"), "no script error", got.get("error") or seen.get("error"))
    ok(got["sources"] == ["sequence", "selection", "voices"], "in Resolve the source can be the voice tracks", got["sources"])
    ok(got["opened"]["track"] and not got["opened"]["voices"], "at first the track list shows and the voices do not")
    ok(got["chosen"] == "-1", "the track the host proposes is chosen, not the finished captions on top", got["chosen"])
    ok(got["voices"]["voices"] and not got["voices"]["track"] and got["voices"]["rows"] == 3,
       "voice tracks: one row for each audio track instead of the track list", got["voices"])
    ok(got["early"] == 0 and all("colour" in said for said in got["nobody"]),
       "without a colour neither a run nor a preview starts, and the panel says why", got["nobody"])

    ok("replaces the 7 captions on V3." in got["warned"], "the panel says which captions a run by voice replaces", got["warned"])

    job, preview = flags(seen["jobs"][0]), flags(seen["previews"][0])
    ok(job.get("--voices", "").endswith("/voices.json") and "--media" not in job, "a run by voice sends the voices", job)
    voices = seen["files"][0]
    ok([v.get("name") for v in voices] == ["Ann", "Ben with a very long track name"] and voices[1].get("fill") == [1, 0.41, 0.71]
       and [v.get("media", "").split("/")[-1] for v in voices] == ["voice_1.wav", "voice_2.wav"],
       "each voice has its name, colour and own sound", voices)
    ok((job.get("--names"), job.get("--stars"), job.get("--width")) == ("Zoltan, Mira Voss", "on", "1920"),
       "names, stars and the frame width are sent", job)
    ok(got["look"] == {"mode": "long", "words": "sentence"} and job.get("--mode") == "long" and job.get("--case") == "sentence",
       "the yellow-word look also sets whole phrases in sentence case", got["look"])
    ok(all(got["running"].values()) and not any(got["after"].values()), "the new controls are off during a run and on after it",
       (got["running"], got["after"]))
    placed = [h["args"] for h in seen["hosts"] if h["call"] == "acPlace"]
    ok(placed[0][1] == -1 and "V3 and V4" in got["done"]["status"],
       "each voice goes to a track of its own, and the result stays readable after the run", got["done"])
    ok("the mutes are odd" in got["log"], "what a render says about itself is in the log", got["log"][-300:])
    ok(preview.get("--voices", "").endswith("/voices.json"), "a preview shows the first voice's colour", preview)
    ok(got["again"] == ["white", "pink", ""] and got["kept"].get("Ann") == "white", "the colours are remembered by track name", got["again"])
    last = flags(seen["jobs"][-1])
    ok(len(seen["jobs"]) == 2 and "--media" in last and "--voices" not in last and placed[-1][1] == 1 and got["whole"]["track"],
       "back on the whole timeline: one sound, one track", last)
    ok(not any(h["call"] == "acClearTrack" for h in seen["hosts"]), "no track was cleared along the way")
    print("\n%d passed, %d failed" % (sum(results), len(results) - sum(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
