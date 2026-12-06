"""tachi: search and read manga/manhwa from hundreds of Tachiyomi-extension sources."""

from __future__ import annotations

import sys
from concurrent.futures import ThreadPoolExecutor, as_completed

import click
from rich import box
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table

from . import __version__, sources
from .config import config_dir, data_dir, load_config, load_history, save_config
from .models import Chapter, Manga
from .sources.base import Source

console = Console()
PAGE = 25


class DefaultGroup(click.Group):
    """`tachi solo leveling` means `tachi search solo leveling`."""

    def parse_args(self, ctx, args):
        if args and args[0] not in self.commands and args[0] not in ("--help", "-h", "--version"):
            args = ["search", *args]
        return super().parse_args(ctx, args)


@click.group(cls=DefaultGroup, invoke_without_command=True)
@click.version_option(__version__, prog_name="tachi")
@click.pass_context
def main(ctx):
    """Search and read manga/manhwa from hundreds of sources.

    \b
      tachi solo leveling              search your default sources
      tachi search -s toonily omniscient
      tachi search --all --lang en tower of god
      tachi read https://toonily.com/serie/some-title/
      tachi continue                   resume the last thing you read
      tachi updates                    new chapters for titles in your library
      tachi track link 1 anilist       sync reading progress to AniList / MAL
      tachi backup create              back up library, history and settings
    """
    try:
        from .backup import maybe_auto_backup
        maybe_auto_backup()
    except Exception as e:  # a failed backup must never block reading
        console.print(f"[dim]auto-backup skipped: {e}[/]")
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


# ------------------------------------------------------------------ helpers
def resolve_sources(source_ids: tuple[str, ...], all_: bool, lang: str | None) -> list[Source]:
    cfg = load_config()
    lang = lang or cfg["lang"]
    if all_:
        chosen = [s for s in sources.all_sources().values() if s.lang in (lang, "all")]
    else:
        ids = source_ids or tuple(cfg["default_sources"])
        chosen = []
        for sid in ids:
            try:
                chosen.append(sources.get(sid))
            except KeyError:
                hits = sources.find(sid)
                if len(hits) == 1:
                    chosen.append(hits[0])
                else:
                    hint = f" Did you mean: {', '.join(h.id for h in hits[:6])}?" if hits else ""
                    console.print(f"[yellow]Unknown source '{sid}'.{hint}[/]")
    if not cfg["show_nsfw"]:
        chosen = [s for s in chosen if not s.nsfw]
    return chosen


def fan_out(srcs: list[Source], fn, label: str, limit: int) -> list[Manga]:
    results: list[Manga] = []
    failed: list[str] = []
    with console.status(f"{label} on {len(srcs)} source(s)…"), ThreadPoolExecutor(max_workers=min(16, len(srcs) or 1)) as pool:
        futs = {pool.submit(fn, s): s for s in srcs}
        for fut in as_completed(futs):
            src = futs[fut]
            try:
                results.extend(fut.result()[:limit])
            except Exception as e:
                failed.append(f"{src.id}: {str(e)[:90]}")
    order = {s.id: i for i, s in enumerate(srcs)}
    results.sort(key=lambda m: order.get(m.source_id, 0))
    if failed:
        console.print(f"[dim]{len(failed)} source(s) failed: " + "; ".join(failed[:4]) + (" …" if len(failed) > 4 else "") + "[/]")
    return results


def pick_manga(results: list[Manga]) -> Manga | None:
    if not results:
        console.print("[red]Nothing found.[/]")
        return None
    table = Table(box=box.SIMPLE_HEAD, show_lines=False, pad_edge=False)
    table.add_column("#", style="bold cyan", justify="right")
    table.add_column("Title")
    table.add_column("Source", style="magenta")
    for i, m in enumerate(results, 1):
        table.add_row(str(i), m.title, sources.get(m.source_id).name)
    console.print(table)
    while True:
        ans = Prompt.ask("Pick a title [dim](number, q to quit)[/]", default="1").strip().lower()
        if ans in ("q", "quit"):
            return None
        if ans.isdigit() and 1 <= int(ans) <= len(results):
            return results[int(ans) - 1]
        console.print("[red]Enter a number from the list.[/]")


