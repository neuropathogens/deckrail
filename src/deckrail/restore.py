"""Keep a private snapshot of interactive sessions owned by deckrail."""
import json
import os
import re
import tempfile
import unicodedata

from deckrail import claude, settings, tmux


def path():
    return os.path.join(os.path.dirname(settings.default_path()), "sessions.json")


def load():
    try:
        with open(path(), encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {key: item for key, item in saved.items()
            if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", key)
            and isinstance(item, dict) and isinstance(item.get("name"), str)
            and isinstance(item.get("cwd"), str) and "\0" not in item["cwd"]
            and os.path.isabs(item["cwd"])}


def usable(value):
    """Whether a saved value can be set on a window. The file can be edited by anyone."""
    # A line break or the separator would break the window list; surrogates can't be passed to tmux.
    return (isinstance(value, str) and bool(value.strip()) and claude.SEP not in value
            and not any(unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") for c in value))


def save(snapshot):
    folder = os.path.dirname(path())
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        f = tempfile.NamedTemporaryFile(dir=folder, mode="w", delete=False)
        try:
            with f:
                json.dump(snapshot, f)
            os.replace(f.name, path())
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
        return True
    except OSError:
        return False


def offer():
    if not tmux.sessions("has-session", "-t", "main").returncode:
        return
    first = True
    saved = load()
    if not saved:
        return
    live = {s.get("sessionId") for s in claude.live_sessions(claude.Processes()).values()}
    remaining = False
    for key, item in saved.items():
        cwd = item["cwd"]
        if key in live or not os.path.isdir(cwd):
            continue
        if not remaining:
            try:
                answer = input("Resume %r (%s) in %r? [y/N/a for all] " % (item["name"], key[:8], cwd))
            except (EOFError, KeyboardInterrupt):
                break
            remaining = answer.strip().lower() == "a"
            if not remaining and answer.strip().lower() not in ("y", "yes"):
                continue
        args = ("new-session", "-d", "-s", "main") if first else ("new-window", "-t", "main:")
        result = tmux.sessions(*args, "-c", cwd, *claude.command(settings.Settings(), "--resume", key))
        if result.returncode:
            print("Could not resume " + key[:8] + ": " + result.stderr.strip())
            continue
        if first:
            tmux.load_common("s")
            tmux.sessions("set", "-s", "copy-command", tmux.copy_command())
            first = False
        for option in ("section", "mark", "label"):
            if usable(item.get(option)):
                tmux.sessions("set", tmux.SCOPE, "-t", "main:", "@" + option, item[option])
        if item.get("star") is True:
            tmux.sessions("set", tmux.SCOPE, "-t", "main:", "@star", "1")
        note = item.get("note")
        if isinstance(note, str) and note:
            tmux.sessions("set", tmux.SCOPE, "-t", "main:", "@note", note.encode("utf-8", "replace").hex())
