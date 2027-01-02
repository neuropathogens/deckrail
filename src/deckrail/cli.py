"""The `deckrail` command."""
import argparse
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import time
import traceback

from deckrail import __version__, claude, restore, settings, tmux
from deckrail.settings import Settings


def pane(name):
    main = os.path.join(tmux.HERE, "__main__.py")
    return tmux.program(sys.executable, main, name)


def shortcut_bindings(keys):
    """tmux commands that change the bindings in ui.conf to the keys from the settings."""
    def key(c):
        # tmux ends the command at a plain ; and psmux doesn't know the key with a backslash.
        return "M-" + ("\\;" if c == ";" and not tmux.WINDOWS else c)
    changed = [name for name in ("new", "find", "focus") if keys[name] != settings.SHORTCUTS[name]]
    commands = [["unbind", "-n", key(settings.SHORTCUTS[name])] for name in changed]
    if keys["sessions"] == "off":
        commands += [["unbind", "-n", key(c)] for c in "123456789"]
    # The sidebar gets the same codes whatever the key is.
    actions = {"new": ["send-keys", "-t", "deck:0.0", "Escape", "n"],
               "find": ["send-keys", "-t", "deck:0.0", "Escape", "/"],
               "focus": ["if", "-F", "#{pane_at_left}", "select-pane -R", "select-pane -L"]}
    return commands + [["bind", "-n", key(keys[name]), *actions[name]] for name in changed if keys[name] != "off"]


def start():
    if os.environ.get("TMUX"):
        inside = "/%s-" % tmux.SOCKET in os.environ["TMUX"]
        print("Already inside deckrail." if inside else "Run deckrail outside tmux: it starts its own.")
        return 1
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("deckrail needs a terminal.", file=sys.stderr)
        return 1
    if not shutil.which(claude.executable()):
        print("Claude Code not found. Install it, or set DECKRAIL_CLAUDE to its path.", file=sys.stderr)
        return 1
    if tmux.ui("list-clients").stdout.strip():
        print("deckrail is already open in another window.")
        return 1
    for name in claude.IDENTITY_VARS:
        os.environ.pop(name, None)
    cwd = os.getcwd()
    if tmux.ui("has-session", "-t", "deck").returncode:
        if not tmux.WINDOWS:
            tmux.sessions("kill-session", "-t", tmux.SPLIT_SESSION)
        restore.offer()
        size = shutil.get_terminal_size((160, 45))
        saved = Settings()
        for args in (["new-session", "-d", "-s", "deck", "-c", cwd, "-x", str(size.columns),
                      "-y", str(size.lines), *pane("_sidebar")],
                     ["set", "-t", "deck", "@cwd", cwd],
                     ["split-window", "-h", "-t", "deck:0.0", "-c", cwd, *pane("_main")],
                     ["resize-pane", "-t", "deck:0.0", "-x", str(saved["width"])],
                     *shortcut_bindings(settings.shortcuts(saved["shortcuts"])[0])):
            if tmux.WINDOWS and args[0] == "resize-pane":
                continue  # the sidebar does it, see Deck.resize()
            r = tmux.ui(*args)
            if r.returncode:
                tmux.ui("kill-server")
                print("deckrail could not start: " + r.stderr.strip(), file=sys.stderr)
                return 1
            if args[0] == "new-session":
                tmux.load_common("ui")
    else:
        tmux.ui("set", "-t", "deck", "@cwd", cwd)  # new sessions start where you ran deckrail
    return subprocess.call(tmux.command("ui") + ["attach", "-t", "deck"])


def main_pane():
    """The right-hand side: a client of the server that owns the sessions."""
    while True:
        if tmux.sessions("has-session", "-t", tmux.MAIN_SESSION).returncode:
            r = tmux.sessions("new-session", "-d", "-s", tmux.MAIN_SESSION, "-c", os.getcwd(),
                              *claude.command(Settings()))
            if r.returncode:
                print("Could not start a session: " + r.stderr.strip())
                time.sleep(3)
                continue
            tmux.load_common("s")
            tmux.sessions("set", "-s", "copy-command", tmux.copy_command())
        subprocess.call(tmux.command("s") + ["attach", "-t", tmux.MAIN_SESSION], env=tmux.clean_env())
        time.sleep(1)


def split_pane():
    """Optional second session pane attached to the grouped split session."""
    if tmux.WINDOWS or tmux.sessions("has-session", "-t", tmux.SPLIT_SESSION).returncode:
        return 0
    return subprocess.call(tmux.command("s") + ["attach", "-t", tmux.SPLIT_SESSION], env=tmux.clean_env())


def log_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "deckrail", "sidebar.log")


