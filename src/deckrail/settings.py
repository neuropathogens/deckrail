"""User settings, kept in ~/.config/deckrail/config.json."""
import json
import os

# Claude Code's --permission-mode for new and resumed sessions. "default"
# passes nothing, so the user's own Claude Code settings decide.
PERMISSIONS = {
    "default": (None, "Claude's default", ""),
    "edits": ("acceptEdits", "Accept edits", "File edits don't ask"),
    "auto": ("auto", "Auto", "Claude checks risky steps"),
    "never-ask": ("bypassPermissions", "Never ask", "Runs anything, unchecked"),
}
# Claude Code's --model for one new session. "default" passes nothing here too.
MODELS = {"default": "Claude's default", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku", "fable": "Fable"}
WIDTHS = [24, 26, 28, 30, 32, 36, 40, 48]

# 256-color numbers; -1 keeps the terminal's own color.
THEMES = {
    "default": dict(background=-1, text=250, strong=-1, muted=243, selected_background=238,
                    selected_text=255, working=3, alert=1, done=2),
    "aubergine": dict(background=53, text=182, strong=231, muted=139, selected_background=25,
                      selected_text=231, working=221, alert=210, done=114),
    "midnight": dict(background=17, text=153, strong=231, muted=103, selected_background=61,
                     selected_text=231, working=221, alert=210, done=114),
    "forest": dict(background=22, text=151, strong=231, muted=108, selected_background=65,
                   selected_text=231, working=221, alert=216, done=156),
    "graphite": dict(background=235, text=250, strong=231, muted=244, selected_background=240,
                     selected_text=231, working=221, alert=210, done=114),
    "daylight": dict(background=255, text=239, strong=232, muted=244, selected_background=25,
                     selected_text=231, working=130, alert=160, done=28),
}

# Keys pressed with Option from anywhere. "sessions" is 1-9 as a group.
SHORTCUTS = {"new": "n", "find": "/", "focus": "s", "sessions": "on"}
# Claude Code uses these letters with Option, and terminals start control codes with Option+[ and ].
RESERVED = "bdfmoptvwy[]"

DEFAULTS = {"title": "deckrail", "theme": "default", "permissions": "default", "width": 30,
            "hints": True, "branch": False, "notifications": False,
            "sections": [], "collapsed": [], "themes": {}, "symbols": "unicode",
            "shortcuts": {}, "starting_points": [], "terminal_themes": {}}


def default_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "deckrail", "config.json")


def valid_starting_point(item):
    """Validate a saved starting point, including missing folders."""
    return (
        isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and bool(item["name"].strip())
        and isinstance(item.get("folder"), str)
        and "\x00" not in item["folder"]
        and os.path.isabs(item["folder"])
        and isinstance(item.get("model"), str)
        and item["model"] in MODELS
        and isinstance(item.get("permissions"), str)
        and item["permissions"] in PERMISSIONS
    )


def valid(key, value):
    if type(value) is not type(DEFAULTS[key]):
        return False
    if key == "terminal_themes":
        return all(k in ("light", "dark") and isinstance(v, str) and bool(v)
                   for k, v in value.items())
    if key == "starting_points":
        return all(valid_starting_point(item) for item in value)
    if key == "permissions":
        return value in PERMISSIONS
    if key == "symbols":
        return value in ("unicode", "plain")
    if key == "width":
        return 20 <= value <= 80
    if key in ("sections", "collapsed"):
        return all(isinstance(x, str) for x in value)
    return True


def shortcuts(chosen):
    """The key for each shortcut, or "off", and the names of the chosen ones that can't be used."""
    keys = dict(SHORTCUTS)
    keys.update((name, chosen[name]) for name in SHORTCUTS if name in chosen)
    if keys["sessions"] not in ("on", "off"):
        keys["sessions"] = "on"
    for name in ("new", "find", "focus"):
        key = keys[name]
        if key != "off" and not (isinstance(key, str) and len(key) == 1 and "!" <= key <= "~"
                                 and key.lower() not in RESERVED
                                 and not (key in "123456789" and keys["sessions"] == "on")):
            keys[name] = SHORTCUTS[name]
    # Going back to a default can clash with another chosen key, so repeat until nothing does.
    while True:
        used = [keys[name] for name in ("new", "find", "focus") if keys[name] != "off"]
        twice = [name for name in ("new", "find", "focus") if used.count(keys[name]) > 1]
        if not twice:
            return keys, [name for name in SHORTCUTS if name in chosen and keys[name] != chosen[name]]
        keys.update((name, SHORTCUTS[name]) for name in twice)


def ignored(values):
    """The settings that can't be used, as they are shown to the user."""
    names = [key for key in DEFAULTS if key in values and not valid(key, values[key])]
    if "shortcuts" in values and "shortcuts" not in names:
        names += ["shortcuts." + name for name in shortcuts(values["shortcuts"])[1]]
    return names


class Settings:
    def __init__(self, path=None):
        self.path = path or default_path()
        self.values = {}
        self.warning = ""
        try:
            with open(self.path, encoding="utf-8") as f:
                self.values = json.load(f)
            if not isinstance(self.values, dict):
                raise ValueError("not an object")
            names = ignored(self.values)
            if names:
                self.warning = ", ".join(names) + " ignored"
        except FileNotFoundError:
            pass
        except (OSError, ValueError):
            self.values = {}
            self.warning = "Can't read config.json"
            try:  # keep it, so saving doesn't destroy what the user wrote
                os.replace(self.path, self.path + ".broken")
            except OSError:
                pass

    def __getitem__(self, key):
        value = self.values.get(key)
        return value if valid(key, value) else DEFAULTS[key]

    def __setitem__(self, key, value):
        self.values[key] = value
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(self.values, f, indent=2, ensure_ascii=False)
        os.replace(temp, self.path)

    def themes(self):
        """Built-in themes plus the user's own. Missing or bad colors fall back to the default theme."""
        found = dict(THEMES)
        for name, colors in self["themes"].items():
            if isinstance(colors, dict):
                good = {k: v for k, v in colors.items()
                        if k in THEMES["default"] and type(v) is int and -1 <= v <= 255}
                found[name] = dict(THEMES["default"], **good)
        return found

    def theme(self, terminal_theme=""):
        themes = self.themes()
        chosen = self["terminal_themes"].get(terminal_theme, self["theme"])
        return themes.get(chosen, themes.get(self["theme"], THEMES["default"]))

    def claude_args(self, model="default", permissions=None):
        """Options for one session. Without permissions, the saved ones are used."""
        mode = PERMISSIONS[permissions or self["permissions"]][0]
        return (["--model", model] if model != "default" else []) + (["--permission-mode", mode] if mode else [])
