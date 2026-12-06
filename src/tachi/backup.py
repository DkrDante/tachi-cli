"""Backup / restore of library, history and settings, plus rotating automatic backups
(Tachimanga Premium's "Automatically backup")."""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

from .config import config_dir, data_dir, load_config

FORMAT = "tachi-backup/1"


def _files(include_tokens: bool) -> dict[str, Path]:
    files = {
        "config.json": config_dir() / "config.json",
        "library.json": data_dir() / "library.json",
        "history.json": data_dir() / "history.json",
        "bookmarks.json": data_dir() / "bookmarks.json",
    }
    if include_tokens:
        files["trackers.json"] = config_dir() / "trackers.json"
    return files


def backups_dir() -> Path:
    return data_dir() / "backups"


def create(dest: Path | None = None, include_tokens: bool = False, auto: bool = False) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if dest is None:
        dest = backups_dir() / f"tachi-{'auto' if auto else 'manual'}-{stamp}.zip"
    elif dest.is_dir():
        dest = dest / f"tachi-{stamp}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    included = []
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in _files(include_tokens).items():
            if path.exists():
                z.write(path, name)
                included.append(name)
        z.writestr("manifest.json", json.dumps({"format": FORMAT, "created": int(time.time()), "files": included}))
    if include_tokens:
        dest.chmod(0o600)
    return dest


def restore(src: Path, merge: bool = True) -> list[str]:
    """Restore a backup. merge=True unions library/history with what's already here."""
    with zipfile.ZipFile(src) as z:
        manifest = json.loads(z.read("manifest.json"))
        if manifest.get("format") != FORMAT:
            raise ValueError(f"Not a tachi backup ({manifest.get('format')})")
        restored = []
        targets = _files(include_tokens=True)
        for name in manifest["files"]:
            incoming = json.loads(z.read(name))
            path = targets[name]
            if merge and path.exists() and name in ("library.json", "history.json"):
                current = json.loads(path.read_text())
                key = "url" if name == "library.json" else "manga_url"
                seen = {e[key] for e in current}
                incoming = current + [e for e in incoming if e[key] not in seen]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(incoming, indent=2, ensure_ascii=False))
            if name == "trackers.json":
                path.chmod(0o600)
            restored.append(name)
    return restored


def list_backups() -> list[Path]:
    return sorted(backups_dir().glob("tachi-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)


def maybe_auto_backup() -> Path | None:
    """Called on every CLI start; cheap unless a backup is due."""
    cfg = load_config()
    hours = cfg.get("auto_backup_hours", 24)
    if not hours or not (data_dir() / "library.json").exists():
        return None
    autos = sorted(backups_dir().glob("tachi-auto-*.zip"), key=lambda p: p.stat().st_mtime)
    if autos and time.time() - autos[-1].stat().st_mtime < hours * 3600:
        return None
    path = create(auto=True)
    keep = max(1, int(cfg.get("auto_backup_keep", 7)))
    for old in (autos + [path])[:-keep]:
        old.unlink(missing_ok=True)
    return path
