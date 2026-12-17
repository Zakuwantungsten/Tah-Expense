"""Turn uploaded exports into one parsed batch (no database, no disk writes).

Accepted uploads, any mix:
* phone (Android) export: ``WhatsApp Chat with <group>.zip`` holding
  ``WhatsApp Chat with <group>.txt`` and the media files, or the bare ``.txt``;
* web export: a ``.zip`` holding ``chat.md`` (its ``chat.txt`` is ignored:
  it has no reply quotes), or the bare ``chat.md``.

Zips are never extracted: entries are read by name, only the chat text and
the files that messages inside the range point at, each under a size cap.
"""

from __future__ import annotations

import hashlib
import io
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath

from .bill_parser import ParsedBill, parse_bill
from .parse_chat import (
    ChatMessage,
    assign_keys,
    filter_range,
    merge_exports,
    parse_android,
    parse_web_md,
)
from .payment_parsers import (
    ParsedPayment,
    extract_payments,
    is_failure_notice,
    looks_unparsed,
    missed_confirmations,
)

MAX_RANGE_DAYS = 4
MAX_LOOKBACK_HOURS = 72
MAX_ZIP_ENTRIES = 50_000
MAX_CHAT_TEXT_BYTES = 64 * 1024 * 1024
MAX_MEDIA_BYTES = 200 * 1024 * 1024
MAX_MEDIA_TOTAL_BYTES = 2 * 1024 * 1024 * 1024


