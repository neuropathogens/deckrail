"""The `deckrail` command."""
import argparse
import json
import os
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
    for label, (ok, message) in checks:
        print("%s %s: %s" % ("OK" if ok else "FAIL", label, message))
    return int(any(not ok for _, (ok, _) in checks))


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


def go(name):
    """Switch to a session from another terminal."""
    attached, extra = claude.discover(claude.Processes())
    print_any_name(sys.stdout)
    print_any_name(sys.stderr)
    found = find(name, attached)
    if not found:
        elsewhere = find(name, extra)
        print("%s isn't open in deckrail." % clean_text(str(elsewhere[0]["name"])) if len(elsewhere) == 1
              else "No session matches %s." % clean_text(name), file=sys.stderr)
        return 1
    if len(found) > 1:
        print("Several sessions match %s:" % clean_text(name), file=sys.stderr)
        for w in found:
            print("  " + clean_text(str(w["name"])), file=sys.stderr)
        return 1
    chosen = clean_text(str(found[0]["name"]))
    # Name the session: with split view open, a bare window id can switch the other view.
    if tmux.sessions("select-window", "-t", "%s:%s" % (tmux.MAIN_SESSION, found[0]["win"])).returncode:
        print("Could not switch to %s." % chosen, file=sys.stderr)
        return 1
    if tmux.ui("list-clients").stdout.strip():
        tmux.ui("select-pane", "-t", "deck:0.1")
    else:
        print("deckrail isn't open. You'll see %s when you run deckrail." % chosen)
    return 0


def status(as_json=False, count=False):
    """List running sessions without opening the sidebar or changing any files."""
    try:
        attached, extra = claude.discover(claude.Processes())
    except OSError as exc:
        if not count:
            raise
        print("Could not read session status: %s" % exc, file=sys.stderr)
        return 2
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
    if count:
        waiting = sum(item["status"] in claude.NEEDS_YOU for item in items)
        working = sum(item["status"] in claude.WORKING for item in items)
        parts = ["%d %s" % (n, label) for n, label in ((waiting, "waiting"), (working, "working")) if n]
        if parts:
            print(", ".join(parts))
        return int(bool(waiting))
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
    formats = st.add_mutually_exclusive_group()
    formats.add_argument("--json", action="store_true", help="output as JSON")
    formats.add_argument("--count", action="store_true", help="show waiting and working counts")
    g = sub.add_parser("go", help="switch to a session from another terminal")
    g.add_argument("name", metavar="NAME", help="its name, or a part that only one session has")
    sub.add_parser("reload", help="restart the layout; sessions keep running")
    s = sub.add_parser("stop", help="end every session and quit")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask")
    args = p.parse_args(argv)
    if args.command == "doctor":
        return doctor()
    bad = tmux.problem()
    if bad:
        print(bad, file=sys.stderr)
        return 2 if args.command == "status" and args.count else 1
    if args.command == "status":
        return status(args.json, args.count)
    if args.command == "go":
        return go(args.name)
    if args.command == "reload":
        return reload()
    if args.command == "stop":
        return stop(args.yes)
    return start()
