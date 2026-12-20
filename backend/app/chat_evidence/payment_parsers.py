"""Payment confirmations pasted into the group, one parser per known format.

Each entry of ``FORMATS`` is a channel name and a regex with named groups:
``amt`` (required), ``acct`` (wallet number, till or control number), and
any of ``ref``, ``name``, ``net``, ``fee``, ``comm``, ``ts``, ``verb``,
``tail``. Cashiers often trim the text by hand before posting (to hide the
balance), so the patterns accept cut words such as "umbukumbu No:" and a
missing "Mrejaa" amount; ``text_trimmed`` reports when that happened.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime

from .textnorm import norm_phone, squash, to_number, trucks_in

# Stops a lazy match from running into the next pasted confirmation.
_NOT_NEXT = (
    r"(?:(?!Umetuma|Umelipa|Zoezi la|Accepted\.|Confirmed\.|You have sent|You have paid|Control#|GEPG Payment"
    r"|Malipo yamekamilika).)"
)

FORMATS: list[tuple[str, re.Pattern[str]]] = [
    (
        "SELCOM",
        re.compile(
            # The ref and "Accepted." may be cut off by hand; web exports
            # wrap bold amounts in *…*; a line may break before "on".
            r"(?:(?P<ref>(?=[A-Z0-9]*\d)[A-Z0-9]{8,12})\s*)?(?:(?:Accepted|Confirmed)\.\s*)?"
            r"You have (?P<verb>sent|paid) TZS\s*\*?"
            r"(?P<amt>[\d,]+(?:\.\d+)?)\*? to (?P<name>.+?) - (?:(?P<net>[^()\n]+?) \()?"
            r"(?P<acct>\d[\dA-Z]{5,})\)?\s+on (?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\."
            r"(?P<tail>(?:(?!(?:[A-Z0-9]{8,12}\s*)?(?:(?:Accepted|Confirmed)\.\s*)?You have (?:sent|paid))[^\n]){0,220})",
            re.S,
        ),
    ),
    (
        "SELCOM-WALLET",
        re.compile(
            r"Zoezi la kuweka fedha kwa (?P<name>.+?), (?P<acct>\d+) limefanikiwa\. "
            r"Kiasi Tsh (?P<amt>[\d,]+)\.(?:\s*Mrejaa\s*T?s?h?\s*(?P<comm>[\d,]+)?\.?)?"
            + r"(?:"
            + _NOT_NEXT
            + r"*?\w*\s?No:\s*(?P<ref>\d{10,})\.?\s*(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d)?)?",
            re.S,
        ),
    ),
    (
        "MIXX",
        re.compile(
            r"Umetuma kikamilifu TSh (?P<amt>[\d,]+) kwenda kwa (?P<net>\w+) (?P<name>.+?)-"
            r"(?P<acct>\d{9,12})\. Jumla ya makato TSh (?P<fee>[\d,]+)"
            + _NOT_NEXT
            + r"*?[Nn]amba ya muamala: (?P<ref>\d+)\.(?:"
            + _NOT_NEXT
            + r"*?(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?",
            re.S,
        ),
    ),
    (
        "MIXX",
        re.compile(
            r"Umetuma TSh (?P<amt>[\d,]+) kwenda kwa mpokeaji wa (?P<net>\w+) (?P<name>.+?) - "
            r"(?P<acct>\d{9,12})\. Ada TSh (?P<fee>[\d,]+)\.(?:"
            + _NOT_NEXT
            + r"*?Muamala: (?P<ref>\d+)\.)?(?:\s*(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?",
            re.S,
        ),
    ),
    (
        "AGENT",
        re.compile(
            r"Umetuma TSh (?P<amt>[\d,]+) kwenda (?P<acct>\d{9,12}) (?P<name>.+?)(?:,|\s{2,}|\. )"
            + _NOT_NEXT
            + r"*?(?:ni (?P<comm>[\d\.,]+)\.\s*)?Maumala:\s*(?P<ref>[\w\.]+)",
            re.S,
        ),
    ),
    (
        "MIXX",
        re.compile(
            r"Umetuma TSh (?P<amt>[\d,]+) kwenda kwa (?P<acct>\d{9,12}) - (?P<name>.+?)\. "
            r"Jumla ya Makato TSh (?P<fee>[\d,]+)"
            + _NOT_NEXT
            + r"*?Kumbukumbu no\.?:\s*(?P<ref>\d+)",
            re.S,
        ),
    ),
    (
        "GEPG-BILL",
        re.compile(
            r"(?:GEPG Payment (?P<name>.+?) Payer .+?)?Control#\s*(?P<acct>\d{9,14})\s*"
            r"(?:Amount|Amt) TZS (?P<amt>[\d,]+)(?P<verb>)(?:"
            + _NOT_NEXT
            + r"*?(?:Receipt|Ref)\w*[#:]?\s*(?P<ref>[\w\-]+))?",
            re.S,
        ),
    ),
    (
        "MIXX",
        re.compile(
            r"Umetuma TSh (?P<amt>[\d,]+) kwenda (?P<acct>\d{9,12}),\s*(?P<name>[^.\n]+)\.\s*Ada"
            + _NOT_NEXT
            + r"*?\(Ada (?P<fee>[\d,\.]+)"
            + _NOT_NEXT
            + r"*?TID:\s*(?P<ref>[\w\.]+)",
            re.S,
        ),
    ),
    (
        "MIXX",
        re.compile(
            r"Umelipa TSh (?P<amt>[\d,]+(?:\.\d+)?) kwa (?P<acct>\d{9,12}) (?P<name>[^.\n]+?)\s*\.\s*"
            r"Makato TSh (?P<fee>[\d,]+(?:\.\d+)?)"
            + _NOT_NEXT
            + r"*?TID:\s*(?P<ref>[\w\.]+)",
            re.S,
        ),
    ),
    (
        "MIXX-BILL",
        re.compile(
            r"Malipo yamekamilika,? Kiasi TSh (?P<amt>[\d,]+) kwenda (?P<name>.+?)\. "
            r"Namba ya malipo: (?P<acct>\d{9,14})(?P<verb>)(?:"
            + _NOT_NEXT
            + r"*?(?:Kumbukumbu|[Mm]uamala|Risiti)[^:]*:\s*(?P<ref>[\w\.\-]+))?(?:"
            + _NOT_NEXT
            + r"*?(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?",
            re.S,
        ),
    ),
]

# Markers that each start one confirmation, to spot ones no format parsed.
_MARKERS = re.compile(
    r"(?:Accepted|Confirmed)\.\s*You have|You have (?:sent|paid) TZS|Zoezi la kuweka|Umetuma|Umelipa\b"
)
_GEPG_PAYEE = re.compile(r"([^\n]+)\n\s*Payer [^\n]*\n\s*$")
_ADA = re.compile(r"\bAda:?\s*(?:TSh\.?\s*)?([\d,]+(?:\.\d+)?)")

FAILED_RE = re.compile(r"umesitishwa|imeshindikana|haikufanikiwa|transaction failed", re.I)
LOOKS_LIKE_CONFIRMATION = re.compile(
    r"(Accepted|Confirmed)\.\s*You have|You have (?:sent|paid) TZS|Umetuma|Umelipa|limefanikiwa|[Mm]uamala|yamekamilika|"
    r"Control#|Kumbukumbu|TID:"
)

# Words of the provider texts; a fragment of one (e.g. "umbukumbu", "Transa")
# means the cashier cut part of the message before posting it.
_KNOWN_WORDS = (
    "Kumbukumbu", "Kamisheni", "Transaction", "Updated", "balance", "Mrejaa",
    "Salio", "Jipya", "Accepted", "Confirmed", "Charge", "limefanikiwa", "Makato",
)
_KNOWN_LOWER = {w.lower() for w in _KNOWN_WORDS}


def is_trimmed(text: str) -> bool:
    for token in re.findall(r"[A-Za-z]{3,}", text):
        low = token.lower()
        if low in _KNOWN_LOWER:
            continue
        for word in _KNOWN_LOWER:
            if (word.endswith(low) or word.startswith(low)) and len(low) < len(word):
                return True
    return False


@dataclass
class ParsedPayment:
    ref: str
    ref_missing: bool
    channel: str
    amount: float
    fee: float
    commission: float
    payee: str
    network: str
    acct: str
    phone: str | None
    control_no: str | None
    txn_time: datetime | None  # naive EAT, from the provider text
    selcom_seq: int | None
    selcom_seq_of: int | None
    tips_ref: str | None
    trucks_in_message: list[str] = field(default_factory=list)
    text_trimmed: bool = False
    start: int = 0
    end: int = 0


def _ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        if "-" in raw:
            return datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
        return datetime.strptime(raw, "%d/%m/%y %H:%M")
    except ValueError:
        return None


def extract_payments(body: str) -> list[ParsedPayment]:
    """Every confirmation found in one message (a message may hold several)."""
    found: list[ParsedPayment] = []
    spans: list[tuple[int, int]] = []
    for channel, rx in FORMATS:
        for match in rx.finditer(body or ""):
            if any(a <= match.start() < b for a, b in spans):
                continue
            spans.append((match.start(), match.end()))
            g = match.groupdict()
            tail = g.get("tail") or ""
            seq = re.search(r"Transaction (\d+) of (\d+)", tail)
            total_fee = re.search(r"Total charges TZS ([\d,\.]+)", tail)
            tips = re.search(r"TIPS reference (\w+(?:\.\w+)*)", tail)
            txn_time = _ts(g.get("ts"))
            acct = g["acct"]
            is_bill = g.get("verb") == "paid" or channel.endswith("BILL") or g.get("verb") == ""
            ref = (g.get("ref") or "").rstrip(".-") or None
            fee_raw = g.get("fee")
            if not fee_raw:
                ada = _ADA.search(match.group(0))
                fee_raw = ada.group(1) if ada else None
            ref_key = ""
            if ref is None:
                digest = hashlib.sha1(
                    f"{channel}|{g['amt']}|{acct}|{g.get('ts') or ''}".encode("utf-8")
                ).hexdigest()[:12]
                ref_key = f"NOREF-{digest}"
            before = body[: match.start()]
            found.append(
                ParsedPayment(
                    ref=ref or ref_key,
                    ref_missing=ref is None,
                    channel=channel + ("-BILL" if g.get("verb") == "paid" else ""),
                    amount=to_number(g["amt"]),
                    fee=to_number(fee_raw) if fee_raw else (
                        to_number(total_fee.group(1)) if total_fee else 0.0
                    ),
                    commission=to_number(g["comm"]) if g.get("comm") else 0.0,
                    payee=squash(g.get("name") or _gepg_payee(body, match.start()) or (
                        "GePG bill" if is_bill else ""
                    )),
                    network=squash(g.get("net") or ""),
                    acct=acct,
                    phone=norm_phone(acct),
                    control_no=acct if is_bill else None,
                    txn_time=txn_time,
                    selcom_seq=int(seq.group(1)) if seq else None,
                    selcom_seq_of=int(seq.group(2)) if seq else None,
                    tips_ref=tips.group(1) if tips else None,
                    trucks_in_message=trucks_in(before or body.split("\n", 1)[0]),
                    text_trimmed=is_trimmed(
                        body[match.start(): match.end()].replace(g.get("name") or "\0", " ")
                    ),
                    start=match.start(),
                    end=match.end(),
                )
            )
    found.sort(key=lambda p: p.start)
    return found


def _gepg_payee(body: str, start: int) -> str:
    m = _GEPG_PAYEE.search(body[max(0, start - 240): start])
    return m.group(1).strip() if m else ""


def missed_confirmations(body: str, parsed: list[ParsedPayment]) -> int:
    """How many confirmations in ``body`` no format could read (cut by hand)."""
    markers = _MARKERS.findall(body or "")
    readable = sum(1 for p in parsed if not p.channel.startswith("GEPG") and p.channel != "MIXX-BILL")
    return max(0, len(markers) - readable)


def is_failure_notice(body: str) -> bool:
    return bool(FAILED_RE.search(body or ""))


def looks_unparsed(body: str, parsed: list[ParsedPayment]) -> bool:
    """A confirmation-looking message that no format matched (for review)."""
    return not parsed and not is_failure_notice(body) and bool(LOOKS_LIKE_CONFIRMATION.search(body or ""))
