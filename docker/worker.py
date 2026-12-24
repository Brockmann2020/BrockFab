import json
import shutil
import signal
import sys
from pathlib import Path

sys.path.insert(0, "/opt")
from fake import perform


def timeout(*_):
    sys.exit(124)


def main(source, job, seconds):
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(seconds)
    ticket = json.loads((source / "input.json").read_text())
    tree = job / "tree"
    shutil.copytree(source / "tree", tree)
    print("fixture started", flush=True)
    result = perform(tree, ticket)
    (job / "result.json").write_text(json.dumps(result))
    print("fixture finished", flush=True)


if __name__ == "__main__":
    try:
        main(Path("/input"), Path("/job"), int(sys.argv[1]))
    except Exception:
        print("fixture failed", flush=True)
        sys.exit(1)
