"""Library, updates, tracking and backup commands: the CLI side of
Tachimanga's Premium features (trackers, auto backup) plus the library they build on."""

from __future__ import annotations

import time
import zipfile
from pathlib import Path

import click
from rich import box
from rich.prompt import Prompt
from rich.table import Table

from . import backup as backup_mod
from . import library as lib
from . import sources
from .cli import console, main, open_reader
from .config import load_history
from .models import Manga
from .sources.base import chapter_number
from .trackers import TRACKERS, AniList, MyAnimeList, TrackerError, sync_chapter


def _entry(ref: str) -> dict:
    entries = lib.load()
    if ref.isdigit() and 1 <= int(ref) <= len(entries):
        return entries[int(ref) - 1]
    hit = next((e for e in entries if e["url"] == ref), None) or \
        next((e for e in entries if ref.lower() in e["title"].lower()), None)
    if not hit:
        raise click.UsageError(f"No library title matches '{ref}'. See `tachi library`.")
    return hit


def _ago(ts: int) -> str:
    if not ts:
        return "never"
    s = int(time.time() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit} ago"
    return "just now"


def _last_read(entry: dict) -> dict | None:
    return next((h for h in load_history() if h["manga_url"] == entry["url"]), None)


# -------------------------------------------------------------------- library
@main.group(invoke_without_command=True)
@click.pass_context
def library(ctx):
    """Your library: followed titles (add from the reader's library button or `library add`)."""
    if ctx.invoked_subcommand:
        return
    entries = lib.load()
    if not entries:
        console.print("[yellow]Library is empty.[/] Add titles with the library button in the reader or `tachi library add <url>`.")
        return
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("#", "Title", "Source", "New", "Last read", "Tracking", "Checked"):
        table.add_column(col)
    for i, e in enumerate(entries, 1):
        h = _last_read(e)
        new = e.get("unread_new", 0)
        table.add_row(str(i), e["title"], e["source"], f"[bold green]{new}[/]" if new else "",
                      h["chapter"] if h else "", ", ".join(sorted(e.get("tracking", {}))), _ago(e.get("last_checked", 0)))
    console.print(table)
    console.print("[dim]tachi library open <#> · tachi updates · tachi track link <#> anilist|mal[/]")


@library.command("add")
@click.argument("url")
def library_add(url):
    """Add a title by URL."""
    src = sources.for_url(url)
    if not src:
        raise click.UsageError("No supported source matches that URL.")
    with console.status(f"Loading from {src.name}…"):
        manga = src.manga_from_url(url)
        chapters = src.chapters(manga)
    lib.add(manga, chapters)
    console.print(f"[green]Added[/] {manga.title} ({len(chapters)} chapters) from {src.name}")


@library.command("remove")
@click.argument("ref")
def library_remove(ref):
    """Remove a title (number from `tachi library`, URL or part of the title)."""
    e = _entry(ref)
    lib.remove(e["url"])
    console.print(f"Removed {e['title']}")


@library.command("open")
@click.argument("ref")
@click.option("--no-browser", is_flag=True)
def library_open(ref, no_browser):
    """Open a library title, resuming where you left off."""
    e = _entry(ref)
    src = sources.get(e["source"])
    manga = Manga(src.id, e["url"], e["title"], e.get("cover"))
    with console.status(f"Fetching chapters from {src.name}…"):
        chapters = src.chapters(manga)
    h = _last_read(e)
    target = next((c for c in chapters if h and c.url == h["chapter_url"]), None)
    if target and chapters.index(target) > 0:
        # continue with the next unread chapter (lists are newest-first)
        target = chapters[chapters.index(target) - 1]
    open_reader(src, manga, target, chapters, open_browser=not no_browser)


# -------------------------------------------------------------------- updates
@library.command("covers")
def library_covers():
    """Refresh cover images from each source (fixes covers that stopped loading)."""
    n = lib.refresh_covers(on_result=lambda t, c: console.print(f"  {'[green]✓[/]' if c else '[red]✗[/]'} {t}", highlight=False))
    console.print(f"[green]Updated {n} cover(s).[/]")


