# Payment Proof — WhatsApp Evidence ↔ Register Plan

For one register date range (normally 1 day, at most 3–4), upload the Petty
Cash group's **web export** (`chat.md`, keeps who replied to what) and **phone
export** (Android `.zip` with media), compare them with what was entered or
uploaded for those days, and keep every proof (messages, reply chain, images,
PDFs, Excel) on the server so the transaction can be opened with its full
context years later.

**Working rule:** after each phase, tick its boxes here, stop, and wait for
"go next phase". Nothing is built before the design is approved (Phase 0).

Prototype that proved the approach: `scripts/petty_cash_analyzer.py`
(15–16 Dec: 54/54 reply-linked payments matched automatically, 0 wrong).
Screen designs: https://claude.ai/artifact/DiqhuAfejJ6fb1K5Ce8gJB

---

## Decisions (agreed 16 Dec 2026)

| # | Decision |
|---|---|
| D1 | Verify is **not blocked** by proof coverage. Coverage is shown only. |
| D2 | Scanning reuses the **FleetDesk / Receipt Sorter** stack: local Tesseract (`C:\Program Files\Tesseract-OCR`), PyMuPDF text layer first, OCR fallback. No cloud OCR for now. |
| D3 | Scan is **targeted**: trucks, amounts, control numbers, TIN, invoice no. Not full documents. |
| D4 | Text of messages **and** files (parsed/OCR text) is stored and searchable, so a transaction filed years later still opens with its full context. |
| D5 | Internal transfers (company wallets) are attributed to **whoever posted the confirmation**; no cashier-account model yet. |
| D6 | One payment ↔ many register rows (group bills) and one row ↔ many payments (part payments) are both allowed. |
| D7 | Nothing is deleted: unlink / override keeps history with name, time, reason. |
| D8 | Links freeze when the accountant verifies the day; reopening is an accountant action, logged. |
| D9 | **Navigation:** new sidebar page **Proof** (cashier: INBOX after Day Issues; accountant: after Day Issues) with a High-checks badge, following the register's current date like Day Issues. The register header's **Table \| Proof** switch opens the same page on the same date. |
| D10 | **Full context** opens as a full page inside the app with a **← Back** button (not a separate window). Reachable from the Proof drawer, the register row popover / right-click, and later Browse/search. |
| D11 | UI is implemented **exactly** as the approved canvas (layout, copy, colours, chips, buttons). Any deviation is raised first. |
| D13 | (2026-12-16, before Phase 4) **Proof is accountant-only.** No Proof page, switch or PROOF column for cashiers; API restricted to admin/accountant. Replaces the cashier part of D9. |
| D14 | (2026-12-16) Buttons of later phases (Link selected, Change link, Unlink, Mark paid outside group, row checkboxes; Proof pack PDF, Download all files) are **shown disabled** in Phase 4 with a tooltip, so the screens match the canvas. |
| D15 | (2026-12-16) Upload dialog: "Scan images & PDFs (on the server, Tesseract)"; the "Also keep voice notes, stickers and videos" option is removed (the server does not store them). The other scan options stay as drawn, always on. |
| D12 | Scan is a helper, not a gate (2026-12-16): a blurred or unreadable file gets two quick tries, then is marked "Unclear / Not read: check by hand" and left to the desk. Fuzzy matches stay narrow (one digit, only where a control number ties it). |

---

## Screens (Phase 0 designs)

1. **Proof tab**: register sub-tab next to *Table*, same date control.
   KPI strip (register total, chat paid, difference, charges, coverage, not
   linked), check chips (High / Medium / Review + top types), register rows ·
   chat payments · detail drawer, selection bar with **Link selected (Ctrl+L)**
   and **Mark paid outside group**.
2. **Upload exports** dialog: date range (≤ 4 days, +24 h look-back), three
   drop zones (web `.md` · phone `.zip` · compare against register rows or a
   report Excel), smart-scan options, progress (upload › read › store › scan ›
   match), preview counts, duplicates skipped.
3. **Full context**: register row, payment proof, why linked; conversation
   (linked only / ±5 / whole day) with bill and payment highlighted; files
   with scan boxes over found values; history.
4. **Manual link** dialog: payment card, action tabs (*Link to rows* ·
   *Internal transfer* · *Not ours*), search + suggested rows with scores,
   running total vs payment, reason for difference, note.
5. **Register table**: new PROOF column (dot + ref), day header "Proof 96%",
   row popover → *Open full context*.

---

## Architecture summary

