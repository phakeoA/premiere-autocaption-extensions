"""Download a faster-whisper model into this project, not %LOCALAPPDATA%.

Everything lands in the project's own models/ directory so the project is
self-contained and the 3 GB is visible where it belongs rather than hidden in a
user-profile cache.

Usage:
    python fetch_model.py [large-v3|large-v3-turbo|tiny]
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


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "large-v3"
    if name not in REPOS:
        print("unknown model %r; pick one of %s" % (name, ", ".join(sorted(REPOS))))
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
