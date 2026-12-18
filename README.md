# Cover Fetcher

Search many sources for album art at once, compare the results and save the one you like. Runs in the terminal or in a window.

<p>
  <img width="49%" alt="Window" src="https://github.com/user-attachments/assets/0c8ddf32-52c3-4f02-88b6-bbcd8eb83aec">
  <img width="49%" alt="Terminal" src="docs/tui.png">
</p>

## Install

With [uv](https://docs.astral.sh/uv/getting-started/installation/) (on Fedora: `sudo dnf install uv`), on Linux, macOS and Windows:

```bash
# Terminal only
uv tool install git+https://github.com/fiso64/cover-fetcher

# Terminal and window (downloads Qt, which is large)
uv tool install "cover-fetcher[gui] @ git+https://github.com/fiso64/cover-fetcher"
```

This adds the command `cover-fetcher`. If it isn't found, run `uv tool update-shell` once and open a new terminal.
Update with `uv tool upgrade cover-fetcher`. `pipx install` works the same way, but needs Python 3.12 or newer to be there already.

On Windows, there is also an app with just the window on the [releases page](https://github.com/fiso64/cover-fetcher/releases).

<details>
<summary>Run from a clone</summary>

```bash
git clone https://github.com/fiso64/cover-fetcher.git
cd cover-fetcher
python3 -m venv venv
source venv/bin/activate         # Windows: venv\Scripts\activate
pip install -e ".[gui]"          # or just "." without the window
python main.py
```
</details>

## Use

```bash
cover-fetcher "Artist - Album"          # search right away
cover-fetcher song.flac                 # for the album of a music file, find a larger cover and save it there
cover-fetcher --gui "Artist - Album"    # open a window
```

To always open a window, turn on "Open a Window by Default" in the settings. `--tui` then opens the terminal version.
There is also the command `cover-fetcher-gui`.

| Option | |
| --- | --- |
| `--services "itunes,bandcamp"` | Only search these sources |
| `--min-width 600`, `--min-height 600` | Hide smaller images |
| `--no-front-only` | Include back covers, discs, etc. |
| `--output-dir DIR`, `--filename NAME` | Where to save |
| `--no-save-prompt` | Save without asking where |
| `--exit-on-download` | Quit after saving |

`--help` lists the rest. They work with the Windows app, too: `CoverFetcher.exe [OPTIONS]`.

### Terminal

Move with the arrow keys. `Enter` views a cover, `s` saves it, `/` starts a new search and `?` shows all keys.
The mouse works as well: click to select, click again to view, double-click to save.

Covers look best in Kitty, Ghostty, Konsole, and other terminals that support sixel. Elsewhere they are shown as coarse blocks.
- In tmux, Kitty and Ghostty need `set -g allow-passthrough on` in `tmux.conf`.
- If your terminal isn't recognized correctly, set `COVER_FETCHER_GRAPHICS` to `kitty`, `sixel` or `blocks`.

### Window

Click a cover to view it, double-click to save it. Drag sources to change their order.
`Ctrl+P` opens the settings, `Alt+D` goes to the album field, `Ctrl+I` picks an image to compare with, and `Shift`+wheel scrolls a row.

## Sources

| Source | On by default | |
| --- | --- | --- |
| iTunes | yes | |
| Lidarr | yes | MusicBrainz data from Lidarr's server, which is more reliable |
| MusicBrainz | yes | |
| Bandcamp | yes | |
| Discogs | no | Needs a [token](https://www.discogs.com/settings/developers): `"discogs_token": "..."` |
| Last.fm | no | Needs an [API key](https://www.last.fm/api/account/create), only for Pro subscribers: `"lastfm_key": "..."` |
| VGMdb | no | Usually fails, as it blocks automated access |

Tokens and keys go into `~/.config/cover-fetcher/config.json`.