@main.command()
@click.option("-w", "--workers", default=8, show_default=True, help="Titles checked in parallel.")
def updates(workers):
    """Check every library title for new chapters."""
    entries = lib.load()
    if not entries:
        console.print("[yellow]Library is empty.[/]")
        return
    found = []
    with console.status(f"Checking {len(entries)} title(s)…") as status:
        done = 0

        def progress(res):
            nonlocal done
            done += 1
            status.update(f"Checking {len(entries)} title(s)… {done}/{len(entries)}")
        results = lib.check_updates(entries, workers=workers, on_result=progress)
    for r in sorted(results, key=lambda r: r.entry["title"].lower()):
        if r.error:
            console.print(f"[red]✗[/] {r.entry['title']}: [dim]{r.error}[/]")
        elif r.new:
            found.append(r)
            names = ", ".join(c.name for c in r.new[:4]) + (f" (+{len(r.new) - 4} more)" if len(r.new) > 4 else "")
            console.print(f"[green]●[/] [bold]{r.entry['title']}[/]: {names}")
    if not found:
        console.print("[dim]No new chapters.[/]")
    else:
        console.print(f"\n[green]{sum(len(r.new) for r in found)} new chapter(s)[/] in {len(found)} title(s). "
                      "Read with `tachi library open <#>`.")


# ------------------------------------------------------------------- tracking
@main.group()
def track():
    """Sync reading progress to AniList / MyAnimeList."""


@track.command("login")
@click.argument("tracker", type=click.Choice(["anilist", "mal"]))
@click.option("--client-id", help="Your API client id (see `tachi track help`).")
@click.option("--no-browser", is_flag=True)
def track_login(tracker, client_id, no_browser):
    """Log in to a tracker."""
    t = TRACKERS[tracker]
    client_id = client_id or t.creds.get("client_id")
    if not client_id:
        _setup_help(tracker)
        client_id = Prompt.ask("Client ID").strip()
    try:
        if isinstance(t, AniList):
            url = t.login_url(client_id)
            console.print(f"Authorise tachi, then paste the token AniList shows you:\n  [link={url}]{url}[/link]")
            if not no_browser:
                click.launch(url)
            token = Prompt.ask("Token", password=True)
            user = t.save_login(client_id, token)
        else:
            assert isinstance(t, MyAnimeList)
            user = t.login(client_id, open_browser=not no_browser,
                           on_url=lambda u: console.print(f"Approve access in your browser (waiting up to 5 min):\n  [link={u}]{u}[/link]"))
    except (TrackerError, OSError) as e:
        raise click.ClickException(str(e))
    console.print(f"[green]Logged in to {t.name} as {user}[/]")


def _setup_help(tracker: str) -> None:
    if tracker == "anilist":
        console.print("Create a free AniList API client at [link]https://anilist.co/settings/developer[/link]\n"
                      "  Redirect URL: [bold]https://anilist.co/api/v2/oauth/pin[/]")
    else:
        console.print("Create a free MAL API client at [link]https://myanimelist.net/apiconfig[/link]\n"
                      "  App Type: [bold]other[/]   Redirect URL: [bold]http://127.0.0.1:8642/callback[/]")


@track.command("help")
def track_help():
    """How to get a client id for each tracker."""
    _setup_help("anilist")
    console.print()
    _setup_help("mal")


@track.command("logout")
@click.argument("tracker", type=click.Choice(["anilist", "mal"]))
def track_logout(tracker):
    """Forget a tracker's login."""
    TRACKERS[tracker].logout()
    console.print(f"Logged out of {TRACKERS[tracker].name}")


@track.command("status")
def track_status():
    """Show tracker logins and linked titles."""
    for t in TRACKERS.values():
        state = f"[green]logged in as {t.creds.get('user', '?')}[/]" if t.logged_in else "[dim]not logged in[/]"
        console.print(f"{t.name}: {state}")
    linked = [(i, e) for i, e in enumerate(lib.load(), 1) if e.get("tracking")]
    if linked:
        console.print()
        for i, e in linked:
            console.print(f"  {i}. {e['title']} → " + ", ".join(f"{k}:{v}" for k, v in e["tracking"].items()))


