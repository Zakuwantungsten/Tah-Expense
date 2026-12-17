"""Smart scan of chat files: only the values that prove a payment.

Looks for control numbers, amounts, trucks, TINs and invoice numbers, with
the place each was found (for the boxes drawn in the context view). The
whole text is kept too, so a file can be searched years later.

Ported from the desk's own OCR tools:
* Receipt Sorter: ``preprocess`` and orientation (OSD, then trial turns);
* FleetDesk: Tesseract lookup, PDF text layer first, plate look-alike repair
  (S↔5, O↔0, B↔8 …).

OCR is not trusted on its own. ``check_scan`` compares what was read with
the day's payments and bills and accepts a control number one digit off (a
phone photo of a TANROADS bill read 99*7*680565353 for 99*1*680565353).
"""

from __future__ import annotations

import io
import re
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .textnorm import edit1 as _edit1
from .textnorm import norm_phone, one_off as _one_off, to_number, trucks_in

SCAN_VERSION = 1

# Long edge the OCR image is brought to: small screenshots are upscaled
# (the GCLA control number was only read exactly after 2×), big photos are
# shrunk so one file stays a few seconds.
_MIN_LONG_EDGE = 2000
_MAX_LONG_EDGE = 2600
_PDF_MAX_PAGES = 6
# A PDF page with at least this many letters in its text layer is not OCR'd.
_SOLID_TEXT_LAYER = 40
# Extra reads of a poor photo: (long edge, threshold offset, blur divisor).
# Two quick tries, then the file is left for the desk to check by hand: a
# blurred photo is not worth forcing.
_PHOTO_READS = ((2800, 12, 60), (3200, 8, 100))
# Below this average confidence a read is "unclear" unless the day's
# payments confirm something in it.
_CLEAR_CONFIDENCE = 45.0

_TO_DIGIT = {
    "O": "0", "o": "0", "Q": "0", "D": "0", "U": "0",
    "I": "1", "l": "1", "L": "1", "|": "1", "!": "1", "J": "1", "i": "1",
    "Z": "2", "z": "2", "S": "5", "s": "5", "$": "5", "G": "6", "B": "8", "A": "4",
}
_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "6": "G", "8": "B", "4": "A", "7": "T"}

_CONTROL = re.compile(r"(?<!\d)99\d{10,11}(?!\d)")
_DIGIT_RUN = re.compile(r"\d{9,14}")
_AMOUNT = re.compile(
    r"(?<![\d.,])(\d{1,3}(?:[,.]\d{3})+(?:\.\d{2})?|\d{4,9}\.\d{2})(?![\d,])"
)
_AMOUNT_LABEL = re.compile(
    r"total|amount|ount\b|amt|billed|due|kiasi|jumla|tzs|tsh|paid|balance|fine|faini", re.I
)
_PLAIN_AMOUNT = re.compile(r"\d{4,8}")
_TIN = re.compile(r"(?<!\d)(\d{3}-\d{3}-\d{3})(?!\d)")
_TIN_LABEL = re.compile(r"\bT\.?I\.?N\.?\s*(?:no\.?|number)?\s*[:#]?\s*(\d{9})\b", re.I)
_INVOICE = re.compile(
    r"\b([A-Z]{2,6}\d{0,4}[A-Z]?-\d{2}-\d{4,8})\b"
    r"|(?:invoice|inv|receipt|bill)\s*(?:no\.?|number|#)\s*[:.]?\s*([A-Z0-9][A-Z0-9/-]{4,20})",
    re.I,
)
_CURRENCIES = {"USD", "TZS", "TSH", "KES", "KSH", "ZMW", "EUR", "UGX", "RWF", "CDF"}
_PLATE_TOKEN = re.compile(r"[A-Z0-9|!$]{6,9}")


class ScanUnavailable(RuntimeError):
    """Tesseract (or PyMuPDF) is not installed where this runs."""


@dataclass
class Found:
    kind: str  # control_no | amount | truck | tin | invoice_no | phone
    value: str | float
    raw: str
    page: int = 0
    box: list[float] | None = None  # x, y, w, h as fractions of the page
    labelled: bool = False  # an amount next to Total/Amount/TZS …
    fixes: int = 0  # look-alike characters corrected


