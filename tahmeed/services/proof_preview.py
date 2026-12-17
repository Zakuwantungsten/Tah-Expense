"""Quick look at WhatsApp exports before they are uploaded (upload dialog).

Only counts: which kind of export a file is, the days it covers, and how
many messages, replies and files fall in the chosen range. The server does
the real parsing; this never decides anything.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

_ANDROID_LINE = re.compile(
    r"^(\d{1,2})/(\d{1,2})/(\d{2,4}),\s+\d{1,2}:\d{2}(?:[\s ]?[APap][Mm])?\s+-\s"
)
_ATTACHED = re.compile(r"([^\s:][^:\n]*?\.[A-Za-z0-9]{2,5}) \(file attached\)")
_WEB_DAY = re.compile(r"^##\s+(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\s*$")
_WEB_MSG = re.compile(r"^\[\d{1,2}:\d{2}\]\s+\*\*")
_WEB_REPLY = re.compile(r"^>\s*_")
# "<date>, <time> - Name: text"; lines without "Name:" are system notices
# (group created, encryption notice) and carry old or export-time dates.
_ANDROID_SENDER = re.compile(r"\s-\s[^:]{1,80}:\s")
_MONTHS = {m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"], start=1)}
_MAX_TEXT = 64 * 1024 * 1024

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"}
SHEET_EXT = {".xlsx", ".xls", ".csv"}


@dataclass
class ExportPreview:
    kind: str  # "web" | "phone" | "unknown"
    filename: str
    first_day: date | None = None
    last_day: date | None = None
    messages_in_range: int = 0
    replies_in_range: int = 0
    files_total: int = 0
    files_in_range: list[str] = field(default_factory=list)
    error: str = ""

    def covers(self) -> str:
        if not self.first_day or not self.last_day:
            return ""
        a, b = self.first_day, self.last_day
        if a == b:
            return f"{a.day} {a:%b}"
        return f"{a.day} {a:%b}–{b.day} {b:%b}"

    def file_kinds(self) -> str:
        """``11 img · 1 pdf · 1 xlsx`` for the files in range."""
        img = sum(1 for n in self.files_in_range if Path(n).suffix.lower() in IMAGE_EXT)
        pdf = sum(1 for n in self.files_in_range if Path(n).suffix.lower() == ".pdf")
        xls = sum(1 for n in self.files_in_range if Path(n).suffix.lower() in SHEET_EXT)
        other = len(self.files_in_range) - img - pdf - xls
        parts = [f"{img} img"] if img else []
        if pdf:
            parts.append(f"{pdf} pdf")
        if xls:
            parts.append(f"{xls} xlsx")
        if other:
            parts.append(f"{other} other")
        return " · ".join(parts)


def _android_day(m: re.Match) -> date | None:
    month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 100:
        year += 2000
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _web_day(m: re.Match) -> date | None:
    month = _MONTHS.get(m.group(2).lower())
    try:
        return date(int(m.group(3)), month, int(m.group(1))) if month else None
    except ValueError:
        return None


def preview_android(text: str, media: set[str], start: date, end: date, name: str) -> ExportPreview:
    out = ExportPreview("phone", name, files_total=len(media))
    current: date | None = None
    for line in text.splitlines():
        m = _ANDROID_LINE.match(line)
        if m:
            current = _android_day(m)
            if current is None or not _ANDROID_SENDER.search(line, m.end() - 3):
                continue
            out.first_day = min(out.first_day or current, current)
            out.last_day = max(out.last_day or current, current)
            if start <= current <= end:
                out.messages_in_range += 1
        if current is not None and start <= current <= end:
            for f in _ATTACHED.findall(line):
                f = f.strip()
                if f in media and f not in out.files_in_range:
                    out.files_in_range.append(f)
    return out


def preview_web(text: str, start: date, end: date, name: str) -> ExportPreview:
    out = ExportPreview("web", name)
    current: date | None = None
    quoted = True  # one reply per message: the first quote line after a header
    for line in text.splitlines():
        m = _WEB_DAY.match(line)
        if m:
            current = _web_day(m)
            if current is not None:
                out.first_day = min(out.first_day or current, current)
                out.last_day = max(out.last_day or current, current)
            continue
        if current is None or not start <= current <= end:
            continue
        if _WEB_MSG.match(line):
            out.messages_in_range += 1
            quoted = False
        elif not quoted and _WEB_REPLY.match(line):
            out.replies_in_range += 1
            quoted = True
    return out


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8-sig", errors="replace")


def _chat_entry(infos: list[zipfile.ZipInfo]) -> zipfile.ZipInfo | None:
    """The phone export's chat text (same choice as the server)."""
    return next(
        (i for i in infos if i.filename.lower().endswith(".txt")
         and "whatsapp chat" in Path(i.filename).name.lower()),
        None,
    ) or next((i for i in infos if i.filename.lower().endswith(".txt")), None)