**Collections:** `chat_evidence_batches` · `chat_messages` (unique `msg_key`)
· `chat_files` (unique `sha256`, `scan {...}`) · `chat_payments` (unique
`ref`) · `chat_bills` · `proof_links` (append-only, `transaction_ids[]`) ·
`proof_overrides`. Register rows get a cached
`transactions.proof = {status, linked_amount, refs[]}`, rebuilt in the same
Mongo transaction as any link change.

**Storage:** attachments root → `chat_evidence/YYYY/MM/DD/<sha256>_<name>`,
two-phase write (stage → `os.replace`), S3 second copy via the existing
retry. Raw `.md`/`.txt` kept per batch so a newer parser can re-read old days.

**Join keys (strongest first):** reply quote · control number · phone ·
truck written above the confirmation · amount (exact / + cash-out /
N × unit / group sum) · time order.

---

## Phase 0: Design approval ✅ DONE (16 Dec 2026)
- [x] Five screens designed with real 15 Dec data
- [x] User approved; navigation decided (D9, D10)
- [x] Canvas updated: sidebar highlights Proof, context page has ← Back

---

## Phase 1: Ingest and storage (backend)

**Goal:** uploading both exports for a range stores messages, files and
parsed payments and bills exactly once, with nothing linked yet.

Scope
- `backend/app/chat_evidence/parse_android.py`: Android `.txt` (US dates,
  narrow no-break space, `(file attached)`, `<Media omitted>`, edited,
  deleted).
- `parse_web.py`: `chat.md` with reply quotes; merge onto Android messages
  by date + minute + sender + fuzzy body.
- `payment_parsers.py`: registry, one entry per format: Selcom
  Accepted/Confirmed sent/paid, Selcom wallet "Zoezi…", agent "Umetuma…
  Maumala", MIXX (3 variants), "TID: PP…", GePG / "Malipo yamekamilika",
  failed "umesitishwa". Tolerant of trimmed words ("umbukumbu No", "amisheni",
  missing Mrejaa amount).
- `bill_parser.py`: total / "pay X – Tsh" / `@unit` or EACH × trucks or
  numbered people / line sum; kwacha, till and account numbers skipped;
  approval tag; cash-out flag; category.
- `storage.py`: zip safety (entry count, total size, path traversal, allowed
  types via `receipt_upload_security`), range filter, sha256 dedupe, S3 copy.
- Collections plus unique indexes; idempotent re-upload.
- API: `POST /proof/batches` (chunked upload ids + range),
  `GET /proof/batches?from&to`.

Done when
- [x] Fixture tests for every payment format (anonymised real samples)
- [x] Bill parser tests (the cases above, plus the 85000 EACH e-seal case)
- [x] Uploading the same exports twice adds 0 messages, payments or files
- [x] Phone zip of 8 weeks with range = 1 day stores only that day's files
- [x] Files appear under the attachments root and get an S3 key

Status: **done (2026-12-16).** As built:
- Modules: `chat_evidence/parse_chat.py` (Android + web + merge, one file),
  `payment_parsers.py`, `bill_parser.py`, `ingest.py` (export detection, zip
  reading by name, range + look-back), `store.py` (files, Mongo upserts,
  indexes, S3 copy and retry). API in `app/chat_evidence_api.py`.
- Message keys use letters and digits only, so a web export uploaded before
  the phone export gives the same rows (tested).
- Look-back (default 24 h) also keeps the photos of the bills it keeps.
- Videos and voice notes are recorded but not kept (`status: rejected`);
  files the phone export left out are listed as missing on the message.
- Each message records `unread_confirmations` (a confirmation cut so much
  by hand that no format reads it) for the Checks list.
- Chat file backups ride the receipt backup: scheduler pass and
  `tahmeed-backup retry`.
- Real run, 15 Dec, phone zip (7,314 messages, 458 files) + web zip:
  131 messages in range, 53 payments = 20,254,051 (same refs as the
  prototype), 60 bills, 23 files kept of 24 named, re-run adds 0, 1.4 s.
- Found while testing on all 8 weeks (also wrong in the prototype report):
  several Selcom texts pasted in one message lost all but the first
  (67 payments over 8 weeks); "Umelipa … TID: PP…" was not read (8
  payments, 2.4M); two GePG receipts in one message became one; TIPS
  references were cut at the first dot.

Out of scope: linking, scanning, UI.

---

## Phase 2: Smart scan (images and PDFs)

**Goal:** each stored file gets `scan = {trucks, amounts, control_nos, tins,
invoice_no, text, confidence, engine}`.