@dataclass
class ScanResult:
    engine: str  # pdf-text | tesseract | pdf-text+tesseract | xlsx | none
    text: str = ""
    confidence: float = 0.0
    pages: int = 0
    rotation: int = 0
    found: list[Found] = field(default_factory=list)
    digit_runs: list[str] = field(default_factory=list)
    reads: int = 1
    sheet: dict[str, Any] | None = None
    error: str | None = None
    version: int = SCAN_VERSION

    def values(self, kind: str) -> list:
        seen: list = []
        for f in self.found:
            if f.kind == kind and f.value not in seen:
                seen.append(f.value)
        return seen

    def to_doc(self) -> dict[str, Any]:
        doc = asdict(self)
        doc["trucks"] = self.values("truck")
        doc["amounts"] = self.values("amount")
        doc["control_nos"] = self.values("control_no")
        doc["tins"] = self.values("tin")
        doc["invoice_nos"] = self.values("invoice_no")
        doc["phones"] = self.values("phone")
        doc["text"] = self.text[:20_000]
        doc["outcome"] = self.outcome()
        return doc

    def outcome(self) -> str:
        """``read`` | ``unclear`` | ``not_read`` | ``failed`` (before the check).

        ``unclear`` and ``not_read`` mean: leave it to the desk. ``check_scan``
        lifts ``unclear`` to ``read`` when the day's payments confirm a value.
        """
        if self.error:
            return "failed"
        useful = any(f.kind in {"control_no", "amount", "truck"} for f in self.found)
        if not useful:
            return "not_read" if self.engine != "xlsx" else "read"
        if self.engine == "tesseract" and self.confidence < _CLEAR_CONFIDENCE:
            return "unclear"
        return "read"


# ------------------------------------------------------------------ engine