TRIM_MIN_BYTES = 2 * 1024 * 1024  # smaller zips go up as they are


def trim_phone_export(path: str | Path, start: date, end: date, out_path: str | Path,
                      *, lookback_days: int = 1) -> tuple[int, int] | None:
    """Copy of a phone export holding the whole chat text but only the files
    posted from ``start - lookback_days`` to ``end`` (what the server keeps).

    The phone zip covers weeks of the group; only the chosen days' files are
    stored, so the rest need not be uploaded. Returns ``(files kept, files in
    the original)``, or None when the zip is not worth trimming (small, not a
    phone export, or nothing would be left out).
    """
    p = Path(path)
    if p.stat().st_size < TRIM_MIN_BYTES or not zipfile.is_zipfile(p):
        return None
    with zipfile.ZipFile(p) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if any(Path(i.filename).name == "chat.md" for i in infos):
            return None  # a web export
        chat = _chat_entry(infos)
        if chat is None or chat.file_size > _MAX_TEXT:
            return None
        media = {Path(i.filename).name: i for i in infos if i is not chat}
        text = z.read(chat)
        lo = start - timedelta(days=max(0, lookback_days))
        keep = preview_android(_decode(text), set(media), lo, end, p.name).files_in_range
        if len(keep) >= len(media):
            return None
        with zipfile.ZipFile(out_path, "w") as out:
            out.writestr(chat.filename, text, compress_type=zipfile.ZIP_DEFLATED)
            for name in keep:
                info = media[name]
                out.writestr(info.filename, z.read(info), compress_type=zipfile.ZIP_STORED)
    return len(keep), len(media)


def export_ends(previews: list["ExportPreview"]) -> date | None:
    """The last day any usable export reaches."""
    days = [pv.last_day for pv in previews if pv.last_day and not pv.error and pv.kind != "unknown"]
    return max(days) if days else None


def preview_export(path: str | Path, start: date, end: date) -> ExportPreview:
    """What ``path`` is and what of it falls in ``start..end``."""
    p = Path(path)
    name = p.name
    try:
        if zipfile.is_zipfile(p):
            with zipfile.ZipFile(p) as z:
                infos = [i for i in z.infolist() if not i.is_dir()]
                md = next((i for i in infos if i.filename.lower().endswith(".md")), None)
                txt = _chat_entry(infos)
                if md is not None and md.file_size <= _MAX_TEXT:
                    return preview_web(_decode(z.read(md)), start, end, name)
                if txt is not None and txt.file_size <= _MAX_TEXT:
                    media = {Path(i.filename).name for i in infos if i is not txt}
                    return preview_android(_decode(z.read(txt)), media, start, end, name)
            return ExportPreview("unknown", name, error="No chat text in this zip")
        if p.stat().st_size > _MAX_TEXT:
            return ExportPreview("unknown", name, error="File too large for a chat text")
        text = _decode(p.read_bytes())
        if p.suffix.lower() == ".md" or "\n## " in text[:5000]:
            return preview_web(text, start, end, name)
        if p.suffix.lower() == ".txt":
            return preview_android(text, set(), start, end, name)
        return ExportPreview("unknown", name, error="Not a WhatsApp export")
    except (OSError, zipfile.BadZipFile) as exc:
        return ExportPreview("unknown", name, error=str(exc))


def range_label(start: date, end: date) -> str:
    if start == end:
        return f"{start.day} {start:%b}"
    return f"{start.day} {start:%b}–{end.day} {end:%b}"


def days_in(start: date, end: date) -> int:
    return (end - start).days + 1


__all__ = ["ExportPreview", "days_in", "export_ends", "preview_export", "range_label", "trim_phone_export"]