def check_config():
    """The check of config.json, and the values in it that can be used."""
    path = settings.default_path()
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return (False, "not a regular file: " + path), {}
        with open(path, encoding="utf-8") as f:
            values = json.load(f)
    except FileNotFoundError:
        if os.path.lexists(path):
            return (False, "cannot read " + path), {}
        return (True, "not found; defaults will be used"), {}
    except (OSError, ValueError):
        return (False, "cannot read valid JSON from " + path), {}
    if not isinstance(values, dict):
        return (False, "expected a JSON object in " + path), {}
    ignored = settings.ignored(values)
    if ignored:
        return (False, "invalid settings: " + ", ".join(ignored) + " (" + path + ")"), values
    return (True, "readable: " + path), values


def describe_shortcuts(values):
    chosen = values.get("shortcuts", {})
    keys, _ = settings.shortcuts(chosen if settings.valid("shortcuts", chosen) else {})
    if keys["sessions"] == "on":
        keys["sessions"] = "1-9"
    option = "Alt+" if tmux.WINDOWS else "Option+"
    return ", ".join("%s %s" % (name, key if key == "off" else option + key) for name, key in keys.items())


def check_sidebar_log():
    path = log_path()
    try:
        info = os.stat(path)
    except FileNotFoundError:
        if os.path.lexists(path):
            return False, "cannot inspect " + path
        return True, "no crash log found"
    except OSError:
        return False, "cannot inspect " + path
    if not stat.S_ISREG(info.st_mode):
        return False, "not a regular file: " + path
    if info.st_size:
        return False, "sidebar has logged a crash; see " + path
    return True, "no crashes recorded (empty log)"


