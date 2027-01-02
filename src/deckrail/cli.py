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
        restore.offer()
        size = shutil.get_terminal_size((160, 45))
        for args in (["new-session", "-d", "-s", "deck", "-c", cwd, "-x", str(size.columns),
                      "-y", str(size.lines), *pane("_sidebar")],
                     ["set", "-t", "deck", "@cwd", cwd],
                     ["split-window", "-h", "-t", "deck:0.0", "-c", cwd, *pane("_main")],
                     ["resize-pane", "-t", "deck:0.0", "-x", str(Settings()["width"])]):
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
        if tmux.sessions("has-session", "-t", "main").returncode:
            r = tmux.sessions("new-session", "-d", "-s", "main", "-c", os.getcwd(),
                              *claude.command(Settings()))
            if r.returncode:
                print("Could not start a session: " + r.stderr.strip())
                time.sleep(3)
                continue
            tmux.load_common("s")
            tmux.sessions("set", "-s", "copy-command", tmux.copy_command())
        subprocess.call(tmux.command("s") + ["attach", "-t", "main"], env=tmux.clean_env())
        time.sleep(1)


def log_path():
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "deckrail", "sidebar.log")


def check_config():
    path = settings.default_path()
    try:
        if not stat.S_ISREG(os.stat(path).st_mode):
            return False, "not a regular file: " + path
        with open(path, encoding="utf-8") as f:
            values = json.load(f)
    except FileNotFoundError:
        if os.path.lexists(path):
            return False, "cannot read " + path
        return True, "not found; defaults will be used"
    except (OSError, ValueError):
        return False, "cannot read valid JSON from " + path
    if not isinstance(values, dict):
        return False, "expected a JSON object in " + path
    ignored = [key for key in settings.DEFAULTS if key in values and not settings.valid(key, values[key])]
    if ignored:
        return False, "invalid settings: " + ", ".join(ignored) + " (" + path + ")"
    return True, "readable: " + path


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
    checks = [
        ("tmux", (not bad, bad or "version %d.%d or newer" % tmux.MIN_VERSION)),
        ("Claude Code", (bool(executable), executable or
                         "not found; install it or set DECKRAIL_CLAUDE to its path")),
        ("config.json", check_config()),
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
    if hasattr(sys.stdout, "reconfigure") and (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if as_json:
        print(json.dumps(items, ensure_ascii=False))
    else:
        for item in items:
            print("%-8s %s" % (clean_text(item["status"]), clean_text(item["name"])))
    return 0


def reload():
    tmux.ui("kill-server")
    print("Layout stopped, sessions still running. Run deckrail to reopen it.")


def stop(yes):
    count = len(tmux.sessions("list-windows", "-t", "main").stdout.splitlines())
    if count and not yes:
        try:
            answer = input("End %d open session%s? y/n " % (count, "" if count == 1 else "s"))
        except EOFError:
            answer = ""
        if not answer.lower().startswith("y"):
            return 1
    tmux.ui("kill-server")
    tmux.sessions("kill-server")
    restore.save({})
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="deckrail", description="Many Claude Code sessions in one terminal window.")
    p.add_argument("--version", action="version", version="deckrail " + __version__)
    sub = p.add_subparsers(dest="command", metavar="command")
    sub.add_parser("doctor", help="check setup and report problems without changing anything")
    st = sub.add_parser("status", help="list running sessions without opening deckrail")
    st.add_argument("--json", action="store_true", help="output as JSON")
    sub.add_parser("reload", help="restart the layout; sessions keep running")
    s = sub.add_parser("stop", help="end every session and quit")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask")
    c = sub.add_parser("completion", help="print a shell completion script")
    c.add_argument("shell", choices=("bash", "zsh", "fish"), help="the shell to print a completion script for")
    return p


def command_specs(parser):
    """(name, help, [(options, help)], [choices]) for each public command, read from the parser
    so a new command is completed without touching the scripts. Internal commands starting
    with "_" are not in the parser and never show up."""
    specs = []
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        helps = {choice.dest: choice.help for choice in action._choices_actions}
        for name, sub in action.choices.items():
            if name.startswith("_"):
                continue
            options, choices = [], []
            for a in sub._actions:
                if a.option_strings:
                    options.append((list(a.option_strings), a.help or ""))
                elif a.choices:
                    choices = list(a.choices)
            specs.append((name, helps.get(name) or "", options, choices))
    return specs


def _single_quoted(text):
    return "'" + text.replace("'", "'\\''") + "'"


def completion_script(shell):
    """A completion script for bash, zsh or fish, built from the command list."""
    specs = command_specs(build_parser())
    names = [name for name, _, _, _ in specs]
    if shell == "bash":
        lines = [
            "_deckrail() {",
            "    local cur",
            '    cur="${COMP_WORDS[COMP_CWORD]}"',
            "    COMPREPLY=()",
            "    if [[ $COMP_CWORD -eq 1 ]]; then",
            '        COMPREPLY=( $(compgen -W "%s" -- "$cur") )' % " ".join(names + ["--version", "--help"]),
            "        return",
            "    fi",
            '    case "${COMP_WORDS[1]}" in',
        ]
        for name, _, options, choices in specs:
            words = choices + [option for group, _ in options for option in group]
            if words:
                lines.append('        %s) COMPREPLY=( $(compgen -W "%s" -- "$cur") ) ;;' % (name, " ".join(words)))
        lines += ["    esac", "}", "complete -F _deckrail deckrail"]
        return "\n".join(lines) + "\n"
    if shell == "zsh":
        lines = ["#compdef deckrail", "_deckrail() {", "    local -a commands", "    commands=("]
        for name, help_text, _, _ in specs:
            lines.append("        %s" % _single_quoted("%s:%s" % (name, help_text.replace(":", " "))))
        lines += [
            "    )",
            "    _arguments '1:command:->cmd' '*::arg:->args'",
            "    case $state in",
            "        cmd) _describe 'command' commands ;;",
            "        args)",
            "            case $words[1] in",
        ]
        for name, _, options, choices in specs:
            args = []
            for group, help_text in options:
                for option in group:
                    args.append(_single_quoted("%s[%s]" % (option, help_text.replace("[", "(").replace("]", ")"))))
            if choices:
                args.append(_single_quoted("1:shell:(%s)" % " ".join(choices)))
            if args:
                lines.append("                %s) _arguments %s ;;" % (name, " ".join(args)))
        lines += [
            "            esac",
            "            ;;",
            "    esac",
            "}",
            'if [ "$funcstack[1]" = "_deckrail" ]; then',
            '    _deckrail "$@"',
            "else",
            "    compdef _deckrail deckrail",
            "fi",
        ]
        return "\n".join(lines) + "\n"
    lines = ["complete -c deckrail -f"]
    for name, help_text, options, choices in specs:
        lines.append("complete -c deckrail -n __fish_use_subcommand -a %s -d %s"
                     % (name, _single_quoted(help_text)))
        for group, option_help in options:
            flags = " ".join(("-s " + option[1]) if len(option) == 2 else ("-l " + option[2:])
                             for option in group)
            lines.append("complete -c deckrail -n '__fish_seen_subcommand_from %s' %s -d %s"
                         % (name, flags, _single_quoted(option_help)))
        for choice in choices:
            lines.append("complete -c deckrail -n '__fish_seen_subcommand_from %s' -a %s" % (name, choice))
    lines.append("complete -c deckrail -n __fish_use_subcommand -l version -d 'show the version'")
    return "\n".join(lines) + "\n"


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    internal = {"_sidebar": sidebar_pane, "_main": main_pane}
    if argv and argv[0] in internal:
        return internal[argv[0]]()
    args = build_parser().parse_args(argv)
    if args.command == "doctor":
        return doctor()
    if args.command == "completion":
        sys.stdout.write(completion_script(args.shell))
        return 0
    bad = tmux.problem()
    if bad:
        print(bad, file=sys.stderr)
        return 1
    if args.command == "status":
        return status(args.json)
    if args.command == "reload":
        return reload()
    if args.command == "stop":
        return stop(args.yes)
    return start()
