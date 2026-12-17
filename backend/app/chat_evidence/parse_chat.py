"""Parse WhatsApp exports into one list of messages.

* Android export (``WhatsApp Chat with <group>.txt`` inside the ``.zip``):
  full history, attachment file names, but no reply links.
* Web export (``chat.md``): reply quotes (who answered which bill), but no
  media files.

``merge_exports`` lays the web quotes onto the Android messages so each
message has both. Either export alone also works.
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher

from .textnorm import clean, squash

_ANDROID_LINE = re.compile(
    r"^(\d{1,2})/(\d{1,2})/(\d{2,4}), (\d{1,2}):(\d{2})(?::\d{2})?\s*([AaPp][Mm])? - (.*)$"
)
_ATTACHED = re.compile(
    r"^(.+?\.(?:jpe?g|png|webp|gif|heic|pdf|xlsx?|csv|docx?|txt|mp4|3gp|opus|ogg|mp3|m4a|aac|vcf))"
    r" \(file attached\)$",
    re.I,
)
_EDITED = "<This message was edited>"
_DELETED = re.compile(r"^(This message was deleted|You deleted this message)\.?$")
_WEB_DAY = re.compile(r"^## (\d{1,2} [A-Za-z]+ \d{4})$")
_WEB_HEAD = re.compile(r"^\[(\d{1,2}):(\d{2})\] \*\*(.+?):\*\*\s?(.*)$")
_WEB_PREFIX = re.compile(r"^\[(Image|Document|Forwarded|Video|Audio|Sticker|GIF|Contact)\]\s*")


@dataclass
class ChatMessage:
    local_dt: datetime  # naive, East Africa Time (as written in the export)
    sender: str
    body: str
    files: list[str] = field(default_factory=list)
    media_omitted: bool = False
    edited: bool = False
    deleted: bool = False
    quote: dict | None = None  # {"sender": str, "body": str}
    sources: set[str] = field(default_factory=set)
    msg_key: str = ""

    @property
    def day(self) -> str:
        return self.local_dt.strftime("%Y-%m-%d")


def _year(raw: str) -> int:
    y = int(raw)
    return y + 2000 if y < 100 else y


def _android_date_order(lines: list[str]) -> str:
    """``mdy`` (US phones, as in our exports) or ``dmy``."""
    for line in lines:
        m = _ANDROID_LINE.match(line)
        if not m:
            continue
        if int(m.group(1)) > 12:
            return "dmy"
        if int(m.group(2)) > 12:
            return "mdy"
    return "mdy"


def parse_android(text: str) -> list[ChatMessage]:
    lines = clean(text).splitlines()
    order = _android_date_order(lines)
    messages: list[ChatMessage] = []
    current: dict | None = None

    def flush() -> None:
        if current is None:
            return
        files: list[str] = []
        body_lines: list[str] = []
        omitted = False
        for ln in current["lines"]:
            att = _ATTACHED.match(ln.strip())
            if att:
                files.append(att.group(1))
            elif ln.strip() == "<Media omitted>":
                omitted = True
            else:
                body_lines.append(ln)
        body = "\n".join(body_lines).strip()
        edited = _EDITED in body
        body = body.replace(_EDITED, "").strip()
        messages.append(
            ChatMessage(
                local_dt=current["dt"],
                sender=current["sender"],
                body=body,
                files=files,
                media_omitted=omitted,
                edited=edited,
                deleted=bool(_DELETED.match(body)),
                sources={"android"},
            )
        )

    for line in lines:
        m = _ANDROID_LINE.match(line)
        if m:
            flush()
            a, b, y, hh, mm, ampm, rest = m.groups()
            month, day = (int(a), int(b)) if order == "mdy" else (int(b), int(a))
            hour = int(hh)
            if ampm:
                hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
            try:
                dt = datetime(_year(y), month, day, hour, int(mm))
            except ValueError:
                current = None
                continue
            if ": " not in rest:  # system line (joined, created group, ...)
                current = None
                continue
            sender, body = rest.split(": ", 1)
            current = {"dt": dt, "sender": sender.strip(), "lines": [body]}
        elif current is not None:
            current["lines"].append(line)
    flush()
    return messages


def parse_web_md(text: str) -> list[ChatMessage]:
    day: datetime | None = None
    raw: list[dict] = []
    for line in clean(text).splitlines():
        d = _WEB_DAY.match(line)
        if d:
            day = datetime.strptime(d.group(1), "%d %B %Y")
            continue
        h = _WEB_HEAD.match(line)
        if h and day is not None:
            raw.append(
                {
                    "dt": day.replace(hour=int(h.group(1)), minute=int(h.group(2))),
                    "sender": h.group(3).strip(),
                    "lines": [h.group(4)],
                }
            )
            continue
        if raw and line != "---":
            raw[-1]["lines"].append(line)

    out: list[ChatMessage] = []
    for item in raw:
        text_ = "\n".join(item["lines"]).strip()
        quote = None
        if text_.startswith("> _"):
            quoted, rest, inside = [], [], True
            for ln in text_.splitlines():
                if inside:
                    quoted.append(ln)
                    if ln.rstrip().endswith("_"):
                        inside = False
                else:
                    rest.append(ln)
            qt = "\n".join(quoted)[3:].rstrip()[:-1]
            q_sender, _, q_body = qt.partition(": ")
            kind = re.match(r"^(Image|Document|Video|Audio|Sticker|GIF): ?", q_body)
            q_body = q_body[kind.end():] if kind else q_body
            quote = {"sender": q_sender.strip(), "body": q_body.strip()}
            if kind:
                quote["kind"] = kind.group(1)  # a reply to a file: the view shows it
            text_ = "\n".join(rest).strip()
        files: list[str] = []
        while True:
            p = _WEB_PREFIX.match(text_)
            if not p:
                break
            text_ = text_[p.end():]
            if p.group(1) == "Document":
                first, _, remainder = text_.partition("\n")
                if re.search(r"\.\w{2,5}$", first.strip()):
                    files.append(first.strip())
                    text_ = remainder
        body = text_.strip()
        out.append(
            ChatMessage(
                local_dt=item["dt"],
                sender=item["sender"],
                body=body,
                files=files,
                edited=False,
                deleted=bool(re.match(r"^_?This message was deleted_?$", body)),
                quote=quote,
                sources={"web"},
            )
        )
    return out


def _norm(text: str) -> str:
    return squash(text).lower()


def _similar(a: str, b: str) -> float:
    a, b = _norm(a)[:160], _norm(b)[:160]
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return SequenceMatcher(None, a, b).ratio()


def merge_exports(android: list[ChatMessage], web: list[ChatMessage]) -> list[ChatMessage]:
    """Android messages enriched with web quotes, plus web-only messages."""
    if not android:
        return sorted(web, key=lambda m: m.local_dt)
    slots: dict[tuple, list[ChatMessage]] = defaultdict(list)
    for m in android:
        slots[(m.local_dt, m.sender)].append(m)
    taken: set[int] = set()
    extra: list[ChatMessage] = []
    for w in web:
        best, best_score = None, 0.0
        for cand in slots.get((w.local_dt, w.sender), []):
            if id(cand) in taken:
                continue
            score = _similar(w.body, cand.body)
            if score > best_score:
                best, best_score = cand, score
        if best is not None and best_score >= 0.8:
            taken.add(id(best))
            best.sources.add("web")
            if w.quote and not best.quote:
                best.quote = w.quote
            for f in w.files:
                if f not in best.files:
                    best.files.append(f)
        else:
            extra.append(w)
    return sorted([*android, *extra], key=lambda m: m.local_dt)


def assign_keys(messages: list[ChatMessage]) -> None:
    """Stable key per message: sender + minute + body + occurrence.

    The occurrence counter separates repeats in one minute (five images sent
    at 10:34) and is the same in both exports, so re-uploads match, and a
    web export uploaded before the phone export yields the same keys.
    """
    seen: dict[str, int] = defaultdict(int)
    for m in messages:
        # Letters and digits only: the two exports differ in bold/italic
        # marks, line breaks and the "[Image]" prefix, never in the words.
        words = re.sub(r"[^0-9a-z]+", "", m.body.lower())[:300]
        base = f"{m.sender}|{m.local_dt:%Y-%m-%d %H:%M}|{words}"
        n = seen[base]
        seen[base] += 1
        m.msg_key = hashlib.sha1(f"{base}#{n}".encode("utf-8")).hexdigest()


def filter_range(
    messages: list[ChatMessage], day_from: str, day_to: str, *, lookback_start: datetime | None
) -> list[ChatMessage]:
    """Messages on ``day_from..day_to`` plus those after ``lookback_start``."""
    out = []
    for m in messages:
        if day_from <= m.day <= day_to:
            out.append(m)
        elif lookback_start is not None and lookback_start <= m.local_dt and m.day < day_from:
            out.append(m)
    return out
