"""Real file names for downloads (no ``<id>_`` storage prefix)."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath

# The server stores files as "<uuid hex>_<original>" so names never clash on
# disk. Downloads should give people back "<original>".
_STORED_ID_PREFIX = re.compile(r"^[0-9a-fA-F]{24,32}_(?=.)")
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def display_name(name: str) -> str:
    base = PurePosixPath(str(name or "").replace("\\", "/")).name
    base = _STORED_ID_PREFIX.sub("", base, count=1) or base
    base = _UNSAFE.sub("_", base).strip(" .")
    return base[:150] or "file"


def unique_name(name: str, used: set[str]) -> str:
    """``name`` or Windows-style ``stem (2).ext`` (case-insensitive)."""
    path = PurePosixPath(name)
    parent = "" if str(path.parent) in ("", ".") else f"{path.parent}/"
    candidate = name
    n = 2
    while candidate.lower() in used:
        candidate = f"{parent}{path.stem} ({n}){path.suffix}"
        n += 1
    used.add(candidate.lower())
    return candidate


def free_path(folder: Path, name: str, used: set[str]) -> Path:
    """A path in *folder* that neither exists on disk nor is reserved."""
    taken = {p.name.lower() for p in folder.iterdir()} if folder.is_dir() else set()
    taken |= used
    chosen = unique_name(name, taken)
    used.add(chosen.lower())
    return folder / chosen
