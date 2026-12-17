"""Search over the kept chat proof (Phase 6, D4).

Every message and file gets ``search_keys``: the things people search for
by exact value, normalised so the way they are typed does not matter —
transaction refs, control numbers and other long codes, truck plates
without spaces (``T219 ELV`` → ``T219ELV``) and phones as their 9 national
digits. Words (payees, places, descriptions) go through a text index on
message bodies and on file names and scan text.

Keys are filled lazily: anything stored or scanned since the last search
(``search_v`` missing or older) is keyed at the start of the next search.
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from pymongo import ASCENDING, TEXT, IndexModel, UpdateOne

from .bill_parser import PHONE_RE
from .textnorm import norm_phone, trucks_in

SEARCH_V = 1
_BATCH = 1000
_CODE = re.compile(r"[A-Z0-9]{6,}")
_WORD = re.compile(r"[A-Za-z]{3,}")


def keys_for(*texts: str | None) -> list[str]:
    """The exact-value keys of some text (refs, codes, plates, phones)."""
    keys: set[str] = set()
    for text in texts:
        if not text:
            continue
        up = str(text).upper()
        keys.update(trucks_in(up))
        for m in PHONE_RE.findall(up):
            phone = norm_phone(m)
            if phone:
                keys.add(phone)
        for tok in _CODE.findall(up):
            if any(c.isdigit() for c in tok):
                keys.add(tok)
    return sorted(keys)


def query_keys(q: str) -> list[str]:
    """Keys of what was typed: the keys inside it, and the whole of it
    squashed (``T 219 ELV``, ``0712 996 054``, ``121515L771``)."""
    q = (q or "").strip()
    keys = set(keys_for(q))
    squashed = re.sub(r"[\s\-+]", "", q).upper()
    if len(squashed) >= 4 and squashed.isalnum() and any(c.isdigit() for c in squashed):
        keys.add(squashed)
    phone = norm_phone(q)
    if phone:
        keys.add(phone)
    return sorted(keys)


def _file_texts(doc: dict[str, Any]) -> list[str]:
    scan = doc.get("scan") or {}
    found = [str(f.get("value") or "") for f in scan.get("found") or []]
    return [doc.get("name") or "", *(doc.get("names") or []), scan.get("text") or "",
            *(scan.get("trucks") or []), *(scan.get("control_nos") or []), *found]


async def ensure_search_indexes(db: Any) -> None:
    await db.chat_messages.create_indexes([
        IndexModel([("search_keys", ASCENDING)], name="search_keys"),
        IndexModel([("search_v", ASCENDING)], name="search_v"),
        IndexModel([("body", TEXT)], name="body_text", default_language="none"),
    ])
    await db.chat_files.create_indexes([
        IndexModel([("search_keys", ASCENDING)], name="search_keys"),
        IndexModel([("search_v", ASCENDING)], name="search_v"),
        IndexModel([("name", TEXT), ("scan.text", TEXT)], name="file_text", default_language="none"),
    ])


_STALE = {"$or": [{"search_v": None}, {"search_v": {"$lt": SEARCH_V}}]}


async def refresh_keys(db: Any) -> int:
    """Key every message and file stored or scanned since the last search."""
    done = 0
    for coll, fields, texts in (
        (db.chat_messages, {"body": 1, "quote": 1}, lambda d: [d.get("body"), (d.get("quote") or {}).get("body")]),
        (db.chat_files, {"name": 1, "names": 1, "scan": 1}, _file_texts),
    ):
        while True:
            docs = [d async for d in coll.find(_STALE, fields).limit(_BATCH)]
            if not docs:
                break
            await coll.bulk_write([
                UpdateOne({"_id": d["_id"]}, {"$set": {"search_keys": keys_for(*texts(d)), "search_v": SEARCH_V}})
                for d in docs
            ], ordered=False)
            done += len(docs)
            if len(docs) < _BATCH:
                break
    return done


def _key_filter(keys: list[str]) -> dict[str, Any] | None:
    if not keys:
        return None
    ors: list[dict[str, Any]] = [{"search_keys": {"$in": keys}}]
    # a typed part of a ref / control number finds the whole (index prefix scan)
    ors += [{"search_keys": {"$regex": "^" + re.escape(k)}} for k in keys if len(k) >= 5]
    return {"$or": ors}


def words_of(q: str) -> list[str]:
    return [w for w in _WORD.findall(q or "") if not any(c.isdigit() for c in w)]


async def find_messages(db: Any, q: str, *, limit: int) -> list[dict[str, Any]]:
    out: dict[Any, dict[str, Any]] = {}
    flt = _key_filter(query_keys(q))
    proj = {"day": 1, "local_time": 1, "ts": 1, "sender": 1, "body": 1}
    if flt:
        async for m in db.chat_messages.find(flt, proj).sort([("ts", -1)]).limit(limit):
            out[m["_id"]] = m
    words = words_of(q)
    if words and len(out) < limit:
        phrase = " ".join(f'"{w}"' for w in words)  # every word must be there
        async for m in db.chat_messages.find({"$text": {"$search": phrase}}, proj).sort(
                [("ts", -1)]).limit(limit - len(out)):
            out.setdefault(m["_id"], m)
    return sorted(out.values(), key=lambda m: m.get("ts") or 0, reverse=True)


async def find_files(db: Any, q: str, *, limit: int) -> list[dict[str, Any]]:
    out: dict[Any, dict[str, Any]] = {}
    flt = _key_filter(query_keys(q))
    proj = {"sha256": 1, "name": 1, "day": 1, "message_ids": 1, "content_type": 1, "stored": 1,
            "scan.text": 1}
    if flt:
        async for f in db.chat_files.find(flt, proj).sort([("day", -1)]).limit(limit):
            out[f["_id"]] = f
    words = words_of(q)
    if words and len(out) < limit:
        phrase = " ".join(f'"{w}"' for w in words)
        async for f in db.chat_files.find({"$text": {"$search": phrase}}, proj).sort(
                [("day", -1)]).limit(limit - len(out)):
            out.setdefault(f["_id"], f)
    return sorted(out.values(), key=lambda f: f.get("day") or "", reverse=True)


def snippet(text: str | None, q: str, width: int = 70) -> str:
    """The part of ``text`` around what was searched (spaces in it ignored)."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if not text:
        return ""
    needles = [q.strip(), *query_keys(q), *words_of(q)]
    low = text.upper()
    at = -1
    for n in needles:
        n = n.upper()
        if not n:
            continue
        at = low.find(n)
        if at < 0 and len(n) >= 5:
            # "T219ELV" typed, "T219 ELV" written: match ignoring spaces
            pattern = r"\s?".join(re.escape(c) for c in n)
            m = re.search(pattern, low)
            at = m.start() if m else -1
        if at >= 0:
            break
    if at < 0:
        return text[: width * 2] + ("…" if len(text) > width * 2 else "")
    lo = max(0, at - width)
    hi = min(len(text), at + width)
    return ("…" if lo else "") + text[lo:hi] + ("…" if hi < len(text) else "")


def unique(seq: Iterable[Any]) -> list[Any]:
    seen: set[Any] = set()
    out = []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


__all__ = ["SEARCH_V", "ensure_search_indexes", "find_files", "find_messages", "keys_for",
           "query_keys", "refresh_keys", "snippet", "unique", "words_of"]
