# deckrail

An open-source, unofficial terminal client for [Claude Code](https://claude.com/claude-code). All your sessions in one window, in a Slack-style sidebar you can theme and rearrange.

![deckrail with several sessions open](docs/screenshot.svg)

Each session is a row. You can see which ones are working, which finished while you were looking elsewhere, and which are waiting for you, then jump to any of them with one key.

| Mark | Meaning |
|---|---|
| `⠹` | working |
| `!` | waiting for you |
| `●` | finished since you last looked |
| `○` | idle |
| `×` | exited with an error |

The sidebar also lists background sessions, and sessions running in other terminal windows.

## Install

You need Python 3.9+, Claude Code, and tmux 3.4+ on macOS or Linux. For Windows, see [below](#windows-beta).

```sh
uv tool install git+https://github.com/neuropathogens/deckrail
# or
pipx install git+https://github.com/neuropathogens/deckrail
```

Then run `deckrail` in your project folder. New sessions start in the folder you ran it from.

To try it first without installing it, if you have [uv](https://docs.astral.sh/uv/):

```sh
uvx --from git+https://github.com/neuropathogens/deckrail deckrail
```

### Windows (beta)

You need Windows 11, Python 3.9+, Claude Code, Git, and [psmux](https://github.com/psmux/psmux) 3.4+, which is tmux for Windows. In PowerShell:

```powershell
winget install psmux
py -m pip install --user pipx
py -m pipx ensurepath
```

Open a new Windows Terminal window, then:

```powershell
pipx install git+https://github.com/neuropathogens/deckrail
deckrail doctor
deckrail
```

Use `Alt` wherever this page says `⌥`. Differences from macOS and Linux:

- deckrail can't switch to a session in another terminal window, or end it. To bring one in with `i`, you close it yourself.
- A session that exits with an error closes instead of showing `×`.

The Windows version is new. It is tested automatically with a stand-in for Claude Code, so please [report](https://github.com/neuropathogens/deckrail/issues) anything that goes wrong in real use.

## Keys

From anywhere:

| Key | Action |
|---|---|
| `⌥1`-`⌥9` | switch to a session |
| `⌥/` | find a session from anywhere. Enter opens the match. Esc returns to the pane you started in. |
| `⌥n` | new session |
| `⌥s` | move between the sidebar and the session |

In the sidebar:

| Key | Action |
|---|---|
| `↑` `↓` `Enter` | choose and open |
| `n` / `f` | new session here / in another folder (pick a recent folder with `↑` `↓`, or type a path with `Tab`) |
| `N` | new session with a model and permissions you choose, just for that one |
| `P` | open saved starting points |
| `d` | new session in the selected session's folder |
| `b` | branch: open a copy of the selected conversation, leaving the original running |
| `v` | open the selected session side by side, switch the second view, or press again on it to close (sessions keep running) |
| `S` | save the selected conversation as a Markdown file |
| `r` | resume an earlier session |
| `i` | bring in a session from **Other windows** |
| `s` | open a shell |
| `e` / `x` | rename / close |
| `w` | open the next session waiting for you, or else unread |
| `u` | mark the selected session unread |
| `t` | edit a session note shown below its name. Leave it blank to clear it. Notes are saved with restored sessions. |
| `c` | set or clear a session's color or emoji mark |
| `*` | star, which moves it to the top |
| `m` | move to a section you name |
| `J` `K` | move the session or section down / up |
| `Space` | select or unselect a session (`x`, `*` and `m` act on all selected; `Esc` clears) |
| `Enter` or `Space` on a section | collapse or expand it |
| `,` | settings (including Git branch display) |
| `/` | filter by name, folder (`~` for home) or visible Git branch; Enter prefers a name match, ↑/↓ choose, Esc clears |
| `?` | show all keys even with hints hidden. Scroll with `↑` / `↓` and press `Esc` to return |
| `q` | quit; sessions keep running |

After a restart, deckrail asks which sessions to resume. Press y for one or a for all remaining sessions. Names, folders and IDs are saved in sessions.json beside config.json, with each session's note, star, section and mark. A resumed session gets these back, and the name you gave it with `e`. Running sessions are skipped. Running `deckrail stop` clears the list. Recent folders for `f` are saved privately in folders.json beside config.json.

You can also click a row, section or setting. Drag a session onto another one to put it there, or onto a section's name to move it into that section; dragging a selected session to another section takes every selected one. On macOS, `⌥` has to act as Meta: in Terminal, turn on Settings > Profiles > Keyboard > "Use Option as Meta key". In iTerm2, set the Option key to "Esc+".

### Saved starting points

Press `P` in the sidebar to open saved starting points. Each starting point
stores a name, folder, model and permission mode in `config.json`.

- Select **+ New starting point** to save a new one.
- Type to filter starting points by name.
- Use the arrow keys to select an entry and Enter to start it.
- Press Tab to rename the selected entry.
- Press Ctrl+D to delete it, with confirmation.
- Press Esc to return to the sidebar.

Folders are stored as absolute paths so starting points work regardless of
where deckrail was launched. If a folder no longer exists, deckrail reports
the error without starting a session. Starting points using **Never ask**
permissions are clearly marked.

## Make it yours

Press `,` to change the name at the top, theme, width, key hints, Git branch display, symbols, and the permissions new sessions start with. Collapsed sections still show sessions that need you.

**Symbols** defaults to `Unicode`, which uses marks like `⠹`, `●` and `○`. Choose `Plain` (or set `"symbols": "plain"` in `config.json`) to use only ordinary keyboard characters: `*` for working, `!` for waiting for you, `+` for finished since you last looked, `o` for idle, `x` for exited with an error, `$` for a shell and `~` for a shell's status. Every status keeps its own character, so you never need color to tell them apart. Section arrows (`>` closed, `v` open), the selected marker (`>`), truncation (`.`), colored marks (`*`), prompts, key hints, the settings screen and `?` help use plain ASCII too. If your terminal isn't set to UTF-8, `Plain` is used automatically unless you chose `Unicode` or `Plain` yourself. On Windows, deckrail only uses `Plain` when you choose it. Emoji or other marks you set on a session are shown as you typed them.

**The terminal title** shows how many sessions need you, such as `(2) deckrail`, so you can tell even when the window is behind others.

**Desktop notifications** are off by default. Press `,` and turn them on to get an alert when another session starts waiting for you or finishes work. Each change sends one notification with the session name, so consider who can see your desktop. The current session stays quiet. Linux uses `notify-send` when installed, and macOS uses `osascript`. Windows uses the PowerShell 5.1 it comes with, so there the notification is from "Windows PowerShell". If you see none, check Settings > System > Notifications.

**New session permissions** sets Claude Code's permission mode for sessions you start or resume from deckrail:

| Setting | What happens |
|---|---|
| Claude's default | whatever your Claude Code settings say |
| Accept edits | file edits don't ask |
| Auto | Claude Code approves safe steps itself and stops risky ones |
| Never ask | every permission check is skipped. Claude can run any command, including destructive ones |

To choose for one session only, press `N`. It starts from your settings, so `N` then `Enter` is the same as `n`, and your settings stay as they are. You can also choose the model there. `Esc` starts nothing.

Settings are saved in `~/.config/deckrail/config.json`. You can add your own themes there, using [256-color numbers](https://en.wikipedia.org/wiki/ANSI_escape_code#8-bit) (`-1` keeps your terminal's color), then run `deckrail reload`:

```json
{
  "theme": "sea",
  "themes": {
    "sea": {"background": 24, "text": 153, "strong": 231, "muted": 110,
            "selected_background": 31, "selected_text": 231,
            "working": 221, "alert": 210, "done": 114}
  }
}
```

The Option keys that work from anywhere can be changed too, for example when your keyboard layout or window manager needs one of them. Run `deckrail reload` afterwards:

```json
{
  "shortcuts": {"new": "g", "find": "off", "focus": "x", "sessions": "off"}
}
```

`new`, `find` and `focus` (moving between the sidebar and the session) each take one character, or `"off"`. `sessions` is `⌥1`-`⌥9`, and is `"on"` or `"off"`. Anything you leave out keeps its default. These can't be used, and go back to the default with a message:

- `b d f m o p t v w y`, in either case, because Claude Code uses them with Option
- `[` and `]`, because terminals use them to start control codes
- `1`-`9` while `sessions` is on
- the same key for two shortcuts: both go back to their defaults

## Commands

- `deckrail`: open, or come back to running sessions
- `deckrail status`: list running sessions with status and name, even when deckrail is closed (missing status shows as `unknown`)
- `deckrail status --json`: print running sessions as a JSON array of `name` and `status` objects (`[]` when none)
- `deckrail go NAME`: switch to a session from another terminal. Part of the name is enough if only one session has it, and case doesn't matter. If deckrail is closed, you'll see that session when you open it. Exits 1 and changes nothing when no session or several match.
- `deckrail wait NAME [--timeout SECONDS]`: wait until a session stops working, then exit with a code that says why. Matched as in `deckrail go` (same matching and exit 1 when nothing or several match). Returns right away if it isn't working already. Omit `--timeout` to wait indefinitely.
- `deckrail doctor`: check tmux, Claude Code, settings and the sidebar crash log (and on macOS, the Option key) without starting sessions or changing files
- `deckrail reload`: restart the layout without touching sessions
- `deckrail stop`: end every session and quit

Set `DECKRAIL_CLAUDE` if `claude` isn't on your PATH. If the sidebar crashes it restarts itself and logs to `~/.local/state/deckrail/sidebar.log`.

`doctor` also lists the Option keys in your settings. It reports every check even if one fails, and exits 1 when a problem is found (0 otherwise). A missing config is normal on first run; invalid JSON or ignored settings are reported without renaming or repairing the file. A non-empty sidebar crash log is reported with its path, not its potentially sensitive contents. Both paths honor `XDG_CONFIG_HOME` / `XDG_STATE_HOME` when set.

On macOS only, `doctor` also checks whether Option acts as Meta in Terminal or iTerm2 (reading preferences only, never changing them). It checks `TERM_PROGRAM`, falling back to `LC_TERMINAL` inside tmux. When it's off, the line is `FAIL` and names the exact setting to turn on (as above). For another terminal, or when a profile can't be read (`unknown`), it prints a neutral `INFO` line and still exits 0. On Linux and Windows this check doesn't appear.

`deckrail wait` looks once a second and follows the session's id after the first look, so renaming the session while waiting doesn't lose it. Its exit code says why it returned:

- `0`: finished — it stopped working on its own, or it wasn't working when you called it
- `1`: no session matched, several matched, or `--timeout` wasn't a number of 0 seconds or more
- `2`: it is waiting for you (status `waiting` or `blocked`)
- `3`: it was closed (its window closed or its process exited)
- `4`: `--timeout` ran out while it was still working
- `130`: stopped with Ctrl+C (also exits without a traceback)

So a script can chain work on completion and keep a safety limit:

```sh
deckrail wait api && make test                  # run tests once api finishes
deckrail wait api --timeout 600 && make test    # give up after 10 minutes instead
```

## How it works

deckrail runs two private tmux servers: one owns your sessions, the other draws the layout. It doesn't read or change your tmux config or your own tmux sessions.

Status comes from the files Claude Code keeps in `~/.claude/sessions`. deckrail only reads them, and sends nothing over the network. That format is undocumented, so a Claude Code update could break the status marks. If that happens, please open an issue.

In **Other windows**, `i` brings a session into deckrail: the same conversation, in the same folder, with the same name. It can only run in one place, so deckrail asks first, then asks the other one to end and resumes it here once it's gone. On Windows you close it yourself, and deckrail opens it after that. Press `Esc` to stop waiting. On Windows, going to another session here stops it too. A session that's working or waiting for an answer is left alone. So is one that doesn't end within 10 seconds: it's never ended by force. If the conversation can't be opened here, the message shows the command that gets it back.

In **Other windows**, Enter focuses a session in macOS Terminal, iTerm2, Ghostty, Konsole, or kitty.
Konsole tab selection needs `busctl`. Raising the Konsole window also needs
X11 and `xdotool`. On Wayland, deckrail can select the tab and asks you to
switch to the window.

Ghostty support on macOS requires Ghostty 1.4.0 or newer for TTY-based
terminal matching through AppleScript. macOS may request Automation permission.

On Linux, set `allow_remote_control socket-only` in `kitty.conf` and start
kitty with a private socket (for example,
`kitty --listen-on unix:"$XDG_RUNTIME_DIR/kitty-{kitty_pid}"`). Keep this
socket private because it grants control of the terminal.

deckrail reads `KITTY_LISTEN_ON` when the layout starts. If you change it,
run `deckrail reload` from inside kitty. If the variable is unset, deckrail
skips kitty. It matches sessions by the shell process's tty under `/proc`.

On Unix, sessions inside an already-running tmux server can also be selected if that server has an attached client in a supported terminal. Deckrail looks in tmux's normal socket directory (including named sockets) and at the inherited tmux socket; it never starts another server or attaches to a detached session.

[Adding your terminal](CONTRIBUTING.md#adding-a-terminal) is a good first contribution.

## Contributors

Much of deckrail was built by [20 people](https://github.com/neuropathogens/deckrail/graphs/contributors) who picked a feature and sent it in: restoring sessions after a restart, search, branching a conversation, Windows notifications, iTerm2, kitty and Konsole support, and more. [Pick one yourself](https://github.com/neuropathogens/deckrail/issues/16). First-time contributors are welcome.

If deckrail is useful to you, a star helps other people find it.

## License

MIT. This is an independent project, not made or endorsed by Anthropic.
