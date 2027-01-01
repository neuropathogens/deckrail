"""Stands in for Claude Code on Windows, like fake-claude does elsewhere."""
import json
import os
import sys
import time

folder = os.path.join(os.path.expanduser("~"), ".claude", "sessions")
os.makedirs(folder, exist_ok=True)
path = os.path.join(folder, "%d.json" % os.getpid())
started = int(time.time() * 1000)


def write(status):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"pid": os.getpid(), "sessionId": "fake-%d" % os.getpid(), "startedAt": started, "cwd": os.getcwd(),
                   "kind": "interactive", "entrypoint": "cli", "name": os.path.basename(os.getcwd()),
                   "nameSource": "user", "status": status}, f)
    os.replace(path + ".tmp", path)


write("idle")
print("args=[%s]" % " ".join(sys.argv[1:]))
print("token=[%s]" % os.environ.get("CLAUDE_CODE_MESSAGING_TOKEN", ""), flush=True)
for line in sys.stdin:
    write(line.strip())
