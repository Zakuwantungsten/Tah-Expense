"""Helpers for batch duplicate review during register save."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Collection, Dict, List, Literal, Optional, Sequence, Set, Tuple

from tahmeed.models.transaction import Transaction

# Soft-dup identity: same fields the DB check uses (truck, amount, item, description).
SoftDupKey = Tuple[str, float, str, str]

DupSourceKind = Literal["db", "table"]
DupSourceFilter = Literal["all", "db", "table"]

# Blank truck / item / description facet keys shown in the review dialog.
NO_TRUCK_LABEL = "No truck"
EMPTY_ITEM_LABEL = "(no item)"
EMPTY_DESC_LABEL = "(no description)"


@dataclass
class DuplicateReviewItem:
    """One new register row that matched an existing transaction."""

    row: int
    row_display: int
    description: str
    truck_number: str
    item: str
    amount: float
    amount_label: str
    existing: Transaction
    date_label: str = ""
    # Cream-row badge in the dialog — "Existing" (DB) or "Same table".
    existing_label: str = "Existing"
    # True when the pair matched on a description *variant* ("SEAL" vs
    # "E-SEAL"), not the exact same text.
    similar: bool = False


def dup_source_kind(item: DuplicateReviewItem) -> DupSourceKind:
    """Classify a review pair as a DB hit or a same-table twin."""
    if (item.existing_label or "").strip().casefold() == "same table":
        return "table"
    return "db"


def truck_facet_label(truck_number: str | None) -> str:
    text = (truck_number or "").strip()
    return text or NO_TRUCK_LABEL


def item_facet_label(item: str | None) -> str:
    text = (item or "").strip()
    if not text or text == "—":
        return EMPTY_ITEM_LABEL
    return text


def description_facet_label(description: str | None) -> str:
    text = (description or "").strip()
    if not text or text == "—":
        return EMPTY_DESC_LABEL
    return text


def group_counts(
    items: Sequence[DuplicateReviewItem],
) -> Dict[str, Counter]:
    """Counters for source / truck / item / description facets."""
    source = Counter()
    trucks = Counter()
    items_c = Counter()
    descs = Counter()
    for item in items:
        kind = dup_source_kind(item)
        source[kind] += 1
        trucks[truck_facet_label(item.truck_number)] += 1
        items_c[item_facet_label(item.item)] += 1
        descs[description_facet_label(item.description)] += 1
    return {
        "source": source,
        "truck": trucks,
        "item": items_c,
        "description": descs,
    }


def filter_duplicate_items(
    items: Sequence[DuplicateReviewItem],
    *,
    source: DupSourceFilter = "all",
    truck: str | None = None,
    item: "str | Collection[str] | None" = None,
    description: "str | Collection[str] | None" = None,
) -> List[DuplicateReviewItem]:
    """Filter review pairs by source kind and truck/item/description facets.

    *item* / *description* take one facet label or several (any match);
    ``None`` or an empty collection means no filter.
    """
    items_want = _facet_set(item)
    descs_want = _facet_set(description)
    out: List[DuplicateReviewItem] = []
    for entry in items:
        if source != "all" and dup_source_kind(entry) != source:
            continue
        if truck is not None and truck_facet_label(entry.truck_number) != truck:
            continue
        if items_want and item_facet_label(entry.item) not in items_want:
            continue
        if (
            descs_want
            and description_facet_label(entry.description) not in descs_want
        ):
            continue
        out.append(entry)
    return out


def _facet_set(value: "str | Collection[str] | None") -> frozenset:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset({value})
    return frozenset(str(v) for v in value)


LookbackOverrideKind = Literal["item", "description"]
LookbackOverrides = Dict[str, Dict[str, int]]


@dataclass(frozen=True)
class DuplicateScope:
    """Custom review focus: only duplicates whose item / description is picked.

    ``labels`` are casefolded facet labels (see ``item_facet_label``).
    """

    kind: LookbackOverrideKind
    labels: frozenset

    def matches(self, entry: DuplicateReviewItem) -> bool:
        if self.kind == "description":
            label = description_facet_label(entry.description)
        else:
            label = item_facet_label(entry.item)
        return label.casefold() in self.labels

    def summary(self) -> str:
        n = len(self.labels)
        noun = "item" if self.kind == "item" else "description"
        return f"{n} {noun}{'' if n == 1 else 's'}"


def make_duplicate_scope(
    kind: str, labels: Sequence[str] | None
) -> Optional[DuplicateScope]:
    """Build a scope; ``None`` means All (no focus)."""
    if labels is None:
        return None
    k: LookbackOverrideKind = (
        "description" if str(kind or "").casefold().startswith("desc") else "item"
    )
    keys = frozenset(
        str(label).strip().casefold() for label in labels if str(label).strip()
    )
    return DuplicateScope(kind=k, labels=keys)


def filter_by_scope(
    items: Sequence[DuplicateReviewItem], scope: Optional[DuplicateScope]
) -> List[DuplicateReviewItem]:
    if scope is None:
        return list(items)
    return [entry for entry in items if scope.matches(entry)]


# ── Description variants ("SEAL" ~ "ESEAL" ~ "E-SEAL") ────────────────────
# Mirrors backend ``_dup_norm`` / ``_dup_desc_similar`` so same-table twins and
# DB hits follow one rule.
_DUP_CONTAINS_MIN_LEN = 4


def dup_norm(value: object) -> str:
    """Casefold, keep letters/digits only: "E-SEAL" → "eseal", "T 103" → "t103"."""
    return "".join(ch for ch in str(value or "").casefold() if ch.isalnum())


def dup_desc_similar(a: object, b: object) -> bool:
    na, nb = dup_norm(a), dup_norm(b)
    if not na or not nb:
        return na == nb
    if na == nb:
        return True
    short, long_ = (na, nb) if len(na) <= len(nb) else (nb, na)
    return len(short) >= _DUP_CONTAINS_MIN_LEN and short in long_


def dup_desc_is_variant(a: object, b: object) -> bool:
    """Similar but not the same text (ignoring only case / outer spaces)."""
    same = str(a or "").strip().casefold() == str(b or "").strip().casefold()
    return not same and dup_desc_similar(a, b)


def clamp_lookback_days(days: int) -> int:
    return max(1, min(365, int(days or 1)))


class SoftDuplicateScanError(RuntimeError):
    """Raised when the soft-dup API/check fails — callers must not treat as 'no dups'."""


def _unique_facet_labels(
    values: Sequence[str], *, kind: LookbackOverrideKind
) -> List[str]:
    """Sorted unique display labels for Custom lookback lists."""
    seen: Dict[str, str] = {}
    for raw in values:
        label = (
            item_facet_label(raw)
            if kind == "item"
            else description_facet_label(raw)
        )
        key = label.casefold()
        if key and key not in seen:
            seen[key] = label
    return sorted(seen.values(), key=lambda s: s.casefold())


def merge_lookback_labels(
    *groups: Sequence[str] | None, kind: LookbackOverrideKind
) -> List[str]:
    """Union of label groups (table catalog, review pairs, …) for one kind."""
    merged: List[str] = []
    for group in groups:
        if group:
            merged.extend(str(v) for v in group)
    return _unique_facet_labels(merged, kind=kind)


def lookback_catalog_from_draft_rows(
    draft_rows: Sequence[Tuple[int, Transaction]] | Sequence[Transaction],
) -> Tuple[List[str], List[str]]:
    """Unique item / description labels from the register rows being scanned."""
    items: List[str] = []
    descs: List[str] = []
    for entry in draft_rows:
        tx = entry[1] if isinstance(entry, tuple) else entry
        items.append(getattr(tx, "item", None) or "")
        descs.append(getattr(tx, "description", None) or "")
    return (
        _unique_facet_labels(items, kind="item"),
        _unique_facet_labels(descs, kind="description"),
    )


def empty_lookback_overrides() -> LookbackOverrides:
    return {"item": {}, "description": {}}


def normalize_lookback_overrides(raw: object) -> LookbackOverrides:
    """Coerce settings / dialog payload into ``{item: {key: days}, description: {...}}``."""
    out = empty_lookback_overrides()
    if not isinstance(raw, dict):
        return out
    for kind in ("item", "description"):
        bucket = raw.get(kind)
        if not isinstance(bucket, dict):
            continue
        cleaned: Dict[str, int] = {}
        for label, days in bucket.items():
            key = str(label or "").strip().casefold()
            if not key:
                continue
            try:
                cleaned[key] = clamp_lookback_days(int(days))
            except (TypeError, ValueError):
                continue
        out[kind] = cleaned
    return out


def effective_lookback_days(
    *,
    item: str = "",
    description: str = "",
    default_days: int,
    overrides: object = None,
) -> int:
    """Resolve lookback for one candidate.

    Priority: description override → item override → global default.
    """
    default = clamp_lookback_days(default_days)
    maps = normalize_lookback_overrides(overrides)
    desc_key = description_facet_label(description).casefold()
    item_key = item_facet_label(item).casefold()
    if desc_key in maps["description"]:
        return maps["description"][desc_key]
    if item_key in maps["item"]:
        return maps["item"][item_key]
    return default


def lookback_days_from_unit(value: int, unit: str) -> int:
    """Convert dialog lookback (days|months) to API ``days`` (1–365)."""
    n = max(1, int(value or 1))
    u = (unit or "days").strip().casefold()
    if u.startswith("month"):
        return max(1, min(365, n * 30))
    return max(1, min(365, n))


def convert_lookback_value(value: int, *, from_unit: str, to_unit: str) -> int:
    """Re-express a lookback spin value when the user switches Days ↔ Months.

    Days → Months uses ceil(days/30) so a short window does not collapse to 0.
    Months → Days uses ×30 (capped at 365). Same unit returns the value unchanged
    (still clamped to the unit's spin range).
    """
    src = (from_unit or "days").strip().casefold()
    dst = (to_unit or "days").strip().casefold()
    src_months = src.startswith("month")
    dst_months = dst.startswith("month")
    n = max(1, int(value or 1))
    if src_months == dst_months:
        return max(1, min(12 if dst_months else 365, n))
    if dst_months:
        # days → months
        return max(1, min(12, (n + 29) // 30))
    # months → days
    return max(1, min(365, n * 30))


def format_lookback_label(days: int, *, unit: str = "days", value: int | None = None) -> str:
    """Human window label for titles — e.g. ``last 5 days`` / ``last 2 months``."""
    u = (unit or "days").strip().casefold()
    if u.startswith("month"):
        n = int(value) if value is not None else max(1, (int(days) + 29) // 30)
        return f"last {n} month" if n == 1 else f"last {n} months"
    n = int(value) if value is not None else int(days)
    return f"last {n} day" if n == 1 else f"last {n} days"


def soft_dup_key(
    *,
    truck_number: str = "",
    amount: float = 0.0,
    item: str = "",
    description: str = "",
) -> SoftDupKey:
    """Case-insensitive soft-dup fingerprint (truck + amount + item + description)."""
    try:
        amt = float(amount or 0.0)
    except (TypeError, ValueError):
        amt = 0.0
    return (
        (truck_number or "").strip().casefold(),
        amt,
        (item or "").strip().casefold(),
        (description or "").strip().casefold(),
    )


def soft_dup_key_for_tx(tx: Transaction) -> SoftDupKey:
    return soft_dup_key(
        truck_number=tx.truck_number or "",
        amount=tx.amount,
        item=tx.item or "",
        description=tx.description or "",
    )


def soft_dup_key_is_meaningful(key: SoftDupKey) -> bool:
    """Skip empty twin drafts — need description or item (or truck + amount)."""
    truck, amount, item, description = key
    if description or item:
        return True
    return bool(truck) and amount != 0.0


def _as_naive_dt(value: object) -> Optional[datetime]:
    """Normalize date/datetime for lookback math (mirrors API helper)."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is not None else value
    # date without time
    year = getattr(value, "year", None)
    month = getattr(value, "month", None)
    day = getattr(value, "day", None)
    if year is not None and month is not None and day is not None:
        try:
            return datetime(int(year), int(month), int(day))
        except (TypeError, ValueError):
            return None
    return None


def soft_dup_dates_within_lookback(
    *,
    candidate_date: object = None,
    other_date: object = None,
    days: int,
) -> bool:
    """True when ``other_date`` falls within ``days`` of the candidate date.

    Matches backend soft-dup lookback: look back ``days`` from the candidate
    (or now if undated), with one day of forward slop. Undated ``other`` keeps
    the twin so same-batch undated rows still surface.
    """
    days_i = max(1, int(days or 1))
    other = _as_naive_dt(other_date)
    if other is None:
        return True
    anchor = _as_naive_dt(candidate_date) or datetime.now(timezone.utc).replace(
        tzinfo=None
    )
    earliest = anchor - timedelta(days=days_i)
    latest = anchor + timedelta(days=1)
    return earliest <= other <= latest


def within_table_duplicate_items(
    draft_inserts: Sequence[tuple[int, Transaction]],
    *,
    already_flagged_rows: Optional[Set[int]] = None,
    default_days: int | None = None,
    overrides: object = None,
) -> List[DuplicateReviewItem]:
    """Flag later draft rows that match an earlier draft in the same save.

    The first occurrence of each soft-dup key is treated as the original; later
    identical rows become review items (cream row = that earlier draft). Rows
    already flagged by the DB soft-dup scan are left alone.

    When ``default_days`` is set, same-table twins must also fall within that
    lookback (per-item / per-description overrides apply). A later row outside
    the window becomes the new chain anchor so nearby future twins can match.
    """
    flagged = set(already_flagged_rows or ())
    # Group on truck + amount + item (spacing-insensitive); within a group the
    # description may be a variant ("SEAL" ~ "E-SEAL"). Each group keeps a
    # list of anchors, one per distinct description family.
    anchors_by_group: dict[tuple, list[list]] = {}
    items: List[DuplicateReviewItem] = []
    apply_lookback = default_days is not None
    default = clamp_lookback_days(default_days) if apply_lookback else None

    for row, tx in draft_inserts:
        key = soft_dup_key_for_tx(tx)
        if not soft_dup_key_is_meaningful(key):
            continue
        group = (dup_norm(tx.truck_number), key[1], dup_norm(tx.item))
        anchors = anchors_by_group.setdefault(group, [])
        slot = next(
            (a for a in anchors if dup_desc_similar(a[1].description, tx.description)),
            None,
        )
        if slot is None:
            anchors.append([row, tx])
            continue
        _prior_row, prior_tx = slot
        if apply_lookback:
            eff = effective_lookback_days(
                item=tx.item or "",
                description=tx.description or "",
                default_days=int(default or 1),
                overrides=overrides,
            )
            if not soft_dup_dates_within_lookback(
                candidate_date=getattr(tx, "date", None),
                other_date=getattr(prior_tx, "date", None),
                days=eff,
            ):
                # Too far from the prior anchor — start a new chain here.
                slot[0], slot[1] = row, tx
                continue
        if row in flagged:
            continue
        items.append(
            DuplicateReviewItem(
                row=row,
                row_display=row + 1,
                description=tx.description or "—",
                truck_number=tx.truck_number or "",
                item=tx.item or "",
                amount=float(tx.amount or 0.0),
                amount_label=format_amount_label(tx),
                existing=prior_tx,
                date_label=format_new_date(tx.date),
                existing_label="Same table",
                similar=dup_desc_is_variant(tx.description, prior_tx.description),
            )
        )
    return items


def format_amount_label(tx: Transaction) -> str:
    """Human-readable amount for duplicate review rows."""
    tzs_show, usd_show = tx.money_parts()
    if tzs_show and usd_show:
        return f"TZS {tzs_show:,.0f} / USD {usd_show:,.2f}"
    if tzs_show:
        return f"TZS {tzs_show:,.0f}"
    if usd_show:
        return f"USD {usd_show:,.2f}"
    return "—"


def format_existing_date(dt: Optional[datetime]) -> str:
    if dt is None:
        return "—"
    try:
        return dt.strftime("%d %b %Y")
    except Exception:
        return str(dt)


def format_new_date(dt: Optional[datetime]) -> str:
    """Date label for the candidate (new) row in the duplicate dialog."""
    return format_existing_date(dt)


def rows_to_save_with_duplicate_flags(
    duplicate_items: List[DuplicateReviewItem],
    save_anyway_rows: set[int],
) -> dict[int, bool]:
    """Map grid row index → ``possible_duplicate`` for duplicate rows being saved."""
    return {
        item.row: item.row in save_anyway_rows
        for item in duplicate_items
        if item.row in save_anyway_rows
    }