def pick_chapter(chapters: list[Chapter], title: str) -> Chapter | None:
    """Chapters are newest-first. Paged menu with jump-by-chapter-number."""
    page = 0
    pages = max(1, (len(chapters) + PAGE - 1) // PAGE)
    while True:
        chunk = chapters[page * PAGE:(page + 1) * PAGE]
        table = Table(box=box.SIMPLE_HEAD, title=f"{title} — {len(chapters)} chapters (page {page + 1}/{pages})",
                      title_style="bold", title_justify="left", pad_edge=False)
        table.add_column("#", style="bold cyan", justify="right")
        table.add_column("Chapter")
        table.add_column("Date", style="dim")
        for i, ch in enumerate(chunk, page * PAGE + 1):
            table.add_row(str(i), ch.name, ch.date or "")
        console.print(table)
        ans = Prompt.ask(
            "[dim]number · [bold]c<N>[/] jump to chapter N · [bold]f[/]irst · [bold]l[/]atest · "
            "[bold]n[/]/[bold]p[/] page · [bold]q[/]uit[/]", default="l").strip().lower()
        if ans in ("q", "quit"):
            return None
        if ans in ("l", "latest"):
            return chapters[0]
        if ans in ("f", "first"):
            return chapters[-1]
        if ans == "n":
            page = min(page + 1, pages - 1)
        elif ans == "p":
            page = max(page - 1, 0)
        elif ans.startswith("c") and ans[1:].strip().replace(".", "", 1).isdigit():
            want = float(ans[1:])
            hit = next((c for c in chapters if c.number == want), None)
            if hit:
                return hit
            console.print(f"[red]No chapter numbered {ans[1:]}.[/]")
        elif ans.isdigit() and 1 <= int(ans) <= len(chapters):
            return chapters[int(ans) - 1]
        else:
            console.print("[red]Didn't understand that.[/]")


def open_reader(src: Source, manga: Manga, chapter: Chapter | None = None,
                chapters: list[Chapter] | None = None, open_browser: bool = True) -> None:
    from .reader.server import serve

    if chapters is None:
        with console.status(f"Fetching chapters from {src.name}…"):
            chapters = src.chapters(manga)
    if not chapters:
        console.print("[red]No chapters found (the site may have changed or blocked the request).[/]")
        return
    if chapter is None:
        chapter = pick_chapter(chapters, manga.title)
        if chapter is None:
            return

    def ready(url):
        console.print(f"\n[bold green]Reading[/] [cyan]{manga.title}[/] · {chapter.name}")
        console.print(f"  reader: [link={url}]{url}[/link]")
        console.print("  [dim]← / → switch chapters in the browser · Ctrl-C here to stop[/]")

    port = load_config().get("reader_port", 0)
    serve(src, manga, chapters, chapter, port=port, open_browser=open_browser, on_ready=ready,
          notify=lambda msg: console.print(f"  [magenta]•[/] {msg}"))
    console.print("[dim]Reader stopped.[/]")


# ----------------------------------------------------------------- commands
@main.command()
@click.argument("query", nargs=-1, required=True)
@click.option("-s", "--source", "source_ids", multiple=True, help="Source id or name (repeatable). See `tachi sources`.")
@click.option("-a", "--all", "all_", is_flag=True, help="Search every source in --lang (slower).")
@click.option("--lang", help="Language for --all (default from config, e.g. en, es, pt-BR).")
@click.option("-l", "--limit", default=8, show_default=True, help="Max results per source.")
@click.option("--no-browser", is_flag=True, help="Print the reader URL instead of opening it.")
def search(query, source_ids, all_, lang, limit, no_browser):
    """Search sources for a title and read it."""
    q = " ".join(query)
    srcs = resolve_sources(source_ids, all_, lang)
    if not srcs:
        raise click.UsageError("No usable sources selected.")
    manga = pick_manga(fan_out(srcs, lambda s: s.search(q), f"Searching '{q}'", limit))
    if manga:
        open_reader(sources.get(manga.source_id), manga, open_browser=not no_browser)


@main.command()
@click.option("-s", "--source", "source_id", required=True, help="Source id or name.")
@click.option("--page", default=1, show_default=True)
@click.option("--no-browser", is_flag=True)
def popular(source_id, page, no_browser):
    """Browse a source's popular titles."""
    srcs = resolve_sources((source_id,), False, None)
    if not srcs:
        raise click.UsageError(f"Unknown source {source_id}")
    manga = pick_manga(fan_out(srcs, lambda s: s.popular(page), "Loading popular", 50))
    if manga:
        open_reader(srcs[0], manga, open_browser=not no_browser)


@main.command()
@click.argument("url")
@click.option("--no-browser", is_flag=True)
def read(url, no_browser):
    """Open a title (or a chapter) by its URL on any supported site."""
    src = sources.for_url(url)
    if not src:
        raise click.UsageError("No supported source matches that URL's domain. Try `tachi sources --grep <domain>`.")
    with console.status(f"Loading from {src.name}…"):
        try:
            manga = src.manga_from_url(url)
            chapters = src.chapters(manga)
        except Exception:
            # maybe a chapter URL: try its parent page
            parent = url.rstrip("/").rsplit("/", 1)[0] + "/"
            manga = src.manga_from_url(parent)
            chapters = src.chapters(manga)
    target = next((c for c in chapters if c.url.rstrip("/") == url.rstrip("/")), None)
    open_reader(src, manga, target, chapters, open_browser=not no_browser)


@main.command(name="continue")
@click.argument("n", default=1)
@click.option("--no-browser", is_flag=True)
def continue_(n, no_browser):
    """Resume the Nth most recent title in your history (default: last)."""
    hist = load_history()
    if not hist:
        console.print("[yellow]No reading history yet.[/]")
        return
    h = hist[min(n, len(hist)) - 1]
    if not no_browser:  # the app's reader picks up on the exact page you left, on any device
        from urllib.parse import quote

        from . import launcher

        if launcher.start(quiet=True):
            local, _ = launcher._links()
            q = lambda v: quote(v, safe="")  # noqa: E731
            import webbrowser

            webbrowser.open(f"{local}#/read?src={q(h['source'])}&manga={q(h['manga_url'])}"
                            f"&ch={q(h['chapter_url'])}&resume=1")
            page = f", page {int(h.get('pos') or 0) + 1}" if (h.get("pos") or 0) >= 1 else ""
            console.print(f"Resuming [bold]{h['title']}[/]: {h['chapter']}{page}")
            return
    src = sources.get(h["source"])
    manga = Manga(src.id, h["manga_url"], h["title"])
    with console.status(f"Fetching chapters from {src.name}…"):
        chapters = src.chapters(manga)
    target = next((c for c in chapters if c.url == h["chapter_url"]), None)
    if target:
        newer = chapters.index(target)
        if newer:
            console.print(f"[green]{newer} new chapter(s) since you last read.[/]")
    open_reader(src, manga, target, chapters, open_browser=not no_browser)


@main.command()
def history():
    """Show recently read titles."""
    hist = load_history()
    if not hist:
        console.print("[yellow]No reading history yet.[/]")
        return
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("#", "Title", "Last chapter", "Source"):
        table.add_column(col)
    for i, h in enumerate(hist[:30], 1):
        table.add_row(str(i), h["title"], h["chapter"], h["source"])
    console.print(table)
    console.print("[dim]Resume with: tachi continue <#>[/]")


@main.command(name="sources")
@click.option("--lang", help="Filter by language code.")
@click.option("--theme", help="Filter by theme (madara, mangathemesia, api).")
@click.option("-g", "--grep", help="Filter by id, name or domain.")
@click.option("--sfw", is_flag=True, help="Hide NSFW sources.")
def list_sources(lang, theme, grep, sfw):
    """List available sources."""
    rows = list(sources.all_sources().values())
    if lang:
        rows = [s for s in rows if s.lang.lower() == lang.lower()]
    if theme:
        rows = [s for s in rows if s.theme == theme]
    if grep:
        g = grep.lower()
        rows = [s for s in rows if g in s.id or g in s.name.lower() or g in s.base_url]
    if sfw:
        rows = [s for s in rows if not s.nsfw]
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("id", "name", "lang", "theme", "url"):
        table.add_column(col)
    for s in sorted(rows, key=lambda s: (s.lang, s.id)):
        table.add_row(s.id, s.name + (" [red]18+[/]" if s.nsfw else ""), s.lang, s.theme, f"[dim]{s.base_url}[/]")
    console.print(table)
    console.print(f"[dim]{len(rows)} source(s) · registry: {sources.registry_path()}[/]")


@main.command()
@click.option("-s", "--source", "source_ids", multiple=True, help="Check only these sources (repeatable).")
@click.option("--lang", default="en", show_default=True, help="Language of the sources to check.")
@click.option("--theme", help="Only sources of this theme (madara, mangathemesia, iken, mangak, custom...).")
@click.option("--nsfw", is_flag=True, help="Include NSFW sources.")
@click.option("-j", "--workers", default=12, show_default=True, help="Sources checked at the same time.")
@click.option("--json", "json_path", type=click.Path(dir_okay=False), help="Also write the results to this JSON file.")
def doctor(source_ids, lang, theme, nsfw, workers, json_path):
    """Check which sources work: popular list, chapters, pages and an image."""
    import json as jsonlib
    import time

    from .doctor import STEPS, run as check_sources
    if source_ids:
        srcs = []
        for sid in source_ids:
            try:
                srcs.append(sources.get(sid))
            except KeyError:
                raise click.UsageError(f"Unknown source: {sid}. See `tachi sources`.")
    else:
        srcs = [s for s in sources.all_sources().values() if s.lang.lower() == lang.lower()
                and (nsfw or not s.nsfw) and (not theme or (s.theme or "custom") == theme)]
    if not srcs:
        raise click.UsageError("No sources match.")
    done = 0
    with console.status(f"Checking {len(srcs)} sources...") as status:
        def tick(r):
            nonlocal done
            done += 1
            status.update(f"Checking {len(srcs)} sources... {done} done")
        results = check_sources(srcs, workers=workers, on_result=tick)
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for col in ("", "source", "theme", "failed at", "why", "time"):
        table.add_column(col)
    for r in results:
        table.add_row("[green]ok[/]" if r.ok else "[red]fail[/]", r.source, f"[dim]{r.theme}[/]", r.step,
                      f"[dim]{r.error}[/]", f"{r.seconds:g}s")
    console.print(table)
    ok = sum(r.ok for r in results)
    by_step = {s: sum(1 for r in results if r.step == s) for s in STEPS}
    fails = ", ".join(f"{n} at {s}" for s, n in by_step.items() if n)
    console.print(f"[bold]{ok} of {len(results)} work end to end.[/]" + (f" [dim]Failed: {fails}.[/]" if fails else ""))
    if json_path:
        with open(json_path, "w") as f:
            jsonlib.dump({"checked": int(time.time()), "ok": ok, "total": len(results),
                          "results": [r.as_dict() for r in results]}, f, indent=1)
        console.print(f"[dim]Saved {json_path}[/]")


@main.command(name="update-sources")
def update_sources():
    """Re-generate the source list from keiyoushi/extensions-source (needs git)."""
    from .gen_sources import update
    out = data_dir() / "sources.json"
    with console.status("Fetching keiyoushi/extensions-source (sparse clone)…"):
        n = update(out)
    console.print(f"[green]Saved {n} sources to {out}[/]")


@main.command()
@click.option("--default-sources", help="Comma-separated source ids searched by default.")
@click.option("--lang", help="Default language for --all.")
@click.option("--nsfw/--no-nsfw", default=None, help="Show or hide NSFW sources.")
@click.option("--port", type=int, help="Fixed reader port (0 = random).")
@click.option("--auto-backup-hours", type=int, help="Hours between automatic backups (0 = off).")
@click.option("--auto-backup-keep", type=int, help="How many automatic backups to keep.")
@click.option("--auto-check-days", type=int, help="Days between manhwa's source refresh and check (0 = off).")
def config(default_sources, lang, nsfw, port, auto_backup_hours, auto_backup_keep, auto_check_days):
    """Show or change settings."""
    cfg = load_config()
    if auto_backup_hours is not None:
        cfg["auto_backup_hours"] = auto_backup_hours
    if auto_backup_keep is not None:
        cfg["auto_backup_keep"] = auto_backup_keep
    if auto_check_days is not None:
        cfg["auto_check_days"] = auto_check_days
    if default_sources:
        cfg["default_sources"] = [s.strip() for s in default_sources.split(",") if s.strip()]
    if lang:
        cfg["lang"] = lang
    if nsfw is not None:
        cfg["show_nsfw"] = nsfw
    if port is not None:
        cfg["reader_port"] = port
    if any(v is not None for v in (default_sources, lang, nsfw, port, auto_backup_hours, auto_backup_keep, auto_check_days)):
        save_config(cfg)
    for k, v in cfg.items():
        console.print(f"[cyan]{k}[/] = {v}")
    console.print(f"[dim]{config_dir() / 'config.json'}[/]")


from . import cli_premium  # noqa: E402,F401  registers library/updates/track/backup commands


def run():
    try:
        main()
    except KeyboardInterrupt:
        console.print("\n[dim]Bye.[/]")
        sys.exit(130)


if __name__ == "__main__":
    run()
