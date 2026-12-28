"""Download the speech models into this project, not %LOCALAPPDATA%.

Everything lands in the project's own models/ directory so the project is
self-contained and the 3 GB is visible where it belongs rather than hidden in a
user-profile cache.

Usage:
    python fetch_model.py [large-v3|large-v3-turbo|tiny]
    python fetch_model.py extras

`extras` are the two smaller models the careful listening of English needs: one
that times and checks every word by its letters, and a second speech recognizer.
"""

import os
import sys

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(PROJECT, "models")

# Keep every HF side-effect inside the project too (lock files, xet cache, etc).
os.environ.setdefault("HF_HOME", MODELS)
os.environ.setdefault("HF_HUB_CACHE", os.path.join(MODELS, "hub"))

REPOS = {
    "large-v3": "Systran/faster-whisper-large-v3",
    "large-v3-turbo": "deepdml/faster-whisper-large-v3-turbo-ct2",
    "tiny": "Systran/faster-whisper-tiny",
}

EXTRAS = {
    "letters": ("Xenova/wav2vec2-base-960h", "a19f851b3d42865797e410752b4c570c871e4825", ["onnx/model.onnx"]),
    "second-ear": ("istupakov/parakeet-tdt-0.6b-v2-onnx", "5ac8d5d6b28c87dea37b33896e08e89bf2d352cb",
                   ["encoder-model.int8.onnx", "decoder_joint-model.int8.onnx", "vocab.txt"]),
}


def fetch_extras():
    from huggingface_hub import hf_hub_download

    for folder, (repo, revision, names) in EXTRAS.items():
        for name in names:
            target = os.path.join(MODELS, folder, os.path.basename(name))
            if os.path.isfile(target):
                print("kept   : %s" % target)
                continue
            print("repo   : %s\ntarget : %s" % (repo, target))
            sys.stdout.flush()
            arrived = hf_hub_download(repo_id=repo, filename=name, revision=revision,
                                      local_dir=os.path.join(MODELS, "arriving", folder))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            os.replace(arrived, target)
    print("\nDONE extras")
    return 0


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "large-v3"
    if name == "extras":
        return fetch_extras()
    if name not in REPOS:
        print("unknown model %r; pick one of %s" % (name, ", ".join(sorted(REPOS) + ["extras"])))
        return 2

    from huggingface_hub import snapshot_download

    target = os.path.join(MODELS, name)
    print("repo   : %s" % REPOS[name])
    print("target : %s" % target)
    sys.stdout.flush()

    path = snapshot_download(
        repo_id=REPOS[name],
        local_dir=target,
        # model.bin is the only large file; the rest are configs and the tokenizer.
        allow_patterns=["*.bin", "*.json", "*.txt", "*.md"],
    )

    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            total += os.path.getsize(os.path.join(root, f))
    print("\nDONE %s -> %s (%.2f GB)" % (name, path, total / 1024.0 ** 3))
    return 0


if __name__ == "__main__":
    sys.exit(main())