def read_domain_plist(domain):
    """A macOS preferences domain as a dict, read only, or None when it cannot be read."""
    try:
        done = subprocess.run(["defaults", "export", domain, "-"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
        if done.returncode == 0 and done.stdout:
            prefs = plistlib.loads(done.stdout)
            if isinstance(prefs, dict):
                return prefs
    except Exception:
        # plistlib can raise ExpatError or struct.error on malformed files; doctor still runs.
        pass
    path = os.path.join(os.path.expanduser("~"), "Library", "Preferences", domain + ".plist")
    try:
        with open(path, "rb") as f:
            prefs = plistlib.load(f)
        return prefs if isinstance(prefs, dict) else None
    except Exception:
        return None


def terminal_profile_state(prefs):
    """(on, profile name) from Terminal's defaults: on is True, False (also when unset) or None."""
    if not isinstance(prefs, dict):
        return None, ""
    name = prefs.get("Default Window Settings")
    profiles = prefs.get("Window Settings")
    if not isinstance(name, str) or not name or not isinstance(profiles, dict):
        return None, ""
    profile = profiles.get(name)
    if not isinstance(profile, dict):
        return None, name
    value = profile.get("useOptionAsMetaKey", False)
    if not isinstance(value, (bool, int)):
        return None, name
    return bool(value), name


def iterm_profile_state(prefs):
    """(on, profile name) from iTerm2's defaults: on is True for Esc+ (2), else False or None."""
    if not isinstance(prefs, dict):
        return None, ""
    guid = prefs.get("Default Bookmark Guid")
    profiles = prefs.get("New Bookmarks")
    if not isinstance(guid, str) or not guid or not isinstance(profiles, list):
        return None, ""
    for profile in profiles:
        if isinstance(profile, dict) and profile.get("Guid") == guid:
            name = profile.get("Name")
            label = name if isinstance(name, str) and name else guid
            value = profile.get("Option Key Sends", 0)
            if not isinstance(value, int) or isinstance(value, bool):
                return None, label
            # Only Esc+ (2) sends the ESC prefix; Meta (1) sets the high bit and breaks Option+1.
            return value == 2, label
    return None, ""


def option_key_check():
    """Option-as-Meta on macOS as (ok, message), with ok True, False or None (not a failure)."""
    program = os.environ.get("TERM_PROGRAM", "")
    if program in ("", "tmux"):
        # tmux replaces TERM_PROGRAM with "tmux"; LC_TERMINAL still names the outer terminal.
        program = os.environ.get("LC_TERMINAL", "")
    if program == "Apple_Terminal":
        on, name = terminal_profile_state(read_domain_plist("com.apple.Terminal"))
        app, where = "Terminal", 'Settings > Profiles > Keyboard > "Use Option as Meta key"'
    elif program in ("iTerm.app", "iTerm2"):
        on, name = iterm_profile_state(read_domain_plist("com.googlecode.iterm2"))
        app, where = "iTerm2", 'Settings > Profiles > Keys (set the Option key to "Esc+")'
    else:
        return None, "not checked for this terminal; on macOS Option must act as Meta (see README)"
    which = ' (profile "%s")' % name if name else ""
    if on is True:
        return True, "on in %s%s; Option acts as Meta" % (app, which)
    if on is False:
        return False, "off in %s%s; turn on %s" % (app, which, where)
    return None, "unknown in %s%s (could not read that profile's setting); on macOS Option must act as Meta (see README)" % (app, which)


def doctor():
    """Report each setup check without starting sessions or changing any files."""
    bad = tmux.problem(require_version=True)
    executable = shutil.which(claude.executable())
    config, values = check_config()
    checks = [
        ("tmux", (not bad, bad or "version %d.%d or newer" % tmux.MIN_VERSION)),
        ("Claude Code", (bool(executable), executable or
                         "not found; install it or set DECKRAIL_CLAUDE to its path")),
        ("config.json", config),
        ("shortcuts", (True, describe_shortcuts(values))),
        ("sidebar.log", check_sidebar_log()),
    ]
    if sys.platform == "darwin":
        checks.append(("Option key", option_key_check()))
    for label, (ok, message) in checks:
        level = "OK" if ok is True else ("FAIL" if ok is False else "INFO")
        print("%s %s: %s" % (level, label, message))
    return int(any(ok is False for _, (ok, _) in checks))


def sidebar_pane():
    """Runs the sidebar, and restarts it if it crashes."""
    from deckrail import sidebar
    try:
        sidebar.main()
    except Exception:
        os.makedirs(os.path.dirname(log_path()), exist_ok=True)
        with open(log_path(), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + traceback.format_exc())
        print("The sidebar crashed and will restart. Details: " + log_path())
        time.sleep(2)
    if tmux.WINDOWS:  # exec would end the pane's process, and the pane with it
        return sidebar_pane()
    os.execv(sys.executable, [sys.executable] + sys.argv)


def clean_text(value):
    return "".join(c for c in value if c.isprintable())


def print_any_name(stream):
    """Names can hold characters that the terminal's encoding can't."""
    if hasattr(stream, "reconfigure") and (stream.encoding or "").lower() not in ("utf-8", "utf8"):
        stream.reconfigure(encoding="utf-8", errors="replace")


def find(name, items):
    """The items that match a name best: exactly, then in another case, then in part."""
    name = clean_text(name).strip()
    names = [clean_text(str(item["name"])).strip() for item in items]
    for match in (lambda n: n == name,
                  lambda n: n.casefold() == name.casefold(),
                  lambda n: name.casefold() in n.casefold()):
        found = [item for item, n in zip(items, names) if name and match(n)]
        if found:
            return found
    return []


def match_one(name, attached, extra):
    """The one item in `attached` matching `name`, or None after saying why on stderr."""
    print_any_name(sys.stdout)
    print_any_name(sys.stderr)
    found = find(name, attached)
    if not found:
        elsewhere = find(name, extra)
        print("%s isn't open in deckrail." % clean_text(str(elsewhere[0]["name"])) if len(elsewhere) == 1
              else "No session matches %s." % clean_text(name), file=sys.stderr)
        return None
    if len(found) > 1:
        print("Several sessions match %s:" % clean_text(name), file=sys.stderr)
        for w in found:
            print("  " + clean_text(str(w["name"])), file=sys.stderr)
        return None
    return found[0]


def go(name):
    """Switch to a session from another terminal."""
    attached, extra = claude.discover(claude.Processes())
    chosen_item = match_one(name, attached, extra)
    if chosen_item is None:
        return 1
    chosen = clean_text(str(chosen_item["name"]))
    # Name the session: with split view open, a bare window id can switch the other view.
    if tmux.sessions("select-window", "-t", "%s:%s" % (tmux.MAIN_SESSION, chosen_item["win"])).returncode:
        print("Could not switch to %s." % chosen, file=sys.stderr)
        return 1
    if tmux.ui("list-clients").stdout.strip():
        tmux.ui("select-pane", "-t", "deck:0.1")
    else:
        print("deckrail isn't open. You'll see %s when you run deckrail." % chosen)
    return 0


WAIT_INTERVAL = 1.0  # seconds between looks, so waiting uses next to no processor time


def wait(name, timeout=None):
    """Wait until a session stops working. The exit code says why (see README)."""
    print_any_name(sys.stdout)
    print_any_name(sys.stderr)
    if timeout is not None and (timeout < 0 or timeout != timeout):
        print("--timeout must be a number of 0 seconds or more.", file=sys.stderr)
        return 1
    label = clean_text(name)
    try:
        attached, extra = claude.discover(claude.Processes())
        item = match_one(name, attached, extra)
        if item is None:
            return 1
        label = clean_text(str(item["name"]))
        win = item.get("win")
        session_id = (item.get("session") or {}).get("sessionId")
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if win is not None:
                current = next((w for w in attached if w.get("win") == win), None)
            else:
                current = next((w for w in attached
                                if session_id and (w.get("session") or {}).get("sessionId") == session_id), None)
            if current is None or current.get("dead"):
                print("%s was closed." % label, file=sys.stderr)
                return 3
            status = str((current.get("session") or {}).get("status") or "")
            if status in claude.NEEDS_YOU:
                print("%s is waiting for you." % label, file=sys.stderr)
                return 2
            if status not in claude.WORKING:
                return 0
            if deadline is not None and time.monotonic() >= deadline:
                print("Timed out after %g seconds waiting for %s." % (timeout, label), file=sys.stderr)
                return 4
            pause = WAIT_INTERVAL
            if deadline is not None:
                pause = min(pause, max(0.0, deadline - time.monotonic()))
            time.sleep(pause)
            attached, _ = claude.discover(claude.Processes())
    except KeyboardInterrupt:
        print("\nStopped waiting for %s." % label, file=sys.stderr)
        return 130


def status(as_json=False):
    """List running sessions without opening the sidebar or changing any files."""
    attached, extra = claude.discover(claude.Processes())
    items = [
        {"name": str(w["name"]), "status": str(w["session"].get("status") or "unknown")}
        for w in attached
        if not w["dead"] and w["kind"] != "shell" and w["session"] is not None
    ]
    items.extend(
        {"name": str(e["name"]), "status": str(e["session"].get("status") or "unknown")}
        for e in extra
    )
    print_any_name(sys.stdout)
    if as_json:
        print(json.dumps(items, ensure_ascii=False))
    else:
        for item in items:
            print("%-8s %s" % (clean_text(item["status"]), clean_text(item["name"])))
    return 0


def reload():
    tmux.ui("kill-server")
    if not tmux.WINDOWS:
        tmux.sessions("kill-session", "-t", tmux.SPLIT_SESSION)
    print("Layout stopped, sessions still running. Run deckrail to reopen it.")


def stop_details():
    """Describe active work in the windows stop will actually close."""
    try:
        windows, _ = claude.discover(claude.Processes())
        statuses = [str(w["session"].get("status")) for w in windows
                    if not w["dead"] and w["kind"] != "shell" and w["session"] is not None]
    except Exception:
        # The status files are optional. A failed lookup must not prevent stopping.
        return ""
    working = sum(s in claude.WORKING for s in statuses)
    waiting = sum(s in claude.NEEDS_YOU for s in statuses)
    parts = ["%d %s" % (n, label) for n, label in ((working, "working"), (waiting, "waiting")) if n]
    return " (%s)" % ", ".join(parts) if parts else ""


def stop(yes):
    count = len(tmux.sessions("list-windows", "-t", "main").stdout.splitlines())
    if count and not yes:
        try:
            answer = input("End %d open session%s%s? y/n " % (count, "" if count == 1 else "s", stop_details()))
        except EOFError:
            answer = ""
        if not answer.lower().startswith("y"):
            return 1
    tmux.ui("kill-server")
    tmux.sessions("kill-server")
    restore.save({})
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    internal = {"_sidebar": sidebar_pane, "_main": main_pane, "_split": split_pane}
    if argv and argv[0] in internal:
        return internal[argv[0]]()
    p = argparse.ArgumentParser(prog="deckrail", description="Many Claude Code sessions in one terminal window.")
    p.add_argument("--version", action="version", version="deckrail " + __version__)
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.add_parser("doctor", help="check setup and report problems without changing anything")
    st = sub.add_parser("status", help="list running sessions without opening deckrail")
    st.add_argument("--json", action="store_true", help="output as JSON")
    g = sub.add_parser("go", help="switch to a session from another terminal")
    g.add_argument("name", metavar="NAME", help="its name, or a part that only one session has")
    w = sub.add_parser("wait", help="wait until a session stops working; exit code says why")
    w.add_argument("name", metavar="NAME", help="its name, or a part that only one session has")
    w.add_argument("--timeout", type=float, default=None, metavar="SECONDS",
                   help="stop waiting after this many seconds (default: no limit)")
    sub.add_parser("reload", help="restart the layout; sessions keep running")
    s = sub.add_parser("stop", help="end every session and quit")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask")
    args = p.parse_args(argv)
    if args.command == "doctor":
        return doctor()
    bad = tmux.problem()
    if bad:
        print(bad, file=sys.stderr)
        return 1
    if args.command == "status":
        return status(args.json)
    if args.command == "go":
        return go(args.name)
    if args.command == "wait":
        return wait(args.name, args.timeout)
    if args.command == "reload":
        return reload()
    if args.command == "stop":
        return stop(args.yes)
    return start()
