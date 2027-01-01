# Contributing

Bug reports, fixes and features are welcome. For anything large, open an issue first so we can agree on the approach.

Looking for something to work on? See [Pick a feature](https://github.com/neuropathogens/deckrail/issues?q=is%3Aissue+is%3Aopen+Pick+a+feature).

## Set up

```sh
git clone https://github.com/neuropathogens/deckrail
cd deckrail
PYTHONPATH=src python3 -m deckrail                        # run it
PYTHONPATH=src python3 tests/test_unit.py                 # fast
PYTHONPATH=src python3 tests/test_end_to_end.py           # drives the real program
```

On Windows, run `$env:PYTHONPATH = "src"` once, then `py tests/test_unit.py` and so on.

The end-to-end test uses a temporary home folder, its own tmux sockets and a stand-in for Claude Code, so it can't affect your sessions. To try changes beside a deckrail you already have open, set `DECKRAIL_SOCKET=dev`.

## Where things are

| File | What it does |
|---|---|
| `cli.py` | commands, starting and stopping |
| `sidebar.py` | the sidebar: rows, keys, drawing |
| `settings.py` | saved settings, themes, permission modes |
| `claude.py` | everything that depends on Claude Code |
| `terminals.py` | bringing other terminal windows to the front |
| `tmux.py`, `*.conf` | the two tmux servers |
| `windows.py`, `wincurses.py` | processes, notifications and the screen on Windows |

## Adding a terminal

Write a function in `terminals.py` that takes a tty path such as `/dev/ttys003` and returns `True` if it brought that window to the front. Add it to `TERMINALS`. It must report failure without launching anything when that terminal isn't running. An adapter can return `FocusResult.TAB_SELECTED` when it selected a tab but could not raise the window. Say in the pull request which version you tested.

## Pull requests

- Use only the Python standard library, and keep Python 3.9 working.
- Add a test for behavior you change.
- Keep each pull request to one thing.
