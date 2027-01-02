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

DEFAULTS = {"title": "deckrail", "theme": "default", "permissions": "default", "width": 30,
            "hints": True, "branch": False, "notifications": False,
            "sections": [], "collapsed": [], "themes": {}, "symbols": "unicode"}


def default_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "deckrail", "config.json")


def stamp(path):
    """What changes when the file does, or None when there isn't one to look at."""
    try:
        s = os.stat(path)
    except OSError:
        return None
    return s.st_mtime_ns, s.st_size, s.st_ino  # the last one catches a file replaced by another


def valid(key, value):
    if type(value) is not type(DEFAULTS[key]):
        return False
    if key == "permissions":
        return value in PERMISSIONS
    if key == "symbols":
        return value in ("unicode", "plain")
    if key == "width":
        return 20 <= value <= 80
    if key in ("sections", "collapsed"):
        return all(isinstance(x, str) for x in value)
    return True


class Settings:
    def __init__(self, path=None, rename=True):
        self.path = path or default_path()
        self.values = {}
        self.warning = ""   # values that are ignored
        self.error = ""     # why the file can't be read; it isn't written while this is set
        self.seen = None    # stamp() of the file as last read or written
        self.load()
        if self.error:
            self.warning = "Can't read config.json"
            if rename:  # only right at startup: later on, someone may be typing in it
                try:  # keep it, so saving doesn't destroy what the user wrote
                    os.replace(self.path, self.path + ".broken")
                    self.error = ""
                except OSError:
                    pass

    def load(self):
        """Read the file. One that is missing or has a mistake leaves the values as they were."""
        seen = stamp(self.path)
        try:
            with open(self.path, encoding="utf-8-sig") as f:  # some editors add a BOM
                values = json.load(f)
            if not isinstance(values, dict):
                raise ValueError("not an object")
        except FileNotFoundError:
            self.warning = self.error = ""
        except (OSError, ValueError) as e:
            self.error = ("config.json: error, line %d" % e.lineno if isinstance(e, json.JSONDecodeError)
                          else "Can't read config.json")
            if isinstance(e, OSError):
                seen = False  # it may only be locked for a moment, so try again
        else:
            self.values, self.error = values, ""
            ignored = [key for key in DEFAULTS if key in values and not valid(key, values[key])]
            self.warning = ", ".join(ignored) + " ignored" if ignored else ""
        self.seen = seen

    def changed(self):
        """Whether the file differs from what was last read or written here."""
        return stamp(self.path) != self.seen

    def __getitem__(self, key):
        value = self.values.get(key)
        return value if valid(key, value) else DEFAULTS[key]

    def __setitem__(self, key, value):
        """Save one key on top of what the file says now. A file with a mistake is left alone."""
        self.load()
        self.values[key] = value
        if self.error:
            return
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temp = self.path + ".tmp"
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(self.values, f, indent=2, ensure_ascii=False)
        self.seen = stamp(temp)  # the rename keeps it, so our own write doesn't count as a change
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

    def theme(self):
        return self.themes().get(self["theme"], THEMES["default"])

    def claude_args(self, model="default", permissions=None):
        """Options for one session. Without permissions, the saved ones are used."""
        mode = PERMISSIONS[permissions or self["permissions"]][0]
        return (["--model", model] if model != "default" else []) + (["--permission-mode", mode] if mode else [])