class IngestError(ValueError):
    def __init__(self, message: str, *, code: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class ExportSource:
    kind: str  # "android" | "web"
    filename: str
    size: int
    sha256: str
    text: str
    archive: zipfile.ZipFile | None = None
    media: dict[str, zipfile.ZipInfo] = field(default_factory=dict)
    messages: list[ChatMessage] = field(default_factory=list)

    def summary(self) -> dict:
        days = sorted({m.day for m in self.messages})
        return {
            "kind": self.kind,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "messages": len(self.messages),
            "replies": sum(1 for m in self.messages if getattr(m, "quote", None)),
            "media_in_zip": len(self.media),
            "first_day": days[0] if days else None,
            "last_day": days[-1] if days else None,
        }


@dataclass
class ParsedMessage:
    message: ChatMessage
    kind: str  # "payment" | "bill" | "failed" | "unparsed" | "text"
    in_range: bool
    payments: list[ParsedPayment] = field(default_factory=list)
    bill: ParsedBill | None = None
    # Confirmations seen but not readable (text cut by hand): review these.
    missed: int = 0


@dataclass
class ParsedBatch:
    range_from: str
    range_to: str
    lookback_hours: int
    sources: list[ExportSource]
    messages: list[ParsedMessage]
    warnings: list[str]

    def referenced_files(self) -> dict[str, list[str]]:
        """File name → keys of the messages that carry it."""
        out: dict[str, list[str]] = {}
        for pm in self.messages:
            for name in pm.message.files:
                out.setdefault(name, []).append(pm.message.msg_key)
        return out

    def media_entry(self, name: str) -> tuple[zipfile.ZipFile, zipfile.ZipInfo] | None:
        for src in self.sources:
            info = src.media.get(name)
            if info is not None and src.archive is not None:
                return src.archive, info
        return None

    def close(self) -> None:
        for src in self.sources:
            if src.archive is not None:
                src.archive.close()


def check_range(range_from: str, range_to: str, lookback_hours: int) -> tuple[date, date]:
    try:
        start = date.fromisoformat(range_from)
        end = date.fromisoformat(range_to)
    except (TypeError, ValueError):
        raise IngestError("Dates must be YYYY-MM-DD", code="invalid_range") from None
    if end < start:
        raise IngestError("'To' is before 'From'", code="invalid_range")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise IngestError(
            f"Range is {(end - start).days + 1} days; at most {MAX_RANGE_DAYS} are allowed",
            code="range_too_long",
        )
    if not 0 <= int(lookback_hours) <= MAX_LOOKBACK_HOURS:
        raise IngestError(
            f"Look-back must be 0 to {MAX_LOOKBACK_HOURS} hours", code="invalid_lookback"
        )
    return start, end


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8-sig", errors="replace")


def _read_entry(archive: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> bytes:
    if info.file_size > cap:
        raise IngestError(f"'{info.filename}' is too large", code="entry_too_large")
    with archive.open(info) as handle:
        data = handle.read(cap + 1)
    if len(data) > cap:  # header lied about the size
        raise IngestError(f"'{info.filename}' is too large", code="entry_too_large")
    return data


def _open_zip(filename: str, content: bytes) -> ExportSource:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile:
        raise IngestError(f"'{filename}' is not a readable zip", code="bad_zip") from None
    entries = [i for i in archive.infolist() if not i.is_dir()]
    if len(entries) > MAX_ZIP_ENTRIES:
        archive.close()
        raise IngestError(f"'{filename}' holds too many files", code="zip_too_many_files")
    by_name = {PurePosixPath(i.filename).name: i for i in entries}
    sha = hashlib.sha256(content).hexdigest()

    md = by_name.get("chat.md")
    if md is not None:
        text = _decode(_read_entry(archive, md, MAX_CHAT_TEXT_BYTES))
        archive.close()
        return ExportSource("web", filename, len(content), sha, text)

    chats = [i for n, i in by_name.items() if n.lower().endswith(".txt") and "whatsapp chat" in n.lower()]
    if not chats:
        chats = [i for n, i in by_name.items() if n.lower().endswith(".txt") and n != "chat.txt"]
    if len(chats) != 1:
        archive.close()
        raise IngestError(
            f"'{filename}' is not a WhatsApp export (no chat.md and no single chat .txt)",
            code="not_an_export",
        )
    chat = chats[0]
    text = _decode(_read_entry(archive, chat, MAX_CHAT_TEXT_BYTES))
    media = {n: i for n, i in by_name.items() if i is not chat}
    return ExportSource("android", filename, len(content), sha, text, archive, media)


def read_export(filename: str, content: bytes) -> ExportSource:
    """One uploaded file as an export, or ``IngestError``."""
    name = PurePosixPath(filename.replace("\\", "/")).name
    if not content:
        raise IngestError(f"'{name}' is empty", code="empty_file")
    sha = hashlib.sha256(content).hexdigest()
    if content[:4] == b"PK\x03\x04":
        return _open_zip(name, content)
    if len(content) > MAX_CHAT_TEXT_BYTES:
        raise IngestError(f"'{name}' is too large", code="entry_too_large")
    lower = name.lower()
    if lower.endswith(".md"):
        return ExportSource("web", name, len(content), sha, _decode(content))
    if lower.endswith(".txt"):
        return ExportSource("android", name, len(content), sha, _decode(content))
    raise IngestError(
        f"'{name}' is not a WhatsApp export (.zip, chat.md or chat .txt)",
        code="not_an_export",
    )


def classify(message: ChatMessage) -> tuple[str, list[ParsedPayment], ParsedBill | None]:
    if message.deleted or not message.body:
        return "text", [], None
    payments = extract_payments(message.body)
    if payments:
        return "payment", payments, None
    if is_failure_notice(message.body):
        return "failed", [], None
    if looks_unparsed(message.body, payments):
        return "unparsed", [], None
    bill = parse_bill(message.body)
    if bill is not None:
        return "bill", [], bill
    return "text", [], None


def build_batch(
    uploads: list[tuple[str, bytes]],
    *,
    range_from: str,
    range_to: str,
    lookback_hours: int = 24,
) -> ParsedBatch:
    """Parse the uploads and keep the messages of the range (+ look-back)."""
    start, end = check_range(range_from, range_to, lookback_hours)
    if not uploads:
        raise IngestError("Upload at least one export", code="no_exports")
    sources: list[ExportSource] = []
    try:
        for filename, content in uploads:
            sources.append(read_export(filename, content))
        for src in sources:
            src.messages = parse_android(src.text) if src.kind == "android" else parse_web_md(src.text)
            if not src.messages:
                raise IngestError(
                    f"No messages could be read from '{src.filename}'", code="empty_export"
                )
    except Exception:
        for src in sources:
            if src.archive is not None:
                src.archive.close()
        raise

    android = _union([s.messages for s in sources if s.kind == "android"])
    web = _union([s.messages for s in sources if s.kind == "web"])
    merged = merge_exports(android, web)
    assign_keys(merged)

    lookback_start = (
        datetime.combine(start, datetime.min.time()) - timedelta(hours=lookback_hours)
        if lookback_hours
        else None
    )
    kept = filter_range(
        merged, start.isoformat(), end.isoformat(), lookback_start=lookback_start
    )
    parsed: list[ParsedMessage] = []
    for m in kept:
        kind, payments, bill = classify(m)
        missed = missed_confirmations(m.body, payments) if kind in {"payment", "unparsed"} else 0
        if kind == "unparsed":
            missed = max(missed, 1)
        parsed.append(
            ParsedMessage(
                m, kind, start.isoformat() <= m.day <= end.isoformat(), payments, bill, missed
            )
        )

    warnings: list[str] = []
    for src in sources:
        info = src.summary()
        if info["first_day"] and info["first_day"] > start.isoformat():
            warnings.append(
                f"{src.kind} export starts on {info['first_day']}, after {start.isoformat()}"
            )
        if info["last_day"] and info["last_day"] < end.isoformat():
            warnings.append(
                f"{src.kind} export ends on {info['last_day']}, before {end.isoformat()}"
            )
    days_with = {pm.message.day for pm in parsed if pm.in_range}
    day = start
    while day <= end:
        if day.isoformat() not in days_with:
            warnings.append(f"No messages on {day.isoformat()}")
        day += timedelta(days=1)
    if not any(s.kind == "android" for s in sources):
        warnings.append("No phone export: images and files are not kept")
    if not any(s.kind == "web" for s in sources):
        warnings.append("No web export: reply links are not available")

    return ParsedBatch(
        range_from=start.isoformat(),
        range_to=end.isoformat(),
        lookback_hours=int(lookback_hours),
        sources=sources,
        messages=parsed,
        warnings=warnings,
    )


def _union(exports: list[list[ChatMessage]]) -> list[ChatMessage]:
    """Messages of overlapping exports of one kind, each kept once.

    A message repeated inside one export (same text twice in a minute) is
    kept as often as the export with the most copies has it.
    """
    if len(exports) == 1:
        return exports[0]
    kept: dict[tuple, int] = {}
    out: list[ChatMessage] = []
    for messages in exports:
        seen: dict[tuple, int] = {}
        for m in messages:
            key = (m.local_dt, m.sender, m.body, tuple(m.files))
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > kept.get(key, 0):
                kept[key] = seen[key]
                out.append(m)
    return sorted(out, key=lambda x: x.local_dt)
