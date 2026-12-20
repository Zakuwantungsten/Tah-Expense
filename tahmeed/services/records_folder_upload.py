"""Records "Upload" of whole folders — keeps the on-disk folder structure.

Pure logic (no Qt), so it is easy to test:

* :func:`scan_tree` reads a folder on disk into one :class:`ScanDir` per
  directory (the folder itself, every subfolder, empty ones included).
* :func:`plan_batches` turns the chosen directories + loose files into upload
  batches, each aimed at a folder path relative to the Records target.
* :class:`FolderResolver` finds or creates the matching Records custom folders
  (a folder that already exists with the same name is reused, never doubled).

Every file is uploaded as it is — duplicates included. Only Windows /
macOS housekeeping files (``Thumbs.db``, ``desktop.ini``, ``.DS_Store``) are
left out, since Explorer hides them and they are not documents.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Explorer-hidden housekeeping files — never documents.
SKIP_NAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})

# One upload request stays all-or-nothing; keep each one modest so a failure
# or Cancel only loses the batch in progress, not the whole tree.
BATCH_MAX_FILES = 300
BATCH_MAX_BYTES = 1024 * 1024 * 1024  # 1 GiB
# Parallel connections while sending a folder batch (a single Upload uses 8).
# Mostly small PDFs / JPGs: more requests in flight hide the per-request
# Cloudflare round trip.
FOLDER_UPLOAD_CONNECTIONS = 12

_SLUG_RE = re.compile(r"[^a-z0-9]+")


def clean_label(name: str) -> str:
    """Folder label exactly as the server stores it (whitespace collapsed)."""
    return " ".join((name or "").split())


def folder_slug(label: str) -> str:
    """Mirror of the server's ``record_slug`` — the key folders clash on."""
    text = _SLUG_RE.sub("-", (label or "").strip().lower()).strip("-")
    return text[:80] or "untitled"


@dataclass
class ScanDir:
    """One directory on disk: its path relative to the picked folder."""

    rel: tuple[str, ...]
    files: list[str] = field(default_factory=list)
    size: int = 0
    has_subdirs: bool = False


@dataclass
class ScanResult:
    root: Path
    dirs: list[ScanDir]

    @property
    def name(self) -> str:
        return self.root.name or str(self.root)

    @property
    def file_count(self) -> int:
        return sum(len(d.files) for d in self.dirs)

    @property
    def size(self) -> int:
        return sum(d.size for d in self.dirs)


def skip_file(name: str) -> bool:
    low = name.lower()
    return low in SKIP_NAMES or low.startswith("~$")