@track.command("link")
@click.argument("ref")
@click.argument("tracker", type=click.Choice(["anilist", "mal"]))
@click.option("--query", help="Search text (default: the title).")
def track_link(ref, tracker, query):
    """Link a library title to its AniList/MAL entry."""
    e = _entry(ref)
    t = TRACKERS[tracker]
    if not t.logged_in:
        raise click.ClickException(f"Log in first: tachi track login {tracker}")
    try:
        with console.status(f"Searching {t.name}…"):
            matches = t.search(query or e["title"])
    except TrackerError as ex:
        raise click.ClickException(str(ex))
    if not matches:
        raise click.ClickException("No matches. Try --query with a different title.")
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("#", "Title", "Chapters", "Status", "id"):
        table.add_column(col)
    for i, m in enumerate(matches, 1):
        table.add_row(str(i), m.title, str(m.chapters or "?"), (m.status or "").lower(), str(m.id))
    console.print(table)
    ans = Prompt.ask("Pick the matching entry (q to cancel)", default="1")
    if not ans.isdigit() or not 1 <= int(ans) <= len(matches):
        return
    m = matches[int(ans) - 1]
    tracking = {**e.get("tracking", {}), tracker: m.id}
    lib.update_entry(e["url"], tracking=tracking)
    console.print(f"[green]Linked[/] {e['title']} → {t.name} '{m.title}'")
    h = _last_read(e)
    if h:
        for note in sync_chapter({tracker: m.id}, chapter_number(h["chapter"])):
            console.print(f"  {note}")


@track.command("unlink")
@click.argument("ref")
@click.argument("tracker", type=click.Choice(["anilist", "mal"]))
def track_unlink(ref, tracker):
    """Remove a tracker link from a library title."""
    e = _entry(ref)
    tracking = {k: v for k, v in e.get("tracking", {}).items() if k != tracker}
    lib.update_entry(e["url"], tracking=tracking)
    console.print(f"Unlinked {e['title']} from {TRACKERS[tracker].name}")


@track.command("sync")
@click.argument("ref", required=False)
def track_sync(ref):
    """Push your last-read chapter to linked trackers (all titles, or one)."""
    entries = [_entry(ref)] if ref else [e for e in lib.load() if e.get("tracking")]
    if not entries:
        console.print("[yellow]No linked titles.[/] Use `tachi track link <#> anilist|mal`.")
        return
    for e in entries:
        h = _last_read(e)
        if not h:
            continue
        notes = sync_chapter(e.get("tracking", {}), chapter_number(h["chapter"]))
        console.print(f"{e['title']}: " + ("; ".join(notes) if notes else "[dim]up to date[/]"))


# --------------------------------------------------------------------- backup
@main.group()
def backup():
    """Back up / restore library, history and settings (auto backups run daily)."""


@backup.command("create")
@click.option("-o", "--output", type=click.Path(path_type=Path), help="File or folder to write to.")
@click.option("--with-tokens", is_flag=True, help="Also include tracker logins (keep the file private!).")
def backup_create(output, with_tokens):
    """Create a backup now."""
    path = backup_mod.create(output, include_tokens=with_tokens)
    console.print(f"[green]Backup written:[/] {path}")


@backup.command("restore")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--replace", is_flag=True, help="Replace library/history instead of merging.")
def backup_restore(file, replace):
    """Restore from a backup file."""
    try:
        restored = backup_mod.restore(file, merge=not replace)
    except (ValueError, KeyError) as e:
        raise click.ClickException(str(e))
    console.print(f"[green]Restored:[/] {', '.join(restored)} ({'replaced' if replace else 'merged'})")


