"""Keep a private list of folders recently used with deckrail."""
import json
import os
import tempfile

from deckrail import settings

LIMIT = 15


def path(settings_path=None):
    return os.path.join(os.path.dirname(settings_path or settings.default_path()), "folders.json")


def _clean(items):
    found = []
    seen = set()
    for item in items:
        if not isinstance(item, str) or "\0" in item or not os.path.isabs(item):
            continue
        folder = os.path.normpath(item)
        key = os.path.normcase(folder)
        if key in seen or not os.path.isdir(folder):
            continue
        seen.add(key)
        found.append(folder)
        if len(found) >= LIMIT:
            break
    return found


def load(settings_path=None):
    try:
        with open(path(settings_path), encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(saved, list):
        return []
    return _clean(saved)


def save(folders, settings_path=None):
    target = path(settings_path)
    folder = os.path.dirname(target)
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        f = tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="utf-8", delete=False)
        try:
            with f:
                json.dump(folders, f)
            os.replace(f.name, target)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)
        return True
    except OSError:
        return False


def record(folder, settings_path=None):
    if not isinstance(folder, str) or "\0" in folder:
        return load(settings_path)
    expanded = os.path.normpath(os.path.abspath(os.path.expanduser(folder)))
    if not os.path.isdir(expanded):
        return load(settings_path)
    key = os.path.normcase(expanded)
    updated = [expanded] + [item for item in load(settings_path) if os.path.normcase(item) != key]
    updated = updated[:LIMIT]
    save(updated, settings_path)
    return updated
