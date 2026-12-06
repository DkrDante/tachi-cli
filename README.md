# tachi

[![tests](https://github.com/DkrDante/tachi-cli/actions/workflows/test.yml/badge.svg)](https://github.com/DkrDante/tachi-cli/actions/workflows/test.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-1a1b1f)
[![MIT](https://img.shields.io/badge/license-MIT-1a1b1f)](LICENSE)

Read manga, manhwa and manhua from about 350 sites, from your terminal or your phone.
One small Python server, a CLI, and a web app you can add to your iPhone's home screen.
Your library, history and reading position stay on your own computer.

![tachi on a phone: library, title page, reader and site browser](docs/screenshots/hero.png)

```bash
uv tool install .
tachi solo leveling      # search, pick a chapter, read
manhwa                   # or open the full app in your browser
```

---

## Contents

- [Where the sources come from](#where-the-sources-come-from)
- [Install](#install)
- [The app](#the-app)
- [Reading](#reading)
- [On your iPhone](#on-your-iphone)
- [The CLI](#the-cli)
- [Library, updates and trackers](#library-updates-and-trackers)
- [Coming from Tachimanga](#coming-from-tachimanga)
- [What works and what doesn't](#what-works-and-what-doesnt)
- [Development](#development)

## Where the sources come from

Tachimanga (iOS) and Mihon/Tachiyomi get their sources from the Kotlin extensions in
[keiyoushi/extensions-source](https://github.com/keiyoushi/extensions-source). Most of those
extensions are thin configs on top of a few shared site *themes*. tachi ports the biggest themes
to Python and reads each extension's config and overrides from the same repo, so one Python
implementation drives hundreds of sites.

| Theme | Sites | How |
|---|---|---|
| `madara` (WP Manga) | ~220 | HTML and WP ajax, including the encrypted "chapter protector" |
| `mangathemesia` (MangaReader WP) | ~105 | HTML and `ts_reader` JSON |
| `iken` (Vortex, Hive, Nyx, Orion, Hijala, Sana Scans and others) | 8 | JSON API |
| `mangak` (MangaK, ToonTop, Comizy) | 3 | JSON API and Next.js page data |
| MangaDex | 13 languages | Public API |
| Asura Scans | 1 | API and Astro page data; rebuilds tile-shuffled images |
| Flame Comics, Weeb Central, MangaPill, TCB Scans, MangaKatana | 5 | Ported by hand |
| WEBTOONS (Originals and Canvas) | 1 | HTML listings and the mobile site's episode API |

The hand-ported sources are all English, and the first five, together with MangaDex, Toonily and ManhuaPlus
they make up the default search set.

## Install

Needs Python 3.10 or newer.

```bash
uv tool install --editable .     # puts `tachi` and `manhwa` on your PATH
# or: pipx install .   /   pip install -e .
```

## The app

```bash
manhwa              # starts tachi in the background if needed, then opens the app
```

| Command | What it does |
|---|---|
| `manhwa phone` | prints a link and QR code for your phone |
| `manhwa status`, `stop`, `restart`, `log` | manage the background server |
| `manhwa autostart on` | macOS: keep tachi running whenever you're logged in |
| `manhwa check` | refresh the source list and test every source now |
| `manhwa solo leveling`, `manhwa updates`, ... | anything else goes to the `tachi` CLI |

**It keeps itself up to date.** Once a week, `manhwa` refreshes the source list from keiyoushi (new sites,
sites that moved domain) and runs `tachi doctor` on every source, in the background, so the app still opens
straight away. The running server switches to the new list by itself, and the next `manhwa` tells you how the
check went. Change how often with `tachi config --auto-check-days N` (0 turns it off). The refresh needs git.

<table>
<tr>
<td width="33%"><img src="docs/screenshots/library.png" alt="Library"></td>
<td width="33%"><img src="docs/screenshots/search.png" alt="Search across sites"></td>
<td width="33%"><img src="docs/screenshots/history.png" alt="History"></td>
</tr>
<tr>
<td><b>Library.</b> Continue where you left off, chapters left on every cover, and filters for what you're reading, what has new chapters and what you haven't started.</td>
<td><b>Search.</b> Searches every chosen site at once and shows one row per series, with the sites that carry it.</td>
<td><b>History.</b> Grouped by day. Resume opens the exact page, or the next chapter if you'd finished.</td>
</tr>
</table>

The app has five tabs:

- **Library.** A *Continue reading* card (it says *Up next* when you finished the last chapter), then your library.
  Filter by name or by state (Reading, New chapters, Not started, Caught up, Downloaded), and sort by recently read,
  most left to read, A-Z and more.
- **Updates.** New chapters of library titles, newest first. tachi checks every 6 hours while it's running
  (`tachi config` key `auto_update_hours`).
- **History.** Recently read, grouped by day, and your bookmarks.
- **Search.** Search every chosen site at once, or **browse a single site's catalogue** sorted by what that site
  offers (Popular, Latest updates, Newest, Top rated, A-Z). Filters narrow by genre, status and type where the site
  supports them: Madara and MangaThemesia sites, Iken and MangaK sites, Asura, MangaDex, Flame and Weeb Central.
  Titles you already follow are marked.
- **Settings.** 8 themes plus a custom background, 8 accent colours, reading options, offline reading and which
  sites to search.

Going back from a title to Search or Browse restores the page as you left it, scroll position included.
On a wide screen the tabs move into a sidebar:

![tachi on a desktop browser](docs/screenshots/desktop.png)

<table>
<tr>
<td width="33%"><img src="docs/screenshots/title.png" alt="Title page"></td>
<td width="33%"><img src="docs/screenshots/browse.png" alt="Browse a site"></td>
<td width="33%"><img src="docs/screenshots/settings.png" alt="Settings"></td>
</tr>
</table>

A title's page shows the summary, genres, status, type and author, how much you've read, and one button that does
the right thing: *Continue ch. 175*, *Read ch. 177* after you finish one, or *Start ch. 1*. The chapter list
can jump to your chapter, hide read chapters and flip the order. The menu next to a chapter marks it (or it and
everything before it) read or unread, or downloads it.

## Reading

<img src="docs/screenshots/reader.png" alt="Reader" width="300" align="right">

A chapter only counts as read once you reach the end of its last page, so peeking doesn't mark anything.

- **Two modes**, set per title: **long strip** for manhwa, or **pages**, one at a time, right to left for manga or
  left to right. In page mode, tap the edges or swipe.
- **Zoom:** pinch, or double-tap a spot.
- In long strip, **chapters flow into each other**: the next one is added below as you near the end.
- Page slider, bookmarks, auto-scroll (tap anywhere to stop), and quick controls for theme, width and gap.

Tapping toggles the bars. Settings can make taps on the top or bottom of the page scroll instead.

<br clear="right">

## On your iPhone

```bash
tachi serve        # prints a link and a QR code
```

1. Scan the QR code with your iPhone camera, or open the link in Safari. Phone and computer must be on the same Wi-Fi.
2. In Safari, tap **Share**, then **Add to Home Screen**. tachi then opens full screen, like an app.

**Sync.** The phone and the CLI share one library, history and set of tracker logins on your computer. Your
position inside a chapter is saved as you scroll: stop on your phone and `tachi continue` picks up there, or the
reverse. AniList and MyAnimeList progress updates whichever device you read on.

**Offline reading.** iPhones only let a web app save chapters over https. `tachi serve` also runs https on the next
port (8766) with a certificate from its own local authority, which you install on the phone once:
**Settings > Offline reading > Set up** in the app walks you through 5 steps. Then the download button on a title's
page saves chapters. They open with no connection, and the position you reach is sent to the computer the next
time it's reachable. On the computer itself, downloads work straight away (localhost counts as secure).

**Away from home.** Install [Tailscale](https://tailscale.com) on the computer and the phone, then open the same link
using the computer's Tailscale name or IP. Don't open the port to the internet.

**Access.** The server only answers requests that carry its access key. A device gets it in one of two ways:

- **Password (easiest):** run `tachi password` once on the computer. The phone link is then a plain address, and the
  app asks for the password the first time on each device. Wrong guesses are limited to 8 per 10 minutes. On plain
  http the password crosses your Wi-Fi unencrypted, so only sign in at home.
- **Link:** with no password set, the printed link has the key in it.

`tachi serve --reset-key` makes a new key and signs out every device; **Settings > Sign out** signs out just one.

The link uses your computer's name (for example `http://My-MacBook.local:8765`), not its Wi-Fi address, so it keeps
working when the router hands out a new address. The address is printed too, as a fallback.

<details>
<summary>About the certificate</summary>

The authority installed on your phone is limited with X.509 name constraints to home-network names and addresses:
`*.local`, `localhost`, Tailscale's `*.ts.net`, and private IP ranges. Even if its key leaked, it could not be used
to impersonate a real website. Older tachi versions made one without that limit; it's replaced automatically, so if
you installed it before, install it again from **Settings > Offline reading**.
</details>

## The CLI

```bash
tachi solo leveling                         # search your default sources
tachi search -s toonily -s mangadex love
tachi search --all --lang en tower          # every English source (slower)
tachi popular -s kingofshojo
tachi read https://toonily.com/serie/some-title/   # paste any supported URL
tachi continue                              # resume the last title you read
tachi history
tachi sources --lang en --grep scans        # list sources
tachi config --default-sources mangadex,toonily,manhuaplus
tachi update-sources                        # refresh the list from keiyoushi (needs git)
tachi doctor                                # check which sources work right now
```

When you pick a chapter, tachi starts a local reader at `http://127.0.0.1:<port>`:

- long-strip vertical scroll, with an adjustable page width that's remembered
- arrow keys or `[` and `]` change chapter; there's a chapter dropdown and a *Next chapter* button at the end of each one
- images go through the local server, so referer-protected CDNs work, and they're cached on disk
  (up to 600 MB, least recently used first)
- the next chapter is prefetched in the background
- Ctrl-C in the terminal stops the reader

Config lives in `~/.config/tachi/config.json` and reading history in `~/.local/share/tachi/history.json`.

## Library, updates and trackers

```bash
tachi library                  # followed titles: new-chapter count, last read, trackers
tachi library add <url>        # or the library button in the reader
tachi library open 3           # resumes at the next unread chapter
tachi updates                  # checks every title for new chapters, in parallel
tachi library covers           # re-fetch covers after a site changes domain
```

| Feature | How |
|---|---|
| **AniList and MyAnimeList** | `tachi track login anilist` (or `mal`), then `tachi track link <#> anilist`. Progress syncs as you read and never goes backwards. |
| **Themes** | Graphite, pure black (OLED), Midnight, Violet, Forest, Rose, Sepia, Light, or any custom background. |
| **Automatic backups** | One a day, last 7 kept (`tachi config --auto-backup-hours N --auto-backup-keep N`). Also `tachi backup create`, `list`, `restore`. |

Trackers need a free API client that you register yourself; `tachi track help` explains how. Tokens are stored
owner-only in `~/.config/tachi/trackers.json` and left out of backups unless you pass `--with-tokens`.

## Coming from Tachimanga

```bash
tachi import ~/Downloads/Tachimanga_backup_....tmb     # add --dry-run to preview
```

Run this once. It reads the backup's library, history, last-read position and read chapters, and saves them in
tachi's own data folder (`~/.local/share/tachi`), which the CLI and the phone app use from then on.

- **Matching:** each title goes to the same source in tachi. If tachi doesn't support that site, or the site is
  down, it searches your default sources for the same title.
- **Read chapters** are matched by chapter number.
- **Duplicates:** a series you read on several sites becomes a single entry.
- **Safety:** tachi backs up your existing data first.

## What works and what doesn't

The last sweep tested every English theme source (popular, then chapters, then pages): **78 of 110 work end to end**.
Sites change all the time, so check for yourself:

```bash
tachi doctor                       # every English source
tachi doctor --theme madara        # one theme
tachi doctor -s asurascans -s webtoons --json report.json
```

It walks each source the way you would (popular list, a title's chapters, a chapter's pages, the first image)
and reports the step where it broke and why.


- **Cloudflare-protected sites (about 14%) fail.** Tachimanga solves Cloudflare challenges in a WebView; tachi
  doesn't try to get around them.
- **WEBTOONS** follows keiyoushi's current extension, but it hasn't been tested against the live site yet.
  Motion comics (animated episodes) aren't supported.
- **Some sites are dead or have heavily customised markup**, which the real extension handles in custom Kotlin code.
- **Most fully custom extensions still need porting by hand** (Webtoons, for example). See
  `sources/custom_en.py`: subclass `Source` and implement `search`, `popular`, `chapters` and `pages`.
- **Asura premium and early-access chapters are hidden**, because they need a paid account.

## Development

```bash
uv sync && uv run --group dev pytest
uv run python src/tachi/gen_sources.py [path/to/extensions-source]   # rebuild the bundled source list
```

| Path | What's there |
|---|---|
| `src/tachi/sources/` | theme ports, hand-ported sites and the source registry |
| `src/tachi/doctor.py` | `tachi doctor`: end-to-end source checks |
| `src/tachi/gen_sources.py` | turns keiyoushi's extensions into `data/sources.json` |
| `src/tachi/web/` | the phone/desktop app: server, TLS, `static/index.html` |
| `src/tachi/reader/` | the CLI's local reader |
| `src/tachi/cli.py`, `cli_premium.py` | the `tachi` commands |
| `src/tachi/launcher.py` | the `manhwa` command |

tachi is not affiliated with Tachiyomi, Mihon, Tachimanga, keiyoushi or any of the sites it reads from.
Screenshots show cover art from Asura Scans; it belongs to its creators.

[MIT licensed](LICENSE).