def scan_tree(root: str | Path) -> ScanResult:
    """Walk *root*: parents before children, names sorted like Explorer."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"Not a folder: {root}")
    dirs: list[ScanDir] = []

    def _walk(path: Path, rel: tuple[str, ...]) -> None:
        entry_dir = ScanDir(rel=rel)
        dirs.append(entry_dir)
        subdirs: list[tuple[str, Path]] = []
        files: list[tuple[str, str, int]] = []
        try:
            with os.scandir(path) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            subdirs.append((entry.name, Path(entry.path)))
                        elif entry.is_file(follow_symlinks=False):
                            if skip_file(entry.name):
                                continue
                            files.append(
                                (entry.name, entry.path, entry.stat().st_size)
                            )
                    except OSError:
                        continue
        except OSError:
            return
        files.sort(key=lambda t: t[0].casefold())
        entry_dir.files = [p for _n, p, _s in files]
        entry_dir.size = sum(s for _n, _p, s in files)
        entry_dir.has_subdirs = bool(subdirs)
        for name, sub in sorted(subdirs, key=lambda t: t[0].casefold()):
            _walk(sub, rel + (name,))

    _walk(base, ())
    return ScanResult(root=base, dirs=dirs)


@dataclass
class UploadBatch:
    """Files bound for one Records folder, given relative to the target."""

    rel: tuple[str, ...]
    paths: list[str]
    size: int


@dataclass
class UploadPlan:
    folders: list[tuple[str, ...]]  # every folder to make, parents first
    batches: list[UploadBatch]

    @property
    def file_count(self) -> int:
        return sum(len(b.paths) for b in self.batches)

    @property
    def size(self) -> int:
        return sum(b.size for b in self.batches)


def _chunks(paths: list[str], sizes: list[int]) -> Iterable[tuple[list[str], int]]:
    cur: list[str] = []
    cur_size = 0
    for p, s in zip(paths, sizes):
        if cur and (len(cur) >= BATCH_MAX_FILES or cur_size + s > BATCH_MAX_BYTES):
            yield cur, cur_size
            cur, cur_size = [], 0
        cur.append(p)
        cur_size += s
    if cur:
        yield cur, cur_size


def _size_of(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def plan_batches(
    picks: list[tuple[tuple[str, ...], list[str], bool]],
    loose_files: list[str] = (),
) -> UploadPlan:
    """Build the plan.

    *picks* holds ``(rel_folder, files, make_folder)`` per chosen directory,
    ``rel_folder`` already relative to the Records target (so it includes the
    picked folder's own name when that is kept). ``make_folder`` creates the
    folder even with no files (empty folders keep the structure).
    *loose_files* go straight into the target folder.
    """
    folders: list[tuple[str, ...]] = []
    seen: set[tuple[str, ...]] = set()

    def _want(rel: tuple[str, ...]) -> None:
        for i in range(1, len(rel) + 1):
            part = rel[:i]
            if part not in seen:
                seen.add(part)
                folders.append(part)

    batches: list[UploadBatch] = []
    if loose_files:
        files = list(loose_files)
        for chunk, size in _chunks(files, [_size_of(p) for p in files]):
            batches.append(UploadBatch(rel=(), paths=chunk, size=size))
    for rel, files, make in picks:
        rel = tuple(clean_label(p) for p in rel)
        if files or make:
            _want(rel)
        if files:
            for chunk, size in _chunks(list(files), [_size_of(p) for p in files]):
                batches.append(UploadBatch(rel=rel, paths=chunk, size=size))
    return UploadPlan(folders=folders, batches=batches)


def is_exists_error(exc: BaseException) -> bool:
    return "already exists" in str(exc).casefold()


class FolderResolver:
    """Find-or-create Records custom folders by path under a target folder.

    Matching is by the server's slug, so ``Delivery Notes`` reuses an existing
    ``delivery notes`` folder instead of failing on the duplicate-name check.
    """

    def __init__(
        self,
        folders: list[dict[str, Any]],
        *,
        create: Callable[[str, str | None], Awaitable[dict[str, Any]]],
        relist: Callable[[], Awaitable[list[dict[str, Any]]]],
    ) -> None:
        self._create = create
        self._relist = relist
        self._index: dict[tuple[str, str], str] = {}
        self._made: dict[tuple[str | None, tuple[str, ...]], str] = {}
        self.created = 0
        self._load(folders)

    def _load(self, folders: list[dict[str, Any]]) -> None:
        self._index.clear()
        for row in folders:
            fid = str(row.get("id") or "").strip()
            if not fid:
                continue
            slug = str(row.get("slug") or "") or folder_slug(str(row.get("label") or ""))
            self._index[(str(row.get("parent_id") or ""), slug)] = fid

    async def _child(self, parent_id: str | None, label: str) -> str:
        key = (str(parent_id or ""), folder_slug(label))
        found = self._index.get(key)
        if found:
            return found
        try:
            made = await self._create(label, parent_id or None)
        except Exception as exc:
            if not is_exists_error(exc):
                raise
            # Made meanwhile (another user / a slug clash): look it up again.
            self._load(await self._relist())
            found = self._index.get(key)
            if not found:
                raise
            return found
        fid = str(made.get("id") or "")
        self._index[key] = fid
        self.created += 1
        return fid

    async def ensure(self, target_id: str | None, rel: tuple[str, ...]) -> str | None:
        """Folder id for *rel* under *target_id* (``None`` target = top level)."""
        if not rel:
            return target_id
        cache_key = (target_id, rel)
        if cache_key in self._made:
            return self._made[cache_key]
        parent = await self.ensure(target_id, rel[:-1])
        fid = await self._child(parent, rel[-1])
        self._made[cache_key] = fid
        return fid
