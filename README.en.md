# 🦥 Lazy Janitor

[한국어](README.md) · **English** · [日本語](README.ja.md)

A lazy janitor: a small TUI app for cleaning up your Mac's Downloads
folder, Trash, apps, Docker, and caches in one go.

On launch it opens the **Analyze** screen, listing things you can
clean up sorted by how much space you'd reclaim. Clean selected items
at once, or press Enter to see details and pick item by item.

![Analyze screen](docs/screenshot-analysis.svg)

![Detail view](docs/screenshot-detail.svg)

## Install

```sh
brew install hunchulchoi/tap/lazy-janitor
lazy-janitor
```

It checks for a new version on startup and shows a modal if one is
available; press `U` to update via brew and restart. You can also run
`lazy-janitor --update`, or set `LAZY_JANITOR_NO_UPDATE_CHECK=1` to
skip the check.

## Language

The UI is available in Korean, English, and Japanese. It follows your
system locale, `L` cycles languages, and
`LAZY_JANITOR_LANG=en|ja|ko` overrides it. Your choice is remembered.

## Tabs

| Tab | What it does |
|---|---|
| `0` Analyze | Finds old Trash items, old installers, large caches, dev caches (npm, gradle, pip, brew, …), Xcode DerivedData, Docker prune space, and long-unused apps, with estimated reclaimable size |
| `1` Downloads | Organizes `~/Downloads` into category folders (`_정리/문서`, …). Files from the last 7 days are excluded by default; installers older than 30 days go to Trash |
| `2` Trash | Items by size; empty only items older than 30 days, or everything |
| `3` Apps | Apps by size and last-used date. Uninstall with related files (brew cask apps via `brew uninstall`), with admin-password retry |
| `4` History | Cleanup/delete records stored in SQLite |
| `5` Docker | Images and volumes with selective delete, `p` prune, `P` full prune. Asks about force delete when an item is in use |
| `6` Cache | `~/Library/Caches` and `~/.cache` by size, with selective delete |

![Downloads tab](docs/screenshot-downloads.svg)

## Keys

| Key | Action |
|---|---|
| `0`–`6`, Tab | Switch tab |
| `↑` `↓`, `j` `k` | Move |
| Space | Select / deselect |
| `A` | Select all / none |
| Enter | (Analyze) details, (Downloads) organize |
| `c` | (Analyze) clean selected |
| `d` / `D`(`x`) | Delete (to Trash) / permanent or force delete |
| `e` / `E` | Empty Trash older than 30 days / everything |
| `p` / `P` | (Docker) prune / full prune |
| `u` | Undo last move |
| `U` | Check for updates |
| `L` | Cycle language (한국어 → English → 日本語) |
| `g` | Refresh |
| `/` | Search (Enter apply, Esc clear) |
| `s` | Cycle sort (name, size, date, type, least recently used) |
| `q` | Quit (confirmation modal) |

- Before deleting or cleaning, a modal shows the target list and
  total size for confirmation.
- A log panel shows progress while working.
- Keys work the same in Korean input mode (ㅇ=d, ㄹ=f, ㄴ=s, …).
- Sizes are colored: yellow 10MB+, magenta 100MB+, red 1GB+.
- Records live in `~/Library/Application Support/LazyJanitor/` as
  JSON (for undo) and SQLite (for the History tab). Permanent deletes
  and emptying Trash cannot be undone.

## Permissions

Reading the Trash etc. requires Full Disk Access for your terminal
app. If it's missing you'll see guidance, and pressing `o` opens the
relevant System Settings pane. Add your terminal (Terminal, iTerm,
…), turn it on, and restart the terminal.

## Privacy

Nothing is collected. No usage stats, file lists, or delete history
ever leave your Mac; cleanup records stay local.

The only network request is the update check: on startup it reads
just the latest version number from GitHub and sends nothing else.
Run with `LAZY_JANITOR_NO_UPDATE_CHECK=1` and there are no network
requests at all.

## Development

Pure Python 3 standard library, no dependencies.

```sh
python3 lazy_janitor.py            # TUI (default)
python3 lazy_janitor.py --web      # browser UI
python3 lazy_janitor.py --dry-run  # preview Downloads cleanup
python3 -m pytest tests/
./build.sh                         # build dist/Lazy Janitor.app
```
