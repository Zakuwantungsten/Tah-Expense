"""Running a manual proof action from any view (Phase 5).

Every action is recorded on the server with the user's name. When rows are
verified their proof is frozen (D8): the server answers ``proof_frozen`` and
the accountant may reopen them (logged, for a few hours) and try again.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from PySide6.QtWidgets import QInputDialog, QMessageBox, QWidget

from tahmeed.services import proof_service
from tahmeed.services.api_client import ApiError


def ask_reason(parent: QWidget, title: str, prompt: str, text: str = "") -> str | None:
    value, ok = QInputDialog.getText(parent, title, prompt, text=text)
    value = (value or "").strip()
    return value if ok and value else None


async def run_action(
    parent: QWidget,
    make: Callable[[], Awaitable[dict[str, Any]]],
    *,
    reopen_rows: list[str] | None = None,
    busy: str = "Saving",
    done: str | None = "Saved",
) -> dict[str, Any] | None:
    """``await make()``; on a frozen answer offer a reopen, then retry once.

    The Proof page shows ``busy`` as a toast while it runs and ``done`` once
    the tables reload (``done=None``: more steps follow, keep the toast busy)."""
    from tahmeed.ui.accountant.proof.events import proof_events

    proof_events.busy.emit(busy)
    try:
        result = await make()
    except ApiError as exc:
        if exc.code == "proof_frozen" and reopen_rows:
            proof_events.failed.emit()  # the reopen question needs the screen
            reason = ask_reason(
                parent, "Verified rows",
                "These rows are verified, so their proof is frozen.\n"
                "Reopen them for 2 hours to change it? The reopen is logged.\n\nReason:",
            )
            if reason is None:
                return None
            proof_events.busy.emit(busy)
            try:
                await proof_service.reopen(reopen_rows, reason)
                result = await make()
            except ApiError as again:
                proof_events.failed.emit()
                QMessageBox.warning(parent, "Proof", str(again))
                return None
        else:
            proof_events.failed.emit()
            QMessageBox.warning(parent, "Proof", str(exc))
            return None
    except Exception as exc:  # noqa: BLE001 — network and the like
        proof_events.failed.emit()
        QMessageBox.warning(parent, "Proof", str(exc))
        return None
    if done:
        proof_events.done.emit(done)
    return result


def confirm_difference(parent: QWidget, rows_total: float, paid_total: float) -> bool:
    """Linking amounts that differ: say so, link only on OK (the link keeps the difference)."""
    from tahmeed.ui.accountant.proof import style as S

    diff = round(paid_total - rows_total, 2)
    if abs(diff) < 0.5:
        return True
    from tahmeed.ui.dialogs.confirm_dialog import ask_confirm

    return ask_confirm(
        parent,
        title="Amounts differ",
        heading=f"{'Short' if diff > 0 else 'Over'} by {S.money(abs(diff))}",
        body=f"Entries {S.money(rows_total)} · payments {S.money(paid_total)}",
        note="Link anyway? The difference is kept on the link and flagged in the checks.",
        accept_label="Link anyway",
        destructive=False,
        default_cancel=False,
    )


async def quick_link(parent: QWidget, row_ids: list[str], refs: list[str], *,
                     rows_total: float, paid_total: float) -> dict[str, Any] | None:
    """Link highlighted entries and payments straight away (many to one, either side)."""
    if not row_ids or not refs or not confirm_difference(parent, rows_total, paid_total):
        return None
    return await run_action(parent, lambda: proof_service.create_link(row_ids, refs), reopen_rows=row_ids,
                            busy="Linking", done="Linked")


async def unlink_with_reason(parent: QWidget, *, link_id: str, row_ids: list[str],
                             refs: list[str]) -> dict[str, Any] | None:
    if not confirm_unlink(parent, "Unlink this payment from its entries?"):
        return None
    reason = UNLINK_REASON
    return await run_action(
        parent, lambda: proof_service.unlink(link_id, row_ids, refs, reason), reopen_rows=row_ids,
        busy="Unlinking", done="Unlinked",
    )


UNLINK_REASON = "unlinked by hand"  # kept in history with who and when


def confirm_unlink(parent: QWidget, text: str) -> bool:
    """Unlink asks a yes / no, not a reason (the app's Fluent confirm).

    ``text`` ending in a question ("…\\n\\nUnlink?") shows the question as the
    heading and what will happen beneath it."""
    from tahmeed.ui.dialogs.confirm_dialog import ask_confirm

    parts = [p.strip() for p in (text or "").strip().split("\n\n") if p.strip()]
    if len(parts) > 1 and parts[-1].endswith("?"):
        heading, body = parts[-1], "\n\n".join(parts[:-1])
    else:
        heading, body = (parts[0] if parts else "Unlink?"), "\n\n".join(parts[1:])
    return ask_confirm(parent, title="Unlink", heading=heading, body=body,
                       accept_label="Unlink", destructive=True, default_cancel=False)


def unlink_plan(analysis: dict[str, Any] | None, *, row_ids: list[str] | None = None,
                refs: list[str] | None = None, whole: bool = False) -> list[dict[str, Any]]:
    """What unlinking the highlighted entries (or payments) does, link by link.

    Each step: ``link_id``, the pairs to unlink (``row_ids`` x ``refs``) and
    what stays linked (``keep_ids`` x ``keep_refs``). ``whole``: every group
    they are in goes, nothing stays."""
    links = (analysis or {}).get("links") or []
    want_rows, want_refs = set(row_ids or []), set(refs or [])
    steps: list[dict[str, Any]] = []
    for lk in links:
        l_rows = list(lk.get("row_ids") or [])
        l_refs = list(lk.get("payment_refs") or [])
        if not l_refs:
            continue
        hit_rows = [r for r in l_rows if r in want_rows]
        hit_refs = [x for x in l_refs if x in want_refs]
        if not hit_rows and not hit_refs:
            continue
        step = {"link_id": lk.get("id") or "", "group_rows": len(l_rows), "group_refs": len(l_refs)}
        if whole:
            step.update(row_ids=l_rows, refs=l_refs, keep_ids=[], keep_refs=[])
        elif hit_rows:  # entries out; the payments stay with the other entries
            keep = [r for r in l_rows if r not in want_rows]
            step.update(row_ids=hit_rows, refs=l_refs, keep_ids=keep, keep_refs=l_refs if keep else [])
        else:  # payments out; the entries stay with the other payments
            keep = [x for x in l_refs if x not in want_refs]
            step.update(row_ids=l_rows, refs=hit_refs, keep_ids=l_rows if keep else [], keep_refs=keep)
        steps.append(step)
    return steps


def plan_text(steps: list[dict[str, Any]]) -> str:
    """One line: what is unlinked, and what stays linked."""
    out = []
    whole = [s for s in steps if not s["keep_ids"]]
    rows_out = [s for s in steps if s["keep_ids"] and s["keep_refs"] == s["refs"]]
    refs_out = [s for s in steps if s["keep_ids"] and s["keep_refs"] != s["refs"]]
    if whole:
        n, e = len(whole), sum(len(s["row_ids"]) for s in whole)
        p = sum(len(s["refs"]) for s in whole)
        out.append(f"{n} whole group{'' if n == 1 else 's'} unlinked ({e} entr{'y' if e == 1 else 'ies'}, "
                   f"{p} payment{'' if p == 1 else 's'})")
    if rows_out:
        e, k = sum(len(s["row_ids"]) for s in rows_out), sum(len(s["keep_ids"]) for s in rows_out)
        out.append(f"{e} entr{'y' if e == 1 else 'ies'} taken out, {k} stay{'s' if k == 1 else ''} linked")
    if refs_out:
        p, k = sum(len(s["refs"]) for s in refs_out), sum(len(s["keep_refs"]) for s in refs_out)
        out.append(f"{p} payment{'' if p == 1 else 's'} taken out, {k} stay{'s' if k == 1 else ''} linked to the entries")
    return "; ".join(out)


async def run_unlink_plan(parent: QWidget, steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Unlink step by step after a yes / no; kept in history (who, when)."""
    if not steps:
        return None
    if not confirm_unlink(parent, f"{plan_text(steps)}.\n\nUnlink?"):
        return None
    reason = UNLINK_REASON
    result = None
    for st in steps:
        result = await run_action(
            parent,
            lambda st=st: proof_service.unlink(st["link_id"], st["row_ids"], st["refs"], reason,
                                               keep_ids=st["keep_ids"], keep_refs=st["keep_refs"]),
            reopen_rows=st["row_ids"], busy="Unlinking",
            done="Unlinked" if st is steps[-1] else None,  # one toast for the whole plan
        )
        if result is None:
            break
    return result


def open_link_dialog(parent: QWidget, payments: list[dict[str, Any]], *,
                     preselect: list[str] | None = None, current: dict[str, Any] | None = None,
                     on_context: Callable[[dict[str, Any]], None] | None = None,
                     report_id: str | None = None, sheet: Any = None,
                     draft_rows: list[dict[str, Any]] | None = None) -> dict[str, Any] | None:
    """The Link dialog for one (or several) chat payments (report lines when ``report_id``)."""
    from tahmeed.ui.accountant.proof.link_dialog import LinkDialog

    if not payments:
        return None
    dlg = LinkDialog(payments, preselect=preselect, current=current, report_id=report_id, sheet=sheet,
                     draft_rows=draft_rows, parent=parent)
    if on_context is not None:
        dlg.open_context.connect(on_context)
    dlg.exec()
    return dlg.result_payload


async def mark_outside(parent: QWidget, row_ids: list[str], *, clear: bool = False) -> dict[str, Any] | None:
    if clear:
        return await run_action(parent, lambda: proof_service.set_status("row", row_ids, "clear"),
                                reopen_rows=row_ids, busy="Clearing", done="Cleared")
    note = ask_reason(parent, "Paid outside group",
                      "How was it paid? (cash, another group, bank…) — kept in history")
    if note is None:
        return None
    return await run_action(parent, lambda: proof_service.set_status("row", row_ids, "outside", note=note),
                            reopen_rows=row_ids, busy="Marking paid outside", done="Marked paid outside")


MONEY_IN_KINDS = {"deposit": "Deposit", "refund": "Refund", "deduct": "Deduct"}


async def mark_money_in(parent: QWidget, row_ids: list[str], kind: str) -> dict[str, Any] | None:
    """Mark money-in lines as deposit / refund / deduct (``clear``: back to the guess)."""
    return await run_action(parent, lambda: proof_service.set_status("row", row_ids, kind),
                            reopen_rows=row_ids, busy="Marking",
                            done=f"Marked {MONEY_IN_KINDS.get(kind, kind).lower()}" if kind != "clear" else "Cleared")


async def clear_payment_status(parent: QWidget, refs: list[str]) -> dict[str, Any] | None:
    return await run_action(parent, lambda: proof_service.set_status("payment", refs, "clear"),
                            busy="Clearing", done="Cleared")


def link_context(analysis: dict[str, Any] | None, *, row_ids: list[str] | None = None,
                 ref: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """The payments and the current link around a row group or a payment."""
    a = analysis or {}
    pays = {p["ref"]: p for p in a.get("payments") or []}
    links = a.get("links") or []
    link = None
    if ref:
        link = next((lk for lk in links if ref in (lk.get("payment_refs") or [])), None)
    elif row_ids:
        want = set(row_ids)
        link = next((lk for lk in links if want & set(lk.get("row_ids") or [])), None)
    refs = list((link or {}).get("payment_refs") or ([ref] if ref else []))
    return [pays[r] for r in refs if r in pays], link


__all__ = ["MONEY_IN_KINDS", "ask_reason", "clear_payment_status", "confirm_difference", "link_context",
           "mark_money_in", "mark_outside",
           "open_link_dialog", "quick_link",
           "plan_text", "run_action", "run_unlink_plan", "unlink_plan", "unlink_with_reason"]