Scope (`chat_evidence/scan.py`, ported from FleetDesk / Receipt Sorter)
- `configure_tesseract()` same lookup as FleetDesk.
- PDF: PyMuPDF text layer first; OCR the page only if the text is thin
  (FleetDesk `_text_layer_is_solid` idea).
- Image: Receipt Sorter `preprocess` + orientation (OSD, then trial
  rotations); 2× upscale for small screenshots (tested: GCLA control no. read
  exactly only after upscaling).
- Plates: FleetDesk `plate_candidates` look-alike repair (S↔5, O↔0, B↔8).
- **Candidate-guided check:** compare scan text with that day's payments'
  control numbers, amounts and trucks, allowing 1 wrong digit (a photo of
  the TANROADS bill read 99**7**680565353 for 99**1**680565353).
- Excel attachments: row count, numeric column sums, rows × unit.
- Scan cache keyed by sha256 (never re-scan the same file); runs in a
  background worker, so upload is not blocked.

Done when
- [x] GCLA, Police and TANROADS samples give the right control no. and amount
      (the photo one through the 1-digit check)
- [x] PDFs with a text layer are not OCR'd
- [x] Re-upload does not re-scan

Status: **done (2026-12-16).** As built:
- `chat_evidence/scan.py` (engine, guided check) and `scan_jobs.py` (queue).
  Each file's `scan` holds values with boxes (fractions of the original
  image, mapped back through crop and turn), text, `digit_runs`,
  `outcome`; `scan_check` holds the values confirmed by the day's
  payments/bills, `needs_you` and the note shown to the desk.
- Images: Receipt Sorter preprocess + upscale; a poor read (photo of a
  paper bill) gets two more reads of the sheet alone (crop by white-paper
  projection, local threshold, no OpenCV). Then it stops (D12).
- Guided check: exact first; a control no. or truck one character off
  when no exact read explains it; an amount one digit off only for the
  bill whose control no. the file showed (a truck ties no amount).
- Outcomes: read / unclear / not read / failed; the last three are
  "check by hand". Upload progress reports `needs_you`.
- Runs in the background after `POST /proof/batches` (`scan: false` skips
  it); files are claimed in Mongo so API workers never double-scan; the
  maintenance pass picks up 5 leftovers. `GET /proof/batches/{id}`
  (progress + scanner availability), `POST /proof/files/{sha}/rescan`.
- Server needs Tesseract: Dockerfile installs `tesseract-ocr` and the
  `scan` extra (pytesseract, PyMuPDF, Pillow, openpyxl). Without it files
  stay queued and the status says so.
- Real files: 15 Dec, 12 images in 47 s: 10 read and tied to the day
  (control no., amount or truck), 2 left to the desk (handwritten,
  blurred). TANROADS photo: control no. exact; its amount comes from the
  payment it links to. Text-layer PDFs 0.0 s; scanned PDFs OCR the first
  6 pages; Excel gives rows and column sums.
- Real-sample test runs with `PROOF_SAMPLES_DIR` (photos are private, not
  in the repo).
- UI note for Phase 4: the canvas label "Scan images & PDFs (on this PC,
  Tesseract)" is wrong now (the server scans). Raise before building.

---

## Phase 3: Matching and analysis API

**Goal:** a range returns links, totals and checks.

Scope (`linker.py`, `register_match.py`, `rules.py`)
- Stage A, chat bill ↔ payment: reply quote › control no. (text, PDF or scan)
  › score (phone 5, truck 4, amount 3, + cash-out 2.5, N × unit 3, mismatch −2)
  ≥ 6 › unique amount-only within 48 h (weak; never if phone differs).
- Stage B, register ↔ chat: truck + amount via bill; group sum of
  same-description rows = payment (± cash-out); direct truck + amount;
  payee name only as tie-breaker.
- Register source: entered rows **or** an uploaded report Excel (MATUMIZI
  layout), same matcher.
- Internal transfer: payee in the company-wallet list → attributed to the
  poster (D5).
- Totals per day and range: register, chat paid, difference, fees, cash-out,
  commission, by payer, channel, category.
- Checks: everything in the prototype (same confirmation for 2 bills, amount
  differs, different number, no payment, no bill, double payment, counter
  gap, "Confirm payment" unpaid, no approval tag, wallet name differs, edited
  bill, trimmed confirmation, failed notice, inconsistent cash-out fee).
- API: `GET /proof/analysis?from&to`, `GET /proof/messages/{id}/context?around=5`,
  `GET /proof/transactions/{id}`, `GET /proof/files/{id}`.

