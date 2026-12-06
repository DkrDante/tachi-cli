"""Build tachi's source registry from a keiyoushi/extensions-source checkout.

Each extension has a build.gradle.kts naming its theme (shared template),
language and base URL. For the themes tachi implements in Python, simple
string overrides in the extension's Kotlin class (selectors, URL directories,
chapter loading mode) are carried over so the Python template behaves like
the real extension.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO = "https://github.com/keiyoushi/extensions-source.git"
SUPPORTED_THEMES = {"madara", "mangathemesia", "iken", "mangak"}

_GRADLE_FIELD = re.compile(r'^\s*(name|theme|lang|baseUrl)\s*=\s*"([^"]*)"', re.M)
_CONTENT_WARNING = re.compile(r"contentWarning\s*=\s*ContentWarning\.(\w+)")
_SOURCE_BLOCK = re.compile(r"source\s*\{(.*?)\}", re.S)
_VAL_OVERRIDE = re.compile(r'override val (\w+)(?:\s*:\s*\w+\??)?\s*(?:=|get\(\)\s*=)\s*"((?:[^"\\]|\\.)*)"\s*$', re.M)
_FUN_OVERRIDE = re.compile(r'override fun (\w+)\(\)(?:\s*:\s*String\??)?\s*=\s*"((?:[^"\\]|\\.)*)"\s*$', re.M)
_BOOL_OVERRIDE = re.compile(r"override val (\w+)(?:\s*:\s*Boolean)?\s*(?:=|get\(\)\s*=)\s*(true|false)\s*$", re.M)
_CHAPTER_MODE = re.compile(r"chapterMode\s*(?:=|get\(\)\s*=)\s*ChapterMode\.(\w+)")
_BASE_CLASS = re.compile(r":\s*(Madara\w*|MangaThemesia\w*)\(")


def _parse_gradle(text: str) -> list[dict]:
    """Return one entry per source declared in a build.gradle.kts."""
    top = text
    blocks = _SOURCE_BLOCK.findall(text)
    for b in blocks:
        top = top.replace(b, "")
    fields = dict(_GRADLE_FIELD.findall(top))
    cw = _CONTENT_WARNING.search(text)
    nsfw = bool(cw and cw.group(1) in {"NSFW", "MIXED"})
    out = []
    for block in blocks or [""]:
        sub = dict(_GRADLE_FIELD.findall(block))
        entry = {**fields, **sub}
        if entry.get("baseUrl"):
            entry["nsfw"] = nsfw
            out.append(entry)
    return out


def _parse_overrides(kotlin: str) -> dict:
    ov: dict = {}
    for name, value in _VAL_OVERRIDE.findall(kotlin):
        ov[name] = value.encode().decode("unicode_escape")
    for name, value in _FUN_OVERRIDE.findall(kotlin):
        ov[name] = value.encode().decode("unicode_escape")
    for name, value in _BOOL_OVERRIDE.findall(kotlin):
        ov[name] = value == "true"
    if m := _CHAPTER_MODE.search(kotlin):
        ov["chapterMode"] = m.group(1)
    if m := _BASE_CLASS.search(kotlin):
        ov["baseClass"] = m.group(1)
    return ov


def build_registry(checkout: Path) -> list[dict]:
    sources = []
    for gradle in sorted(checkout.glob("src/*/*/build.gradle.kts")):
        ext_dir = gradle.parent
        for entry in _parse_gradle(gradle.read_text()):
            theme = entry.get("theme")
            if theme not in SUPPORTED_THEMES:
                continue
            kotlin = "\n".join(p.read_text() for p in sorted(ext_dir.rglob("*.kt")))
            sources.append({
                "id": ext_dir.name if len(_parse_gradle(gradle.read_text())) == 1
                      else f"{ext_dir.name}-{entry.get('lang', ext_dir.parent.name)}",
                "name": entry.get("name", ext_dir.name),
                "lang": entry.get("lang", ext_dir.parent.name),
                "baseUrl": entry["baseUrl"].rstrip("/"),
                "theme": theme,
                "nsfw": entry["nsfw"],
                "overrides": _parse_overrides(kotlin),
            })
    return sources


def sparse_clone(dest: Path) -> Path:
    """Sparse-clone only the files the generator needs (a few MB)."""
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--sparse", REPO, str(dest)], check=True)
    subprocess.run(["git", "-C", str(dest), "sparse-checkout", "set", "--no-cone", "/src/*/*/build.gradle.kts"], check=True)
    dirs = []
    for gradle in dest.glob("src/*/*/build.gradle.kts"):
        if any(f'theme = "{t}"' in gradle.read_text() for t in SUPPORTED_THEMES):
            dirs.append("/" + str(gradle.parent.relative_to(dest)) + "/src/")
    subprocess.run(["git", "-C", str(dest), "sparse-checkout", "add", *dirs], check=True)
    return dest


def update(out: Path, checkout: Path | None = None) -> int:
    tmp = None
    if checkout is None:
        if not shutil.which("git"):
            raise RuntimeError("git is required to update the source list")
        tmp = Path(tempfile.mkdtemp(prefix="tachi-kei-"))
        checkout = sparse_clone(tmp / "src")
    try:
        registry = build_registry(checkout)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(registry, indent=1, ensure_ascii=False))
        return len(registry)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    import sys
    target = Path(__file__).parent / "data" / "sources.json"
    n = update(target, Path(sys.argv[1]) if len(sys.argv) > 1 else None)
    print(f"wrote {n} sources to {target}")
