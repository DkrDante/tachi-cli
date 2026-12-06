"""The weekly check `manhwa` starts on its own: refresh the source list from keiyoushi
(new sites, sites that moved domain), then run `tachi doctor` on every English source.

It runs in a background process so `manhwa` opens the app straight away. The running server
picks up the new source list by itself (see sources.all_sources). Results are saved in
<data>/doctor.json and summed up in <data>/maintenance.json."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from .config import data_dir, load_config, read_json, write_json

DAY = 86400
STALE_LOCK = 3 * 3600  # a check that has "run" this long died without cleaning up


def _state_path() -> Path:
    return data_dir() / "maintenance.json"


def _lock_path() -> Path:
    return data_dir() / "maintenance.lock"


def log_path() -> Path:
    return data_dir() / "maintenance.log"


def state() -> dict:
    return read_json(_state_path(), {})


def interval_days() -> int:
    return int(load_config().get("auto_check_days", 7) or 0)


def running() -> bool:
    lock = _lock_path()
    try:
        pid, started = lock.read_text().split()
        if time.time() - float(started) > STALE_LOCK:
            return False
        os.kill(int(pid), 0)  # raises if that process is gone
        return True
    except (OSError, ValueError):
        return False


def due(now: float | None = None) -> bool:
    days = interval_days()
    if days <= 0 or running():
        return False
    return (now or time.time()) - state().get("last", 0) >= days * DAY


def start_background() -> bool:
    """Start the check in its own process (it outlives this command). False if one is already going."""
    if running():
        return False
    data_dir().mkdir(parents=True, exist_ok=True)
    log = open(log_path(), "ab", buffering=0)
    proc = subprocess.Popen([sys.executable, "-c", "from tachi.maintenance import main; main()"],
                            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                            start_new_session=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    _lock_path().write_text(f"{proc.pid} {time.time()}")
    return True


def refresh_sources() -> tuple[int | None, str]:
    """Rebuild the source list from keiyoushi. Written next to the old one and swapped in whole,
    so a server reading it never sees half a file."""
    if not shutil.which("git"):
        return None, "skipped: git isn't installed"
    from .gen_sources import update
    out = data_dir() / "sources.json"
    tmp = out.with_suffix(".json.new")
    try:
        n = update(tmp)
    except Exception as e:  # noqa: BLE001 - keep the old list and still check the sources
        tmp.unlink(missing_ok=True)
        return None, f"failed: {e}"
    os.replace(tmp, out)
    return n, "updated"


def run(log=print) -> dict:
    t0 = time.time()
    log(f"--- weekly check started {time.strftime('%Y-%m-%d %H:%M:%S')} ---")
    n, how = refresh_sources()
    log(f"source list: {how}" + (f" ({n} sources)" if n else ""))

    from . import sources
    from .doctor import run as check_sources
    cfg = load_config()
    lang = cfg.get("lang") or "en"
    srcs = [s for s in sources.all_sources().values() if s.lang.lower() == lang.lower() and (cfg.get("show_nsfw", True) or not s.nsfw)]  # the sources you can see
    log(f"checking {len(srcs)} sources ({lang})...")
    results = check_sources(srcs, workers=12)
    ok = sum(r.ok for r in results)
    write_json(data_dir() / "doctor.json", {"checked": int(time.time()), "ok": ok, "total": len(results),
                                            "results": [r.as_dict() for r in results]})
    summary = {"last": int(time.time()), "sources": how, "source_count": n, "ok": ok, "total": len(results),
               "seconds": int(time.time() - t0), "shown": False}
    write_json(_state_path(), summary)
    for r in results:
        if not r.ok:
            log(f"  fail  {r.source:<28} at {r.step}: {r.error}")
    log(f"{ok} of {len(results)} sources work end to end ({summary['seconds']}s)")
    return summary


def summary_line(s: dict) -> str:
    if not s.get("last"):
        return ""
    when = time.strftime("%d %b", time.localtime(s["last"]))
    src = " Source list refreshed." if s.get("sources") == "updated" else ""
    return f"Weekly check ({when}): {s.get('ok', 0)} of {s.get('total', 0)} sources work.{src}"


def take_unseen_summary() -> str:
    """The summary of a check that finished since `manhwa` last ran, once."""
    s = state()
    if not s.get("last") or s.get("shown", True):
        return ""
    s["shown"] = True
    write_json(_state_path(), s)
    return summary_line(s)


def main() -> None:
    try:
        run()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        # don't retry every time manhwa runs: wait a day, then try again
        s = state()
        s["last"] = int(time.time()) - max(0, interval_days() - 1) * DAY
        write_json(_state_path(), s)
    finally:
        _lock_path().unlink(missing_ok=True)


if __name__ == "__main__":
    main()