Done when
- [x] The 15–16 Dec validation is a test: 54/54 same links, 0 wrong
      (now 55 quote links, all 55 found again without quotes; test runs
      with `PROOF_EXPORTS_DIR`)
- [x] Group-sum test: CARBON PERMIT × 8 + COUNCIL × 11 ↔ 2,776,195 with cash-out
- [x] The T733/T372 reused-confirmation case is flagged HIGH
- [x] Analysis for one day returns in < 2 s (real days 0.3–1.0 s)

Status: **done (2026-12-16).** As built:
- Modules: `linker.py` (Stage A), `register_match.py` (Stage B), `rules.py`
  (checks), `analysis.py` (load range, totals, documents), `report.py`
  (MATUMIZI Excel). Nothing is stored by the analysis; Phase 5 overrides
  will be laid on top.
- Stage B order, strongest first, each rule run **same day first** and
  then with its day slack (a truck paid on 13 and 14 Nov keeps each day's
  row): exact truck + amount › truck typed one letter off (only when the
  typed plate is no real truck in the chat, and words agree) › row = bill,
  payment + cash-out/deduction › group by bill trucks × units › group by
  one description › **consecutive register lines** that add up exactly to
  the bill (shared truck or two shared words) › one row ↔ one payment
  (amount alone only on the same day, "Weak") › **part of a multi-truck
  bill** (lines the bill names; the gap is raised as "Row ≠ payment") ›
  waiting.
- Checks are graded by money (high from 300,000); many unlinked lines with
  one description on one day are one check ("PARKING: 117 lines…"); a
  charges / bundles line is "review" with the day's chat charges beside
  it; "Payment, no bill" is "review" when a register row backs it; paid as
  N × unit is "review".
- Bill parser 3: totals like "Total-1,091k", "CASH IUT" as cash-out. Bills
  saved by an older parser are read again when a range is analysed.
- Register source: rows in the app, or a kept report
  (`POST /proof/reports` → `proof_reports`, file under
  `chat_evidence/reports/`); same desktop header aliases and classic
  column positions. 15 Nov: report and register give identical results.
- Raw export text kept gzipped per content (`chat_evidence/raw/`,
  `chat_raw_exports`, backed up with the files), so old days can be parsed
  again (missed in Phase 1).
- API: `GET /proof/analysis?from&to[&report_id]`,
  `GET /proof/messages/{id}/context?around=5|whole_day=true`,
  `GET /proof/transactions/{id}`, `GET /proof/files/{sha}` and
  `/content` (images and PDFs inline, others as download), `POST/GET
  /proof/reports`.
- Real days (register in the dev DB): 23 Nov coverage 87%, 1 payment
  unlinked; 15 Nov 89%, 1 unlinked; 14 Nov 80%, 1 unlinked (117 PARKING
  lines have no payment in the chat). 29 Oct is 44% because that import
  ("MATUMIZI YA 30-10-26.xlsx") has no truck numbers on 259 of 260 rows;
  `totals.rows_without_truck` shows it.
- Open for Phase 4: the Proof tab is "cashier: own rows", but the chat is
  shared by all cashiers, so filtering rows alone would raise other
  cashiers' payments as "Paid, no register row". To be decided with the
  screens.

---

## Phase 4: Proof tab and context view (read-only UI)

**Goal:** screens 1, 2, 3 and 5 working, no manual edits yet.

Scope
- Register sub-tab **Proof** (accountant only, D13).
- Upload dialog using `chunked_transfer` with progress and preview.
- KPI strip, check chips (click = filter), two lists with filters, detail drawer.
- Full-context window: conversation (linked only / ±5 / whole day), files
  viewer (reuse `receipt_file_viewer`), scan boxes, history.
- Register PROOF column, day-header coverage, row popover, right-click
  *View proof*.

Done when
- [ ] A past date opens with all its proof and files from server storage
  (built and tested against the API in tests; needs one live run in the app)
- [x] Every number on the KPI strip equals the API totals
- [x] Large day (≈ 300 rows, 150 payments) scrolls smoothly (fill + filter + scroll 0.48 s)