@main.command("import")
@click.argument("file", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--dry-run", is_flag=True, help="Show what would be imported without saving anything.")
def import_cmd(file, dry_run):
    """Import a Tachimanga backup (.tmb): library, history and read chapters. Run it once."""
    from . import importer

    try:
        items = importer.read_backup(file)
    except (ValueError, zipfile.BadZipFile) as e:
        raise click.ClickException(str(e))
    n_lib = sum(i.in_library for i in items)
    console.print(f"Backup has [bold]{n_lib}[/] library titles and [bold]{len(items) - n_lib}[/] more in history. "
                  "Matching them to sources (this checks each site, ~1-2 min)...")
    done = [0]

    def tick(it):
        done[0] += 1
        mark = {"ok": "[green]✓[/]", "migrated": "[yellow]→[/]", "missing": "[red]✗[/]"}[it.status]
        console.print(f"  {done[0]:>3}/{len(items)} {mark} {it.title}"
                      + (f" [dim]({it.note})[/]" if it.status != "ok" else ""), highlight=False)

    importer.resolve(items, on_item=tick)
    ok = [i for i in items if i.status == "ok"]
    moved = [i for i in items if i.status == "migrated"]
    missing = [i for i in items if i.status == "missing"]
    console.print(f"\n[green]{len(ok)} matched[/], [yellow]{len(moved)} moved to another source[/], "
                  f"[red]{len(missing)} not found[/].")
    if dry_run:
        console.print("[dim]Dry run: nothing saved.[/]")
        return
    safety = backup_mod.create()
    res = importer.apply(items)
    console.print(f"[green]Imported:[/] {res['library_added']} titles added to your library, "
                  f"{res['history_added']} added to history. Saved for good, so there's no need to import again.\n"
                  f"[dim]Your previous tachi data was backed up first: {safety}[/]")
    if missing:
        console.print("[dim]Not found (add them by hand with `tachi library add <url>` if you find them):[/] "
                      + ", ".join(i.title for i in missing if i.in_library), highlight=False)


@main.command()
@click.option("--clear", is_flag=True, help="Remove the password (devices then need the link with the key).")
def password(clear):
    """Set the password a phone types to sign in to the web app (instead of needing the link)."""
    from .web.server import set_password

    if clear:
        set_password(None)
        console.print("Password removed. Devices that already signed in stay signed in.")
        return
    pw = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    if len(pw) < 6:
        raise click.ClickException("Use at least 6 characters.")
    set_password(pw)
    console.print("Password set. Open the app on a new device and type it once.\n"
                  "[dim]To sign every device out, run `tachi serve --reset-key`.[/]")


@main.command()
@click.option("--port", default=8765, show_default=True)
@click.option("--host", default="0.0.0.0", show_default=True, help="Use 127.0.0.1 to allow only this computer.")
@click.option("--reset-key", is_flag=True, help="Make a new access key (disconnects every phone).")
def serve(port, host, reset_key):
    """Run tachi as a web app for your phone (iPhone: Add to Home Screen). Syncs with the CLI."""
    from .web.server import access_key, has_password, lan_addresses
    from .web.server import serve as run_server

    if reset_key:
        access_key(reset=True)

    def ready(real_port, key):
        hosts = lan_addresses() if host == "0.0.0.0" else [host]
        lan_q = "" if has_password() and host == "0.0.0.0" else f"?key={key}"
        urls = [f"http://{h}:{real_port}/{lan_q}" for h in hosts]
        console.print("\n[bold green]tachi is running.[/] Open this on your phone (same Wi-Fi):\n")
        for u in urls:
            console.print(f"  [cyan][link={u}]{u}[/link][/]")
        try:
            import io

            import qrcode
            qr = qrcode.QRCode(border=1)
            qr.add_data(urls[0])
            buf = io.StringIO()
            qr.print_ascii(out=buf, invert=True)
            console.print("\n" + buf.getvalue(), highlight=False)
        except Exception:
            pass
        console.print("[dim]iPhone: open the link in Safari → Share → Add to Home Screen.\n"
                      "Away from home: install Tailscale on both devices and use this computer's Tailscale name.\n"
                      "Library, history, reading position and trackers are shared with the CLI. Ctrl-C to stop.[/]\n")

    try:
        run_server(host, port, on_ready=ready)
    except OSError as e:
        raise click.ClickException(f"Can't listen on {host}:{port} ({e}). Try --port 8766.")
    console.print("[dim]Server stopped.[/]")


@backup.command("list")
def backup_list():
    """List saved backups."""
    items = backup_mod.list_backups()
    if not items:
        console.print("[dim]No backups yet.[/]")
        return
    for p in items:
        console.print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(p.stat().st_mtime))}  "
                      f"{p.stat().st_size // 1024:>5} KB  {p}")