def configure_tesseract() -> str:
    """Path of the Tesseract binary (FleetDesk lookup), or ``ScanUnavailable``."""
    try:
        import pytesseract
    except ImportError as exc:
        raise ScanUnavailable("pytesseract is not installed") from exc
    if shutil.which("tesseract"):
        return "tesseract"
    for candidate in (
        Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe"),
        Path(r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"),
    ):
        if candidate.is_file():
            pytesseract.pytesseract.tesseract_cmd = str(candidate)
            return str(candidate)
    raise ScanUnavailable("Tesseract OCR is not installed")


def preprocess(img):
    """Receipt Sorter preprocess, with the upscale small screenshots need."""
    from PIL import Image, ImageEnhance, ImageOps

    g = ImageOps.grayscale(img)
    g = ImageOps.autocontrast(g)
    g = ImageEnhance.Contrast(g).enhance(1.35)
    g = ImageEnhance.Sharpness(g).enhance(1.15)
    long_edge = max(g.size)
    if long_edge < _MIN_LONG_EDGE:
        scale = min(3.0, _MIN_LONG_EDGE / long_edge)
    elif long_edge > _MAX_LONG_EDGE:
        scale = _MAX_LONG_EDGE / long_edge
    else:
        scale = 1.0
    if scale != 1.0:
        g = g.resize(
            (int(g.width * scale), int(g.height * scale)), Image.Resampling.LANCZOS
        )
    return g


def _osd_rotation(img) -> int | None:
    import pytesseract

    try:
        osd = pytesseract.image_to_osd(img)
    except Exception:  # noqa: BLE001 - too little text to decide
        return None
    m = re.search(r"Rotate:\s*(\d+)", osd)
    return int(m.group(1)) % 360 if m else None


@dataclass
class _Word:
    text: str
    x: int
    y: int
    w: int
    h: int
    line: tuple


@dataclass
class _Page:
    words: list[_Word]
    width: int
    height: int
    confidence: float
    sure_words: int = 0  # words of 3+ characters read with confidence >= 70
    # How this page sits on the original image: crop (fractions x0, y0, x1,
    # y1) then a clockwise turn, so boxes can be drawn on the original.
    crop: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    turn: int = 0

    def to_original(self, box: list[float]) -> list[float]:
        u, v, w, h = box
        corners = [(u, v), (u + w, v + h)]
        mapped = []
        for cu, cv in corners:
            if self.turn == 90:
                x, y = cv, 1 - cu
            elif self.turn == 180:
                x, y = 1 - cu, 1 - cv
            elif self.turn == 270:
                x, y = 1 - cv, cu
            else:
                x, y = cu, cv
            x0, y0, x1, y1 = self.crop
            mapped.append((x0 + x * (x1 - x0), y0 + y * (y1 - y0)))
        xs = [m[0] for m in mapped]
        ys = [m[1] for m in mapped]
        return [
            round(min(xs), 4),
            round(min(ys), 4),
            round(max(xs) - min(xs), 4),
            round(max(ys) - min(ys), 4),
        ]

    def lines(self) -> list[list[_Word]]:
        grouped: dict[tuple, list[_Word]] = {}
        for w in self.words:
            grouped.setdefault(w.line, []).append(w)
        return list(grouped.values())

    def text(self) -> str:
        return "\n".join(" ".join(w.text for w in line) for line in self.lines())

    def alpha(self) -> int:
        return sum(1 for w in self.words for c in w.text if c.isalnum())


def _ocr_page(img) -> _Page:
    import pytesseract

    data = pytesseract.image_to_data(
        img, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT
    )
    words: list[_Word] = []
    confs: list[float] = []
    sure = 0
    for i, raw in enumerate(data.get("text") or []):
        t = (raw or "").strip()
        if not t:
            continue
        try:
            c = float(data["conf"][i])
        except (TypeError, ValueError):
            c = -1
        if c >= 0:
            confs.append(c)
        if c >= 70 and sum(ch.isalnum() for ch in t) >= 3:
            sure += 1
        words.append(
            _Word(
                t,
                int(data["left"][i]),
                int(data["top"][i]),
                int(data["width"][i]),
                int(data["height"][i]),
                (data["block_num"][i], data["par_num"][i], data["line_num"][i]),
            )
        )
    return _Page(
        words, img.width, img.height, sum(confs) / len(confs) if confs else 0.0, sure
    )


def _page_score(page: _Page) -> float:
    # Words read with confidence decide; on a poor photo the average
    # confidence is about the same at every turn.
    return page.sure_words + page.confidence / 10.0


def _upright(base, crop=(0.0, 0.0, 1.0, 1.0)) -> _Page:
    """Best turn of one prepared image: OSD angle first, others if poor."""
    angle = _osd_rotation(base)
    order = [0, 90, 270, 180]
    if angle in order:
        order.remove(angle)
        order.insert(0, angle)
    best: _Page | None = None
    for i, a in enumerate(order):
        turned = base if a == 0 else base.rotate(-a, expand=True)
        page = _ocr_page(turned)
        page.crop, page.turn = crop, a
        if best is None or _page_score(page) > _page_score(best):
            best = page
        # A clear read at the first angle is the norm; only poor reads try
        # the other turns (Receipt Sorter rule).
        if i == 0 and page.confidence >= 55 and page.alpha() >= 80:
            break
        if i >= 1 and best.confidence >= 60:
            break
    assert best is not None
    return best


def _longest_run(flags: list[bool]) -> tuple[int, int] | None:
    best, start = None, None
    for i, on in enumerate(flags + [False]):
        if on and start is None:
            start = i
        elif not on and start is not None:
            if best is None or i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    return best


def _paper_box(img) -> tuple[int, int, int, int] | None:
    """The white sheet in a phone photo (bright, colourless pixels).

    Columns, then rows, that are mostly sheet: the longest solid run wins,
    so a bright patch on the seat or table beside the bill is left out.
    """
    from PIL import Image, ImageChops, ImageFilter

    small = img.copy()
    small.thumbnail((400, 400))
    _, sat, val = small.convert("HSV").split()
    mask = ImageChops.multiply(
        Image.eval(sat, lambda x: 255 if x < 60 else 0),
        Image.eval(val, lambda x: 255 if x > 140 else 0),
    ).filter(ImageFilter.MedianFilter(5))
    w, h = mask.size
    px = mask.load()
    cols = [sum(1 for y in range(h) if px[x, y]) / h > 0.35 for x in range(w)]
    xr = _longest_run(cols)
    if xr is None:
        return None
    rows = [
        sum(1 for x in range(xr[0], xr[1]) if px[x, y]) / max(1, xr[1] - xr[0]) > 0.5
        for y in range(h)
    ]
    yr = _longest_run(rows)
    if yr is None:
        return None
    fx, fy = img.width / w, img.height / h
    pad = 0.01
    x0 = max(0, int((xr[0] - pad * w) * fx))
    x1 = min(img.width, int((xr[1] + pad * w) * fx))
    y0 = max(0, int((yr[0] - pad * h) * fy))
    y1 = min(img.height, int((yr[1] + pad * h) * fy))
    if (x1 - x0) * (y1 - y0) < 0.15 * img.width * img.height:
        return None
    return x0, y0, x1, y1


def _local_threshold(gray, radius: int, offset: int = 10):
    """Black text on white, judged against the local background (no OpenCV)."""
    from PIL import Image, ImageChops, ImageFilter

    blur = gray.filter(ImageFilter.BoxBlur(radius))
    return Image.eval(ImageChops.subtract(blur, gray), lambda d: 0 if d > offset else 255)


def ocr_image(img) -> list[_Page]:
    """Pages read from one image, best first.

    Screenshots read cleanly in one pass. A poor read (a phone photo of a
    paper bill) is read again from the sheet alone, thresholded at two
    sizes; every read is kept so the guided check sees all digits.
    """
    from PIL import Image, ImageOps

    rgb = img.convert("RGB")
    first = _upright(preprocess(rgb))
    if first.confidence >= 55:
        return [first]
    box = _paper_box(rgb) or (0, 0, rgb.width, rgb.height)
    sheet = ImageOps.grayscale(rgb.crop(box))
    crop = (box[0] / rgb.width, box[1] / rgb.height, box[2] / rgb.width, box[3] / rgb.height)
    pages = [first]
    angle: int | None = None
    # Sizes and thresholds that, between them, read faint bills and thermal
    # receipts (each of the test photos needed a different one).
    for target, offset, div in _PHOTO_READS:
        scale = target / max(sheet.size)
        g = sheet.resize(
            (int(sheet.width * scale), int(sheet.height * scale)), Image.Resampling.LANCZOS
        )
        binary = _local_threshold(g, max(8, target // div), offset)
        if angle is None:
            # Photos arrive upright after EXIF in most cases: try as-is and
            # the OSD guess, keep the turn with more confident words.
            tries = [0]
            guess = _osd_rotation(binary)
            if guess not in (None, 0):
                tries.append(guess)
            best = None
            for a in tries:
                page = _ocr_page(binary if a == 0 else binary.rotate(-a, expand=True))
                page.crop, page.turn = crop, a
                if best is None or _page_score(page) > _page_score(best):
                    best = page
            assert best is not None
            angle = best.turn
            pages.append(best)
            continue
        page = _ocr_page(binary if angle == 0 else binary.rotate(-angle, expand=True))
        page.crop, page.turn = crop, angle
        pages.append(page)
    return sorted(pages, key=_page_score, reverse=True)


# ------------------------------------------------------------- extraction


def _box(words: list[_Word], page: _Page) -> list[float]:
    x0 = min(w.x for w in words)
    y0 = min(w.y for w in words)
    x1 = max(w.x + w.w for w in words)
    y1 = max(w.y + w.h for w in words)
    return page.to_original(
        [x0 / page.width, y0 / page.height, (x1 - x0) / page.width, (y1 - y0) / page.height]
    )


def _digits_fixed(token: str) -> tuple[str, int]:
    out, fixes = [], 0
    for ch in token:
        if ch.isdigit():
            out.append(ch)
        elif ch in _TO_DIGIT:
            out.append(_TO_DIGIT[ch])
            fixes += 1
        else:
            out.append(ch)
    return "".join(out), fixes


def _coerce(chars: str, fix: dict[str, str], ok) -> tuple[str, int] | None:
    out, fixes = [], 0
    for ch in chars:
        if ok(ch):
            out.append(ch)
        elif ch in fix:
            out.append(fix[ch])
            fixes += 1
        else:
            return None
    return "".join(out), fixes


def plate_candidates(raw: str, *, max_fixes: int = 1) -> list[tuple[str, int]]:
    """Tanzanian plates (T + 3 digits + 3 letters) an OCR token may be.

    FleetDesk repair of look-alikes, best first as ``(plate, fixes)``.
    """
    token = re.sub(r"[^A-Z0-9|!$]", "", (raw or "").upper())
    if len(token) != 7:
        return []
    lead = _coerce(token[0], {"7": "T", "1": "T"}, lambda c: c == "T")
    digits = _coerce(token[1:4], _TO_DIGIT, str.isdigit)
    letters = _coerce(token[4:], _TO_LETTER, str.isalpha)
    if lead is None or digits is None or letters is None:
        return []
    # "10.00 USD" must not become T000USD.
    if digits[0] == "000" or letters[0] in _CURRENCIES:
        return []
    fixes = lead[1] + digits[1] + letters[1]
    if fixes > max_fixes:
        return []
    return [(f"T{digits[0]}{letters[0]}", fixes)]


def _line_tokens(line: list[_Word]) -> Iterable[tuple[str, list[_Word]]]:
    """Each word, and each pair of neighbours joined (``T908 EQC``)."""
    for i, w in enumerate(line):
        for part in re.split(r"[/,;]", w.text):
            if part:
                yield part, [w]
        if i + 1 < len(line):
            yield w.text + line[i + 1].text, [w, line[i + 1]]


def extract(pages: list[_Page]) -> tuple[list[Found], list[str]]:
    found: list[Found] = []
    runs: list[str] = []
    seen: set[tuple] = set()

    def add(f: Found) -> None:
        key = (f.kind, f.value, f.page)
        if key in seen:
            return
        seen.add(key)
        found.append(f)

    for pno, page in enumerate(pages):
        for line in page.lines():
            line_text = " ".join(w.text for w in line)
            for tok in re.findall(r"\d[\d,.]{3,}\d", line_text):
                plain = re.sub(r"[,.]", "", tok)
                if 4 <= len(plain) <= 9:
                    runs.append("#" + plain)
            labelled_line = bool(_AMOUNT_LABEL.search(line_text))
            for w in line:
                fixed, fixes = _digits_fixed(w.text)
                for run in _DIGIT_RUN.findall(fixed):
                    runs.append(run)
                    if _CONTROL.fullmatch(run):
                        add(Found("control_no", run, w.text, pno, _box([w], page), fixes=fixes))
                    phone = norm_phone(run)
                    if phone and len(run) in (10, 12):
                        add(Found("phone", phone, w.text, pno, _box([w], page)))
                for m in _AMOUNT.finditer(w.text):
                    raw = m.group(1)
                    norm = raw.replace(",", "")
                    if norm.count(".") > 1 or re.fullmatch(r"\d{1,3}(\.\d{3})+", raw):
                        norm = raw.replace(".", "").replace(",", "")
                    try:
                        value = to_number(norm)
                    except ValueError:
                        continue
                    if 1_000 <= value < 1_000_000_000:
                        add(
                            Found(
                                "amount", value, raw, pno, _box([w], page),
                                labelled=labelled_line,
                            )
                        )
            # Digits a photo split with spaces ("991 680 565 353").
            group: list[_Word] = []
            for w in line + [None]:  # type: ignore[list-item]
                digitish = w is not None and re.fullmatch(r"[0-9OolISsB]{2,}", w.text) and any(
                    c.isdigit() for c in w.text
                )
                if digitish:
                    group.append(w)
                    continue
                if len(group) >= 2:
                    joined, fixes = _digits_fixed("".join(g.text for g in group))
                    if joined.isdigit() and 9 <= len(joined) <= 14:
                        runs.append(joined)
                        if _CONTROL.fullmatch(joined):
                            add(Found("control_no", joined, " ".join(g.text for g in group),
                                      pno, _box(group, page), fixes=fixes))
                group = []
            if labelled_line:
                for w in line:
                    m = _PLAIN_AMOUNT.fullmatch(w.text.strip(":;.,"))
                    if m and not 1990 <= int(m.group(0)) <= 2099:
                        add(Found("amount", float(m.group(0)), w.text, pno, _box([w], page),
                                  labelled=True))
            for plate in trucks_in(line_text):  # exact Tanzanian, MC and Kenyan plates
                hit = [w for w in line if w.text.upper().replace("-", "") in plate] or line
                add(Found("truck", plate, plate, pno, _box(hit, page)))
            for token, words in _line_tokens(line):
                for plate, fixes in plate_candidates(token):
                    add(Found("truck", plate, token, pno, _box(words, page), fixes=fixes))
            for m in _TIN.finditer(line_text):
                add(Found("tin", m.group(1).replace("-", ""), m.group(1), pno))
            for m in _TIN_LABEL.finditer(line_text):
                add(Found("tin", m.group(1), m.group(0), pno))
            for m in _INVOICE.finditer(line_text):
                value = (m.group(1) or m.group(2) or "").upper()
                if value and not value.isdigit():
                    hit = [w for w in line if value.lower() in w.text.lower()] or line
                    add(Found("invoice_no", value, m.group(0), pno, _box(hit, page)))
    found.sort(key=lambda f: (f.kind != "amount", not f.labelled, -(f.value if isinstance(f.value, float) else 0)))
    return found, list(dict.fromkeys(runs))


# ------------------------------------------------------------- file types


def scan_image(content: bytes) -> ScanResult:
    from PIL import Image, ImageOps

    configure_tesseract()
    img = Image.open(io.BytesIO(content))
    img = ImageOps.exif_transpose(img)
    pages = ocr_image(img)
    found, runs = merge_reads(pages)
    best = pages[0]
    return ScanResult(
        engine="tesseract",
        text=best.text(),
        confidence=round(best.confidence, 1),
        pages=1,
        rotation=best.turn,
        found=found,
        digit_runs=runs,
        reads=len(pages),
    )


def merge_reads(pages: list[_Page]) -> tuple[list[Found], list[str]]:
    """Values from several reads of one image (best read first).

    Control numbers, trucks and the rest are kept from every read (the
    guided check sorts out noise); an amount from an extra read is kept only
    when labelled or read twice, so a stray number cannot match a bill.
    """
    found, runs = extract([pages[0]])
    if len(pages) == 1:
        return found, runs
    have = {(f.kind, f.value) for f in found}
    extra_amounts: dict[float, list[Found]] = {}
    for page in pages[1:]:
        more, more_runs = extract([page])
        runs += [r for r in more_runs if r not in runs]
        for f in more:
            if f.kind == "amount":
                extra_amounts.setdefault(float(f.value), []).append(f)
            elif (f.kind, f.value) not in have:
                have.add((f.kind, f.value))
                found.append(f)
    for value, hits in extra_amounts.items():
        if ("amount", value) in have:
            continue
        if len(hits) >= 2 or any(h.labelled for h in hits):
            have.add(("amount", value))
            found.append(hits[0])
    return found, runs


def _text_layer_page(page) -> _Page:
    """PyMuPDF words as a page (no OCR)."""
    rect = page.rect
    words = [
        _Word(t, int(x0), int(y0), max(1, int(x1 - x0)), max(1, int(y1 - y0)), (b, ln, 0))
        for x0, y0, x1, y1, t, b, ln, _ in page.get_text("words")
    ]
    return _Page(words, max(1, int(rect.width)), max(1, int(rect.height)), 100.0)


def scan_pdf(content: bytes) -> ScanResult:
    try:
        import fitz
    except ImportError as exc:
        raise ScanUnavailable("PyMuPDF is not installed") from exc
    from PIL import Image

    pages: list[_Page] = []
    engines: set[str] = set()
    confs: list[float] = []
    with fitz.open(stream=content, filetype="pdf") as doc:
        count = doc.page_count
        for index in range(min(count, _PDF_MAX_PAGES)):
            pdf_page = doc[index]
            layer = _text_layer_page(pdf_page)
            if layer.alpha() >= _SOLID_TEXT_LAYER:
                pages.append(layer)
                engines.add("pdf-text")
                continue
            configure_tesseract()
            long_pt = max(float(pdf_page.rect.width), float(pdf_page.rect.height), 1.0)
            zoom = min(3.0, _MAX_LONG_EDGE / long_pt)
            pix = pdf_page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            img = Image.open(io.BytesIO(pix.tobytes("png")))
            page = ocr_image(img)[0]
            pages.append(page)
            confs.append(page.confidence)
            engines.add("tesseract")
    found, runs = extract(pages)
    return ScanResult(
        engine="+".join(sorted(engines)) or "none",
        text="\n\f\n".join(p.text() for p in pages),
        confidence=round(sum(confs) / len(confs), 1) if confs else 100.0,
        pages=count,
        found=found,
        digit_runs=runs,
    )


def scan_sheet(content: bytes) -> ScanResult:
    """Excel attachment: rows, numeric column sums and any trucks/amounts."""
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    summary: dict[str, Any] = {"sheets": []}
    lines: list[str] = []
    try:
        for ws in wb.worksheets[:5]:
            rows = 0
            sums: dict[str, float] = {}
            headers: list[str] = []
            for r, row in enumerate(ws.iter_rows(values_only=True)):
                if r > 5000:
                    break
                cells = ["" if v is None else str(v).strip() for v in row]
                if not any(cells):
                    continue
                if not headers and sum(1 for c in cells if c and not _is_number(c)) >= 2:
                    headers = [c or f"col{i + 1}" for i, c in enumerate(cells)]
                    lines.append(" | ".join(cells))
                    continue
                rows += 1
                lines.append(" | ".join(cells))
                for i, v in enumerate(row):
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        name = headers[i] if i < len(headers) else f"col{i + 1}"
                        sums[name] = sums.get(name, 0.0) + float(v)
            summary["sheets"].append(
                {"name": ws.title, "rows": rows, "headers": headers, "sums": sums}
            )
    finally:
        wb.close()
    text = "\n".join(lines)
    words = [
        _Word(tok, 0, 0, 1, 1, (n, 0, 0))
        for n, line in enumerate(lines)
        for tok in line.replace("|", " ").split()
    ]
    found, runs = extract([_Page(words, 1, 1, 100.0)])
    for f in found:
        f.box = None
    return ScanResult(
        engine="xlsx", text=text, confidence=100.0, pages=len(summary["sheets"]),
        found=found, digit_runs=runs, sheet=summary,
    )


def _is_number(text: str) -> bool:
    try:
        float(text.replace(",", ""))
    except ValueError:
        return False
    return True


def scan_file(content: bytes, extension: str) -> ScanResult:
    ext = (extension or "").lower().lstrip(".")
    try:
        if ext in {"jpg", "jpeg", "png", "webp", "bmp", "gif", "tif", "tiff"}:
            return scan_image(content)
        if ext == "pdf":
            return scan_pdf(content)
        if ext in {"xlsx", "xlsm"}:
            return scan_sheet(content)
    except ScanUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001 - a broken file must not stop the queue
        return ScanResult(engine="none", error=f"{type(exc).__name__}: {exc}"[:300])
    return ScanResult(engine="none", error=f"not scanned: .{ext or '?'}")


# --------------------------------------------------------- guided check


@dataclass
class Candidates:
    """What the day's payments and bills say, to check a scan against."""

    control_nos: set[str] = field(default_factory=set)
    amounts: set[float] = field(default_factory=set)
    trucks: set[str] = field(default_factory=set)
    # Amounts of the payment or bill carrying a control number / truck.
    by_control: dict[str, set[float]] = field(default_factory=dict)
    by_truck: dict[str, set[float]] = field(default_factory=dict)

    def add(self, *, amount=None, controls=(), trucks=()) -> None:
        if amount:
            self.amounts.add(float(amount))
        for c in controls:
            if c:
                self.control_nos.add(str(c))
                if amount:
                    self.by_control.setdefault(str(c), set()).add(float(amount))
        for t in trucks:
            if t:
                self.trucks.add(t)
                if amount:
                    self.by_truck.setdefault(t, set()).add(float(amount))


def _within_one_edit(want: str, read: str) -> bool:
    """``want`` is in ``read`` with one wrong, missing or extra digit."""
    if len(want) < 4:
        return want == read
    if _edit1(want, read):
        return True
    for size in (len(want) - 1, len(want), len(want) + 1):
        for i in range(0, max(0, len(read) - size) + 1):
            if len(read) > size and _edit1(want, read[i:i + size]):
                return True
    return False


def _near(read: Iterable[str], want: str, exact: set[str]) -> str | None:
    """The one read value that is one character from ``want``.

    A read value that is itself a candidate is never bent onto another
    candidate, and two equally near reads mean no answer.
    """
    near = {r for r in read if r not in exact and _one_off(r, want)}
    return near.pop() if len(near) == 1 else None


def check_scan(scan: dict[str, Any], cands: Candidates) -> dict[str, Any]:
    """Values of the scan that agree with the day's payments and bills.

    Exact agreement first. A control number or truck may be one character
    off (``fixed``) when no exact read explains it; an amount may be one
    digit off only on a file whose control number already agreed.
    """
    out: dict[str, Any] = {"control_nos": [], "amounts": [], "trucks": []}
    runs = list(dict.fromkeys(
        [str(r) for r in scan.get("digit_runs") or [] if not str(r).startswith("#")]
        + [str(c) for c in scan.get("control_nos") or []]
    ))
    exact_controls = {w for w in cands.control_nos if any(w in r for r in runs)}
    for want in sorted(cands.control_nos):
        if want in exact_controls:
            out["control_nos"].append({"value": want, "read": want, "fixed": False})
            continue
        near = _near(runs, want, set(cands.control_nos))
        if near:
            out["control_nos"].append({"value": want, "read": near, "fixed": True})

    read_trucks = set(scan.get("trucks") or [])
    for want in sorted(cands.trucks):
        if want in read_trucks:
            out["trucks"].append({"value": want, "read": want, "fixed": False})
            continue
        near = _near(read_trucks, want, set(cands.trucks))
        if near:
            out["trucks"].append({"value": want, "read": near, "fixed": True})

    read_amounts = {float(a) for a in scan.get("amounts") or []}
    cand_amounts = {float(a) for a in cands.amounts}
    for want in sorted(cand_amounts):
        if want in read_amounts:
            out["amounts"].append({"value": want, "read": want, "fixed": False})
    # One edit away, but only for the amount of the payment or bill whose
    # control number this file already showed.
    # (A truck has many bills, a mileage and a parking slip alike, so it
    # ties no amount; a control number belongs to one bill.)
    tied: set[float] = set()
    for c in out["control_nos"]:
        tied |= cands.by_control.get(c["value"], set())
    numbers = [r[1:] for r in scan.get("digit_runs") or [] if str(r).startswith("#")]
    numbers += [f"{a:.0f}" for a in read_amounts]
    have = {a["value"] for a in out["amounts"]}
    for want in sorted(tied - have):
        w = f"{want:.0f}"
        hit = next((n for n in numbers if _within_one_edit(w, n)), None)
        if hit is not None:
            out["amounts"].append({"value": want, "read": hit, "fixed": hit != w})
    out["matched"] = bool(out["control_nos"] or out["amounts"] or out["trucks"])
    outcome = scan.get("outcome") or "read"
    if outcome == "unclear" and out["matched"]:
        outcome = "read"
    out["outcome"] = outcome
    out["needs_you"] = outcome in {"unclear", "not_read", "failed"}
    out["note"] = OUTCOME_NOTES[outcome]
    return out


OUTCOME_NOTES = {
    "read": "",
    "unclear": "Unclear: check by hand",
    "not_read": "Not read: check by hand",
    "failed": "Could not open: check by hand",
}