As built (16 Dec 2026)
- Accountant only (D13). Sidebar **Proof** under Day Issues, red badge
  (#B91C1C) = high checks of the register day. Page follows the register's
  date unless a multi-day range was picked on it.
- `tahmeed/ui/accountant/proof/`: `style.py` (canvas tokens, chip delegate),
  `proof_page.py` (Main screen + drawer; `ProofPage` stacks Main and Context
  with ← Back), `context_view.py`, `upload_dialog.py`, `register_proof.py`.
- Services: `tahmeed/services/proof_service.py` (API client, 60 s analysis
  cache shared by page, register column and badge), `proof_preview.py`
  (local look at an export before upload; web replies = first `> _` quote
  after a message; phone dates ignore system notices).
- Register: kept its 15 columns; the PROOF column is a side strip painted in
  step with the grid (rows, heights, scrolling, hidden rows), plus the header
  bar, legend, row popover (click the PROOF cell), right-click *View proof*
  and Ctrl+Shift+P. New public hooks on `DailyRegister`: `active_table()`,
  `saved_tx_id(row)`, `add_context_menu_extender(fn)`.
- Rows of one group payment with the same description show as one line
  (`CARBON PERMIT × 8`, as drawn). Check chips filter both lists.
- D14 buttons disabled with tooltips; D15 scan wording; "&" escaped in Qt.
- File viewer: `ReceiptFileViewer` takes an optional `loader`, so chat files
  open in the same viewer (`proof_service.load_for_viewer`).
- Backend additions for the UI: source `replies` count, payment
  `selcom_seq_of`, row `files` count and `group_index`.
- Small differences from the canvas (to confirm): the "Amounts match" chip
  is hidden when amounts differ; a scan chip tooltip names files left for the
  desk (D12); a "Compared against report Excel" chip shows when a report is
  used; the PROOF header keeps the canvas colour, not the grid's dark header.
- Tests: `tests/test_proof_ui.py` (10, offscreen).

---

## Phase 5: Manual linking and statuses

**Goal:** screen 4 and every action are recorded with history.

Scope
- Link selected (Ctrl+L), unlink, accept suggestion, change link.
- Row status *Paid outside group* (note + optional file); payment statuses
  *Internal transfer* and *Not ours*.
- Difference reason required when amounts differ; note kept.
- History panel; freeze after verify; accountant reopen (D8).
- Verify screen shows coverage (no block, D1).

Done when
- [x] Each action writes `proof_links` / `proof_overrides` and rebuilds the
      row cache in one transaction (Atlas / any replica set; tested on a
      local replica set, writes roll back together. A standalone mongod,
      as used in local dev, has no transactions: the same writes run in
      order there)
- [x] Unlink keeps the old link as `superseded`
- [x] Verified day is read-only for cashiers (cashiers have no Proof
      access at all, D13; for the accountant a verified row's proof is
      frozen until reopened)

Status: **done (2026-12-16).** As built:
- Server: `POST /proof/links`, `/proof/unlink`, `/proof/statuses`,
  `/proof/reopen`; `GET /proof/history`, `/proof/payments/{ref}/candidates`.
  Nothing is deleted (D7): a replaced link is `superseded`, an unlinked
  automatic link becomes a reject the matcher respects, a cleared status
  is stored as an inactive override. All are audited (`proof.*`).
- Manual links are laid over the automatic matching; rows and refs they
  take leave the automatic pool. Payments marked *Not ours* leave every
  total; *Internal* counts as internal (D5); *Paid outside group* rows
  count as explained in coverage.
- Freeze (D8): a verified row keeps the snapshot it had at verify. Any
  action touching it (or a payment it holds) answers `proof_frozen`; the
  desktop then asks "Reopen for 2 hours? Reason:" and retries. **No
  separate Reopen button** — the reopen happens at the moment of the
  change, logged with its reason.
- Candidate score (0–99) in the Link dialog: shared words 15 each (max
  45) + truck 30 + same amount 30 + same day 20 / next day 10.
  "Suggested" shows scores ≥ 40; green ≥ 80, amber ≥ 50.
- Desktop: Link dialog per canvas; selection bar Link selected (Ctrl+L,
  needs a payment) and Mark paid outside group (rows only; turns into
  "Clear paid outside" when all ticked rows are outside); row tick boxes
  add/remove rows from the selection; drawer Change link / Unlink
  ("Link…" for an unlinked payment, "Clear status" for an internal / not
  ours mark, "Clear outside" for an outside row); context Change link and
  the server History (who, when, why); register popover Change (opens the
  Proof page when the row has no payment yet). Every view reloads when
  an action touches its days.
- Verify: a chip after Clear, for a single picked day — "Proof 96% · 3
  not linked" (no block, D1).
- To confirm against the canvas: the optional chat file for *Paid outside
  group* is accepted by the server but not yet offered in the note
  prompt; the "Difference is" list is disabled while the amounts are
  equal.

---

## Phase 6: Search and proof pack

**Goal:** find any proof later and export a day.

Scope
- Text index over message bodies + file scan text + refs + phones +
  control numbers; search box in Proof and in Browse ("121515L771",
  "T219 ELV", "994380760703").
- Proof pack PDF per day/range: KPIs, linked pairs with message text and
  thumbnails, checks, not-linked lists.
- *Download all files* for a transaction or day.

Done when
- [x] Searching a ref, phone, plate or control no. finds the transaction
- [x] PDF for 15 Dec opens with every linked pair and image thumbnail
      (real exports + the MATUMIZI report holding 15 Dec: 16 pages, 65
      linked pairs, all 51 refs, 5 thumbnails — every picture on a linked
      bill or payment message)

Status: **done (2026-12-16).** As built:
- Search keys on `chat_messages` / `chat_files` (`search_keys`,
  `search_v`): refs, control numbers and other long codes, plates without
  spaces, phones as 9 digits; a typed start of a ref finds the whole one.
  Words use text indexes (message body; file name + scan text). Keys are
  filled lazily at the next search; a re-scan re-keys its file.
- `GET /proof/search?q=` — payments, messages, files, each with the
  register rows it is linked to (rows mapped for the 6 latest days hit).
- `GET /proof/pack.pdf?from&to[&report_id]` — PyMuPDF Story, A4: KPIs,
  checks, every linked pair (rows ↔ payments, bill text, up to 4
  thumbnails from the bill and payment messages, as the PROOF column
  counts files), rows and payments not linked, desk marks; page footers.
  Audited `proof.pack`.
- `GET /proof/files.zip?transaction_id|ref|from&to` — kept files named
  `day_HHMM_ref-or-sender_name`; files not on the server listed in
  `NOT_ON_SERVER.txt`. Audited `proof.files_zip`.
- Desktop (decided with the user, no canvas screen): search box in the
  Proof header before Upload exports, drop-down grouped Payments ·
  Messages · Files; a pick jumps to the day and opens the register row's
  context (else the payment's, else the file). **Browse unchanged** (user
  choice; Proof stays accountant-only, D13). Proof pack PDF (page and
  context) and Download all files (context) are live: save dialog, then
  the PDF opens / the folder opens.
- Note for later: photos posted on their own, with no caption, next to a
  payment (e.g. five at 10:34 on 15 Dec) belong to no link, so they are
  not in the pack or the PROOF file count; they are still in the day zip
  and the context view's "on this day" files.

---

## Redesign (17 Dec 2026, user decision; replaces parts of D9 and Phase 4)

- **Proof page** stands alone (sidebar only, no Table | Proof switch). Tabs:
  *Matched* (one line per day entry ‖ transaction ID, paid, Mresho; a group
  payment repeats on each line), *Unlinked chat*, *Unlinked entries*, *All
  transactions* (ID, amount, Nature = channel, Mresho = fee) with a footer:
  transactions total vs day entries total → Balanced / Not balanced
  (amounts only). Drawer kept beside the tabs. Bottom selection bar removed:
  highlight lines, then right-click (or Ctrl+L) to link / unlink / mark.
- **Register**: header bar, Table | Proof switch, PROOF column and legend
  removed. Instead a **Proof** button in the ribbon (DAY group, accountant
  only) and a **red dot** in the row-number gutter on saved entries with no
  chat payment yet (status none / waiting; only once the day's chat is
  uploaded). Right-click › View proof and Ctrl+Shift+P stay.
- **Faster import** (measured 15 Dec, 23 files, 8 cores): scanning was ~95%
  of the wait (97 s one file at a time). Now: matching runs right after
  store and the dialog closes (~seconds); the scan goes on in the background
  with `SCAN_WORKERS` files at once (default min(4, cores), env
  `PROOF_SCAN_WORKERS`, Tesseract `OMP_THREAD_LIMIT=1`; 44 s for 4),
  biggest files first; the Proof page follows the scan chip every 4 s and
  re-matches once when the last file is done. The phone zip goes up trimmed
  to the chosen days (+ the day before for the look-back): 54 MB → 3 MB for
  15 Dec, identical messages and files on the server. The upload dialog
  warns when the exports end before the chosen days ("Use 16 Dec").

---

## Later (not planned yet)
- Provider statements (Selcom / MIXX / agent) as the final check: confirms
  each chat payment, explains counter gaps and edited confirmations.
- Cashier accounts model (who pays from which wallet).
