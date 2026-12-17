"""Petty Cash WhatsApp analyzer (prototype v2).

Inputs : Android export folder (txt + media) and any number of web chat.md exports
         (the web exports carry quoted-reply links; Android carries full history + media).
Output : Excel workbook with Summary / Bills / Payments / Exceptions / Sequence / Media / Trucks.

usage: python pc_analyze.py OUT.xlsx ANDROID_DIR [WEB_MD ...] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
"""
import re, sys, os, glob, hashlib
sys.stdout.reconfigure(encoding="utf-8")
from datetime import datetime, date, timedelta
from collections import defaultdict, Counter
from rapidfuzz import fuzz

args = [a for a in sys.argv[1:]]
d_from = d_to = None
if "--from" in args: i = args.index("--from"); d_from = date.fromisoformat(args[i+1]); del args[i:i+2]
if "--to" in args: i = args.index("--to"); d_to = date.fromisoformat(args[i+1]); del args[i:i+2]
OUT, ANDROID, WEBS = args[0], args[1], args[2:]

JUNK = dict.fromkeys(map(ord, "\u200e\u200f\u2068\u2069\ufeff"), None)
def clean(s): return s.replace("\u202f", " ").replace("\u00a0", " ").translate(JUNK)
def num(s): return float(str(s).replace(",", "").rstrip("."))
def norm_phone(p):
    d = re.sub(r"\D", "", p or "")
    if d.startswith("255"): d = d[3:]
    if d.startswith("0"): d = d[1:]
    return d if len(d) == 9 and d[0] in "67" else None
def squash(s): return re.sub(r"\s+", " ", s or "").strip()

# ------------------------------------------------------------------ 1. Android txt
txt = glob.glob(os.path.join(ANDROID, "*.txt"))[0]
LINE = re.compile(r"^(\d{1,2}/\d{1,2}/\d{2}), (\d{1,2}:\d{2})\s*([AP]M) - (.*)$")
ATT = re.compile(r"^(.+?\.(?:jpe?g|png|webp|pdf|xlsx?|docx?|mp4|opus|csv)) \(file attached\)$", re.I)
msgs = []
for raw in open(txt, encoding="utf-8"):
    line = clean(raw.rstrip("\n"))
    m = LINE.match(line)
    if m:
        dt = datetime.strptime(f"{m[1]} {m[2]} {m[3]}", "%m/%d/%y %I:%M %p")
        rest = m[4]
        if ": " not in rest:   # system line
            msgs.append(None); continue
        sender, body = rest.split(": ", 1)
        msgs.append({"dt": dt, "sender": sender.strip(), "lines": [body]})
    elif msgs and msgs[-1] is not None:
        msgs[-1]["lines"].append(line)
msgs = [m for m in msgs if m]
for i, m in enumerate(msgs):
    m["id"] = f"M{i:05d}"
    lines, files = [], []
    for ln in m["lines"]:
        a = ATT.match(ln.strip())
        if a: files.append(a[1]); continue
        lines.append(ln)
    body = "\n".join(lines).strip()
    m["edited"] = "<This message was edited>" in body
    body = body.replace("<This message was edited>", "").strip()
    m["deleted"] = bool(re.fullmatch(r"(This message was deleted|You deleted this message)\.?", body))
    m["media_omitted"] = "<Media omitted>" in body
    m["files"], m["body"], m["quote"] = files, body, None
    del m["lines"]

# ------------------------------------------------------------------ 2. Web md (quoted replies)
def parse_md(path):
    out, day = [], None
    hdr = re.compile(r"^\[(\d{1,2}):(\d{2})\] \*\*(.+?):\*\*\s?(.*)$")
    for line in open(path, encoding="utf-8").read().splitlines():
        line = clean(line)
        d = re.match(r"^## (\d{1,2} \w+ \d{4})$", line)
        if d: day = datetime.strptime(d[1], "%d %B %Y"); continue
        h = hdr.match(line)
        if h:
            out.append({"dt": day.replace(hour=int(h[1]), minute=int(h[2])), "sender": h[3], "lines": [h[4]]}); continue
        if out and line != "---": out[-1]["lines"].append(line)
    for m in out:
        raw = "\n".join(m["lines"]).strip(); q = None
        if raw.startswith("> _"):
            ql, rest, inq = [], [], True
            for ln in raw.splitlines():
                if inq:
                    ql.append(ln)
                    if ln.rstrip().endswith("_"): inq = False
                else: rest.append(ln)
            qt = "\n".join(ql)[3:].rstrip()[:-1]
            qs, _, qb = qt.partition(": ")
            q = {"sender": qs, "body": re.sub(r"^(Image|Document|Video|Sticker): ", "", qb)}
            raw = "\n".join(rest).strip()
        m["quote"] = q
        m["body"] = re.sub(r"^\[(Image|Document|Forwarded|Video)\]\s*", "", raw)
    return out

web_quotes = 0
by_slot = defaultdict(list)
for m in msgs: by_slot[(m["dt"], m["sender"])].append(m)
for wp in WEBS:
    for w in parse_md(wp):
        if not w["quote"]: continue
        cands = by_slot.get((w["dt"], w["sender"]), [])
        if not cands: continue
        best = max(cands, key=lambda c: fuzz.partial_ratio(squash(w["body"])[:80], squash(c["body"])[:200]))
        if fuzz.partial_ratio(squash(w["body"])[:80], squash(best["body"])[:200]) >= 80 and not best["quote"]:
            best["quote"] = w["quote"]; web_quotes += 1

if d_from or d_to:
    msgs = [m for m in msgs if (not d_from or m["dt"].date() >= d_from) and (not d_to or m["dt"].date() <= d_to)]

# ------------------------------------------------------------------ 3. Payment confirmations
NOTUM = r"(?:(?!Umetuma|Zoezi la|Accepted\.|Confirmed\.).)"
PAY = [
 ("SELCOM", re.compile(r"(?P<ref>[A-Z0-9]{8,12}) (?:Accepted|Confirmed)\. You have (?P<verb>sent|paid) TZS (?P<amt>[\d,]+(?:\.\d+)?) to (?P<name>.+?) - (?:(?P<net>[^()\n]+?) \()?(?P<acct>\d[\dA-Z]{5,})\)? on (?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\.(?P<tail>" + NOTUM + r"{0,220})", re.S)),
 ("SELCOM-WALLET", re.compile(r"Zoezi la kuweka fedha kwa (?P<name>.+?), (?P<acct>\d+) limefanikiwa\. Kiasi Tsh (?P<amt>[\d,]+)\.(?:\s*Mrejaa\s*T?s?h?\s*(?P<comm>[\d,]+)?\.?)?" + NOTUM + r"*?\w*\s?No:\s*(?P<ref>\d{10,})\.?\s*(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d)?", re.S)),
 ("MIXX", re.compile(r"Umetuma kikamilifu TSh (?P<amt>[\d,]+) kwenda kwa (?P<net>\w+) (?P<name>.+?)-(?P<acct>\d{9,12})\. Jumla ya makato TSh (?P<fee>[\d,]+)" + NOTUM + r"*?[Nn]amba ya muamala: (?P<ref>\d+)\.(?:" + NOTUM + r"*?(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?", re.S)),
 ("MIXX", re.compile(r"Umetuma TSh (?P<amt>[\d,]+) kwenda kwa mpokeaji wa (?P<net>\w+) (?P<name>.+?) - (?P<acct>\d{9,12})\. Ada TSh (?P<fee>[\d,]+)\.(?:" + NOTUM + r"*?Muamala: (?P<ref>\d+)\.)?(?:\s*(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?", re.S)),
 ("AGENT-CI", re.compile(r"Umetuma TSh (?P<amt>[\d,]+) kwenda (?P<acct>\d{9,12}) (?P<name>.+?)(?:,|\s{2,}|\. )" + NOTUM + r"*?(?:ni (?P<comm>[\d\.,]+)\.\s*)?Maumala:\s*(?P<ref>[\w\.]+)", re.S)),
 ("MIXX", re.compile(r"Umetuma TSh (?P<amt>[\d,]+) kwenda kwa (?P<acct>\d{9,12}) - (?P<name>.+?)\. Jumla ya Makato TSh (?P<fee>[\d,]+)" + NOTUM + r"*?Kumbukumbu no\.?:\s*(?P<ref>\d+)", re.S)),
 ("GEPG-BILL", re.compile(r"(?:GEPG Payment (?P<name>.+?) Payer .+?)?Control#\s*(?P<acct>\d{9,14})\s*(?:Amount|Amt) TZS (?P<amt>[\d,]+)(?P<verb>)(?:" + NOTUM + r"*?(?:Receipt|Ref)\w*[#:]?\s*(?P<ref>[\w\-]+))?", re.S)),
 ("MIXX", re.compile(r"Umetuma TSh (?P<amt>[\d,]+) kwenda (?P<acct>\d{9,12}),\s*(?P<name>[^.\n]+)\.\s*Ada" + NOTUM + r"*?\(Ada (?P<fee>[\d,\.]+)" + NOTUM + r"*?TID:\s*(?P<ref>[\w\.]+)", re.S)),
 ("MIXX-BILL", re.compile(r"Malipo yamekamilika,? Kiasi TSh (?P<amt>[\d,]+) kwenda (?P<name>.+?)\. Namba ya malipo: (?P<acct>\d{9,14})(?P<verb>)(?:" + NOTUM + r"*?(?:Kumbukumbu|[Mm]uamala|Risiti)[^:]*:\s*(?P<ref>[\w\.\-]+))?(?:" + NOTUM + r"*?(?P<ts>\d\d/\d\d/\d\d \d\d:\d\d))?", re.S)),
]
TRUCK = re.compile(r"\b(T[ -]?\d{3}[ -]?[A-Z]{3}|MC[ -]?\d{3}[ -]?[A-Z]{3}|K[A-Z]{2}[ -]?\d{3}[ -]?[A-Z]?)\b")
def trucks_in(s): return sorted({re.sub(r"[ -]", "", t) for t in TRUCK.findall(s.upper())})

payments = []
pay_msg_ids = set()
for m in msgs:
    spans = []
    for kind, rx in PAY:
        for x in rx.finditer(m["body"]):
            if any(a <= x.start() < b for a, b in spans): continue
            spans.append((x.start(), x.end()))
            g = x.groupdict(); tail = g.get("tail") or ""
            seq = re.search(r"Transaction (\d+) of (\d+)", tail)
            fee = re.search(r"Total charges TZS ([\d,\.]+)", tail)
            tips = re.search(r"TIPS reference (\w+)", tail)
            ts = g.get("ts")
            if ts:
                ts = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S") if "-" in ts else datetime.strptime(ts, "%d/%m/%y %H:%M")
            acct = g["acct"]; phone = norm_phone(acct)
            ref = g.get("ref") or ("NOREF-" + hashlib.md5(f"{g['amt']}{acct}{ts or m['dt']}".encode()).hexdigest()[:8])
            payments.append({
                "pid": ref, "msg": m["id"], "dt": m["dt"], "txn_time": ts or m["dt"], "payer": m["sender"],
                "channel": kind + ("-BILL" if g.get("verb") == "paid" and not kind.endswith("BILL") else ""), "amount": num(g["amt"]),
                "fee": num(g["fee"]) if g.get("fee") else (num(fee[1]) if fee else 0.0),
                "commission": num(g["comm"]) if g.get("comm") else 0.0,
                "payee": squash(g.get("name") or "GePG bill"), "network": squash(g.get("net") or ""), "acct": acct, "phone": phone,
                "control_no": acct if g.get("verb") == "paid" or kind.endswith("BILL") else None,
                "seq": int(seq[1]) if seq else None, "seq_of": int(seq[2]) if seq else None,
                "tips": tips[1] if tips else None, "ref_missing": not g.get("ref"),
                "msg_trucks": trucks_in(m["body"][:x.start()] or m["body"].split("\n")[0]),
            })
    if spans: pay_msg_ids.add(m["id"])

# unparsed money confirmations (for parser improvement / manual review)
unparsed = [m for m in msgs if m["id"] not in pay_msg_ids and re.search(r"(Accepted|Confirmed)\. You have|Umetuma|limefanikiwa|[Mm]uamala|yamekamilika", m["body"])]

# dedupe by reference: same confirmation re-posted
seen = {}
for p in payments:
    if p["pid"] in seen:
        p["repost_of"] = seen[p["pid"]]["msg"]
    else:
        seen[p["pid"]] = p; p["repost_of"] = None
uniq = [p for p in payments if not p["repost_of"]]

# ------------------------------------------------------------------ 4. Bills (requests)
PHONE = re.compile(r"(?<!\d)(?:\+?255|0)\s?[67]\d{2}\s?\d{3}\s?\d{3}(?!\d)|(?<!\d)[67]\d{8}(?!\d)")
CONTROL = re.compile(r"(?<!\d)99\d{10,11}(?!\d)")
APPROVAL = re.compile(r"(?:b(?:o)?s{1,2}|boss)\.?\s*a(?:h)?med\s*ap+ro?ve?d|ap+ro?ved\s+by\s+[\w ]+|app\s+by\s+\w+|\bapr(?:oved)?\b", re.I)
TOTAL = re.compile(r"(?:total(?:\s+amount)?|jumla|pls pay \w+ tsh|grand total|(?:pls|please|plz)\s+(?:send|pay))\s*[\.:=\-]?\s*(?:tsh|tzs)?\s*([\d,]{4,}(?:\.\d+)?|\d+(?:\.\d+)?k)\b", re.I)
EACH = re.compile(r"(?:@\s*([\d,]+k?|\d+(?:\.\d+)?k)|([\d,]+k?|\d+k)\s*each)", re.I)
AMT = re.compile(r"(?<![\d\.,+])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{4,6}|\d+(?:\.\d+)?\s?[kK])(?![\d,])")
NEG = re.compile(r"deduct|\bless\b|minus|=\s*-", re.I)
CATS = [("FINAL MILEAGE", r"final mileage|balance final"), ("ADV MILEAGE", r"adv(ance)? .*mileage|top up\s*\n?\s*mileage"),
        ("MILEAGE", r"mileage"), ("RETURN", r"\breturn\b"), ("LOAN", r"\bloan\b"), ("BONUS", r"bonus|convoy leader"),
        ("PARKING", r"parking|\bpkg\b"), ("COUNCIL", r"council"), ("CARBON PERMIT", r"carbon"), ("GCLA", r"gcla"),
        ("FINE/PENALTY", r"fine|penalt|traffic|overload|police|late exit"), ("PASS/TRAVEL", r"pass cost|nauli|bus|ticket"),
        ("FUEL", r"petrol|diesel|fuel"), ("LUKU/UTILITIES", r"luku|maji|water|umeme|electric"),
        ("REPAIRS", r"fundi|repair|service|valve|tyre|tire|jeki|spare|bati|roofing"), ("FACILITATION", r"facilitat|document|passport"),
        ("ALLOWANCE", r"posho|allowance|hotel"), ("INSURANCE", r"insurance"), ("TOLL/ROAD", r"toll|road ?toll|c40|health fee")]
def category(t):
    for name, rx in CATS:
        if re.search(rx, t, re.I): return name
    return "OTHER"
def to_amt(s):
    s = s.lower().replace(" ", "")
    return num(s[:-1]) * 1000 if s.endswith("k") else num(s)

def parse_bill(body):
    text = CONTROL.sub(" ", PHONE.sub(" ", body))
    payx = re.findall(r"(?:pls|please|plz)?\s*\bpay\s+[A-Za-z]+\s*[-:]?\s*(?:tsh|tzs)\.?\s*([\d,]{4,})|\bpay\s+[A-Za-z]+\s*-\s*([\d,]{4,})", text, re.I)
    tot = [a or b for a, b in payx] or TOTAL.findall(text)
    each = EACH.search(text)
    line_amts = []
    for ln in text.splitlines():
        if re.search(r"kwacha|usd|\$|ksh|lipa|till|merchant|acc(?:ount)?\s*no|control|namba", ln, re.I): continue
        a = AMT.findall(ln)
        if a:
            v = to_amt(a[-1])
            if v >= 1000: line_amts.append(-v if NEG.search(ln) else v)
    trucks = trucks_in(body)
    how = "lines"
    unit = to_amt(each[1] or each[2]) if each else None
    if unit and tot and abs(to_amt(tot[-1]) - unit) < 1: tot = []   # "pls send 85000 EACH" is a unit, not a total
    flag = None
    if tot and not re.fullmatch(r"\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?k?", tot[-1].lower()):
        flag = f"malformed total '{tot[-1]}'"; tot = []
    if tot:
        amount, how = to_amt(tot[-1]), "total"
        if unit and len(EACH.findall(text)) == 1 and len(trucks) >= 2 and len([a for a in line_amts if abs(a) not in (unit, amount)]) == 0 and abs(unit * len(trucks) - amount) > 1:
            flag = f"total {amount:,.0f} vs {len(trucks)} x {unit:,.0f}"
    elif each and (len(trucks) >= 2 or len(re.findall(r"(?m)^\s*\*?\d{1,2}[\.\)\*]", body)) >= 2):
        n = max(len(trucks), len(re.findall(r"(?m)^\s*\*?\d{1,2}[\.\)\*]", body)))
        amount, how = unit * n, f"{n} x {unit:,.0f}"
    elif line_amts:
        amount = sum(line_amts)
    else:
        amount = None
    items = [a for a in line_amts]
    arith = None
    if tot and len(items) >= 3 and not each:
        s = sum(items[:-1]) if abs(items[-1]) == amount else sum(items)
        if abs(s - amount) > 1: arith = f"items sum {s:,.0f} vs total {amount:,.0f}"
    if flag: arith = (arith + "; " if arith else "") + flag
    return {"unit": unit, "trucks": trucks, "phones": sorted({p for p in (norm_phone(x) for x in PHONE.findall(body)) if p}),
            "controls": CONTROL.findall(body), "amount": amount, "amount_how": how,
            "approved": bool(APPROVAL.search(body)), "approval_text": (APPROVAL.search(body)[0] if APPROVAL.search(body) else ""),
            "cash_out": bool(re.search(r"cash\s?out", body, re.I)), "category": category(body), "arith": arith}

bills = []
for m in msgs:
    if m["id"] in pay_msg_ids or m["deleted"] or not m["body"]: continue
    b = parse_bill(m["body"])
    signal = b["phones"] or b["approved"] or b["controls"] or b["cash_out"] or re.search(r"pls (send|pay)|tuma|lipa|refund", m["body"], re.I) or (b["trucks"] and b["category"] != "OTHER")
    if b["amount"] and b["amount"] >= 1000 and signal:
        bills.append({**b, "bid": "B" + m["id"][1:], "msg": m["id"], "dt": m["dt"], "requester": m["sender"],
                      "text": m["body"], "edited": m["edited"], "files": m["files"], "pays": [], "link_notes": []})
bill_by_msg = {b["msg"]: b for b in bills}
msg_by_id = {m["id"]: m for m in msgs}

# ------------------------------------------------------------------ 5. Media evidence
import pdfplumber, openpyxl
media = []
def xlsx_summary(path):
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        out = []
        for ws in wb.worksheets:
            rows = [r for r in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in r)]
            nums = defaultdict(float)
            for r in rows:
                for j, c in enumerate(r):
                    if isinstance(c, (int, float)) and not isinstance(c, bool): nums[j] += c
            big = max(nums.values()) if nums else 0
            out.append(f"{ws.title}: {len(rows)} rows, largest column sum {big:,.0f}")
        return "; ".join(out)[:300]
    except Exception as e: return f"xlsx error {e}"
def pdf_summary(path):
    try:
        with pdfplumber.open(path) as pdf:
            t = "\n".join((p.extract_text() or "") for p in pdf.pages[:3])
        ctl = sorted(set(CONTROL.findall(t)))
        amts = re.findall(r"(?:TZS|Tsh|Amount|Total)[^\d\n]{0,25}([\d,]{4,}(?:\.\d\d)?)", t, re.I)
        return f"control#: {', '.join(ctl) or '-'} | amounts: {', '.join(amts[:5]) or '-'}", ctl
    except Exception as e: return f"pdf error {e}", []
for m in msgs:
    for f in m["files"]:
        p = os.path.join(ANDROID, f); ext = f.rsplit(".", 1)[-1].lower()
        info, ctl = "", []
        if not os.path.exists(p): info = "MISSING in export"
        elif ext in ("xlsx", "xls"): info = xlsx_summary(p)
        elif ext == "pdf": info, ctl = pdf_summary(p)
        elif ext in ("jpg", "jpeg", "png", "webp"): info = "image (OCR pending)"
        media.append({"file": f, "msg": m["id"], "dt": m["dt"], "sender": m["sender"], "type": ext, "caption": m["body"][:80], "extract": info})
        if ctl and m["id"] in bill_by_msg: bill_by_msg[m["id"]]["controls"] += ctl

# ------------------------------------------------------------------ 6. Linking payments -> bills
def quote_match(p):
    m = msg_by_id[p["msg"]]
    q = m.get("quote")
    if not q: return None
    qb = squash(q["body"])[:90]
    best, bs = None, 0
    for b in bills:
        if b["dt"] > m["dt"] or b["dt"] < m["dt"] - timedelta(days=10): continue
        if q["sender"] and q["sender"] != b["requester"]: continue
        s = fuzz.ratio(qb, squash(b["text"])[:90])
        if s > bs: best, bs = b, s
    return best if bs >= 85 else None

def score(p, b):
    s, why = 0.0, []
    if p["control_no"] and p["control_no"] in b["controls"]: s += 8; why.append("control#")
    if p["phone"] and p["phone"] in b["phones"]: s += 5; why.append("phone")
    if p["msg_trucks"] and set(p["msg_trucks"]) & set(b["trucks"]): s += 4; why.append("truck")
    paid_so_far = sum(x["amount"] for x in b["pays"])
    remaining = (b["amount"] or 0) - paid_so_far
    if abs(p["amount"] - remaining) < 1: s += 3; why.append("amount")
    elif b["cash_out"] and 0 < p["amount"] - remaining <= max(12000, remaining * 0.035): s += 2.5; why.append("amount+cashout")
    elif b.get("unit") and p["amount"] % b["unit"] == 0 and p["amount"] >= b["unit"]: s += 3; why.append(f"{p['amount']/b['unit']:.0f}x{b['unit']:,.0f}")
    elif remaining and 0.5 <= p["amount"] / remaining <= 1.05: s += 0.5
    else: s -= 2
    if remaining <= 0: s -= 6
    return s, why

link_method = {}
for p in sorted(uniq, key=lambda x: x["dt"]):
    b = quote_match(p)
    if b:
        b["pays"].append(p); p["bill"] = b["bid"]; p["link"] = "reply-quote"; continue
    cands = [b for b in bills if p["dt"] - timedelta(days=4) <= b["dt"] <= p["dt"]]
    scored = sorted(((score(p, b), b) for b in cands), key=lambda t: (t[0][0], t[1]["dt"]), reverse=True)
    if scored and scored[0][0][0] >= 6:
        (sc, why), b = scored[0]
        b["pays"].append(p); p["bill"] = b["bid"]; p["link"] = "auto: " + "+".join(why)
    else:
        near = [b for b in cands if not b["pays"] and p["dt"] - b["dt"] <= timedelta(hours=48) and b["amount"] and
                not (b["phones"] and p["phone"] and p["phone"] not in b["phones"]) and (abs(p["amount"] - b["amount"]) < 1 or (b["cash_out"] and 0 < p["amount"] - b["amount"] <= max(12000, b["amount"] * 0.035)))]
        if len(near) == 1:
            b = near[0]; b["pays"].append(p); p["bill"] = b["bid"]; p["link"] = "auto: amount-only (unique, lower confidence)"
        else:
            p["bill"] = None; p["link"] = "UNLINKED"

# quote-only cashier replies on bills ("Confirm payment", "Already paid", ...)
for m in msgs:
    if m["id"] in pay_msg_ids or not m.get("quote"): continue
    for b in bills:
        if b["requester"] == m["quote"]["sender"] and b["dt"] <= m["dt"] and fuzz.ratio(squash(m["quote"]["body"])[:90], squash(b["text"])[:90]) >= 85:
            b["link_notes"].append(f'{m["dt"]:%d/%m %H:%M} {m["sender"]}: {squash(m["body"])[:60]}'); break

# ------------------------------------------------------------------ 7. Exceptions
EXC = []
def exc(sev, kind, dt, who, amount, detail, ref):
    EXC.append({"severity": sev, "type": kind, "date": dt, "who": who, "amount": amount, "detail": detail, "ref": ref})
end = max(m["dt"] for m in msgs)
for b in bills:
    paid = sum(p["amount"] for p in b["pays"])
    b["paid"] = paid; b["diff"] = paid - (b["amount"] or 0) if b["pays"] else None
    head = squash(b["text"])[:70]
    if not b["pays"]:
        note = "; ".join(b["link_notes"])
        later = [m for m in msgs if m["sender"] != b["requester"] and m["id"] not in pay_msg_ids and b["dt"] < m["dt"] <= b["dt"] + timedelta(days=3)
                 and len(m["body"]) < 120 and b["trucks"] and set(trucks_in(m["body"])) & set(b["trucks"])]
        for m in later[:3]: b["link_notes"].append(f'{m["dt"]:%d/%m %H:%M} {m["sender"]}: {squash(m["body"])[:60]}')
        note = "; ".join(b["link_notes"])
        claimed = re.search(r"already paid|\bpaid\b|imelipwa", note, re.I)
        if re.search(r"\b(crdb|nmb|nbc|equity|stanbic|absa|exim|bank)\b.*\b(acc|account)", b["text"], re.I | re.S):
            b["status"] = "BANK TRANSFER - CHECK BANK STATEMENT"
            exc("MEDIUM", b["status"], b["dt"], b["requester"], b["amount"], squash(b["text"])[:90], b["bid"]); continue
        b["status"] = "CLAIMED PAID - NO PROOF" if claimed else ("PENDING (<2h before export end)" if end - b["dt"] < timedelta(hours=2) else "NO PAYMENT FOUND")
        if b["status"] == "NO PAYMENT FOUND" and re.search(r"confirm payment", note, re.I): b["status"] = "CASHIER ASKED 'CONFIRM PAYMENT' - NOT PAID"
        sev = "HIGH" if b["status"] == "CLAIMED PAID - NO PROOF" or (b["amount"] >= 300000 and b["status"] == "NO PAYMENT FOUND") else "MEDIUM"
        if not b["status"].startswith("PENDING"):
            exc(sev, b["status"], b["dt"], b["requester"], b["amount"], head + (f"  [{note}]" if note else ""), b["bid"])
        continue
    b["status"] = "PAID"
    if b["diff"] and abs(b["diff"]) >= 1:
        if b["cash_out"] and 0 < b["diff"] <= max(12000, b["amount"] * 0.035):
            b["status"] = "PAID + CASH-OUT FEE"
        elif b["diff"] < 0 and re.search(r"deduct|less|advance|adv", b["text"], re.I):
            b["status"] = "PAID (DEDUCTION NOTED)"
            exc("LOW", "PAID LESS (deduction in text)", b["dt"], b["requester"], b["diff"], head, b["bid"])
        else:
            b["status"] = "PAID - AMOUNT DIFFERS"
            exc("HIGH" if len(EACH.findall(b["text"])) <= 1 else "REVIEW", "AMOUNT DIFFERS", b["dt"], b["requester"], b["diff"], f"requested {b['amount']:,.0f} ({b['amount_how']}) paid {paid:,.0f}: {head}", b["bid"])
    for p in b["pays"]:
        if b["phones"] and p["phone"] and p["phone"] not in b["phones"]:
            same_name = any(fuzz.partial_ratio(t, b["text"].upper()) >= 90 for t in re.findall(r"[A-Z]{4,}", p["payee"].upper()))
            exc("REVIEW" if same_name else "HIGH", "PAID TO DIFFERENT NUMBER" + (" (same name)" if same_name else ""), p["dt"], p["payer"], p["amount"], f"bill phones {b['phones']} but paid {p['acct']} ({p['payee']}) [{p['link']}]: {head}", p["pid"])
        elif p["phone"] and p["phone"] in b["phones"]:
            first = b["text"].split("\n")
            req_tokens = set(re.findall(r"[A-Z]{3,}", b["text"].upper())) - {"MILEAGE", "CONGO", "RETURN", "FINAL", "APPROVED", "AHMED", "LOAN", "BONUS", "TUNDUMA", "MOROGORO", "MBALA", "MBEYA", "BALANCE", "TOP", "ADD", "CASH", "OUT", "TAHMEED", "DRIVER"}
            got = set(re.findall(r"[A-Z]{3,}", p["payee"].upper()))
            if req_tokens and got and not (req_tokens & got) and not any(fuzz.partial_ratio(g, " ".join(req_tokens)) >= 85 for g in got):
                exc("REVIEW", "WALLET OWNER ≠ NAME IN BILL", p["dt"], p["payer"], p["amount"], f"bill: {head} -> wallet: {p['payee']}", p["pid"])
    if not b["approved"] and b["amount"] >= 500000:
        exc("MEDIUM", "HIGH VALUE WITHOUT APPROVAL TAG", b["dt"], b["requester"], b["amount"], head, b["bid"])
    if b["edited"]:
        exc("REVIEW", "BILL EDITED AFTER POSTING", b["dt"], b["requester"], b["amount"], f"status {b['status']}: {head}", b["bid"])
    if b["arith"]:
        exc("REVIEW", "BILL ARITHMETIC", b["dt"], b["requester"], b["amount"], f"{b['arith']}: {head}", b["bid"])

for p in uniq:
    if p["link"] == "UNLINKED":
        sev = "MEDIUM" if p["control_no"] else "HIGH"
        ev = [m for m in msgs if m["files"] and m["sender"] != p["payer"] and p["dt"] - timedelta(hours=8) <= m["dt"] <= p["dt"] and m["id"] not in bill_by_msg]
        hint = f" | likely evidence: {ev[-1]['sender']} {ev[-1]['dt']:%d/%m %H:%M} {', '.join(ev[-1]['files'])[:80]} {squash(ev[-1]['body'])[:40]}" if ev else ""
        p["evidence_hint"] = hint
        if ev: sev = "MEDIUM"
        exc(sev, "PAYMENT WITHOUT MATCHED BILL", p["dt"], p["payer"], p["amount"], f"{p['channel']} to {p['payee']} {p['acct']}{hint}", p["pid"])
for p in payments:
    if p["repost_of"]:
        orig = seen[p["pid"]]; q = quote_match(p)
        if q and orig.get("bill") and q["bid"] != orig["bill"]:
            exc("HIGH", "SAME CONFIRMATION USED FOR 2 BILLS", p["dt"], p["payer"], p["amount"], f"ref {p['pid']} first on {orig['bill']}, re-posted on {q['bid']}", p["pid"])
        elif p["msg_trucks"] and orig["msg_trucks"] and not set(p["msg_trucks"]) & set(orig["msg_trucks"]):
            exc("HIGH", "SAME CONFIRMATION USED FOR 2 BILLS", p["dt"], p["payer"], p["amount"],
                f"ref {p['pid']} ({p['amount']:,.0f} to {p['payee']}) posted for {'/'.join(orig['msg_trucks'])} at {orig['dt']:%d/%m %H:%M} and AGAIN for {'/'.join(p['msg_trucks'])} at {p['dt']:%d/%m %H:%M}", p["pid"])
        else:
            exc("LOW", "CONFIRMATION RE-POSTED", p["dt"], p["payer"], p["amount"], f"ref {p['pid']} also posted {orig['dt']:%d/%m %H:%M}", p["pid"])

# duplicate requests that were both paid (same truck + category, 10 days)
paid_bills = [b for b in bills if b["pays"]]
for i, a in enumerate(paid_bills):
    for b in paid_bills[i+1:]:
        if b["dt"] - a["dt"] > timedelta(days=10): break
        if b["dt"] - a["dt"] > timedelta(days=3): continue
        pa = re.sub(r"[^A-Z ]", "", (re.search(r"(?im)^.*(mileage|return|loan|bonus|final).*$", a["text"]) or [""])[0].upper()).strip()
        pb = re.sub(r"[^A-Z ]", "", (re.search(r"(?im)^.*(mileage|return|loan|bonus|final).*$", b["text"]) or [""])[0].upper()).strip()
        if pa and pa == pb and a["amount"] == b["amount"] and set(a["trucks"]) & set(b["trucks"]) and set(a["phones"]) & set(b["phones"]):
            exc("HIGH", "POSSIBLE DOUBLE PAYMENT", b["dt"], b["requester"], b["paid"], f"{'/'.join(b['trucks'])} {b['category']} paid {a['dt']:%d/%m} ({a['paid']:,.0f}) and {b['dt']:%d/%m} ({b['paid']:,.0f})", f"{a['bid']},{b['bid']}")
# same phone + same amount paid twice within 2 days without distinct bills
byk = defaultdict(list)
for p in uniq:
    if p["phone"]: byk[(p["phone"], p["amount"])].append(p)
for k, ps in byk.items():
    ps.sort(key=lambda x: x["dt"])
    for a, b in zip(ps, ps[1:]):
        if b["dt"] - a["dt"] < timedelta(days=2) and (a.get("bill") == b.get("bill") or not a.get("bill") or not b.get("bill")):
            exc("HIGH", "SAME PERSON+AMOUNT PAID TWICE <48H", b["dt"], b["payer"], b["amount"], f"{b['payee']} {b['acct']}: {a['pid']} ({a['dt']:%d/%m %H:%M}) and {b['pid']} ({b['dt']:%d/%m %H:%M})", f"{a['pid']},{b['pid']}")
for m in msgs:
    if re.search(r"umesitishwa|imeshindikana|failed|imefeli|haikufanikiwa", m["body"], re.I):
        exc("REVIEW", "FAILED/REVERSED TRANSACTION NOTICE", m["dt"], m["sender"], None, squash(m["body"])[:140], m["id"])
for m in unparsed:
    if re.search(r"umesitishwa|imeshindikana|haikufanikiwa", m["body"], re.I): continue
    exc("REVIEW", "UNPARSED CONFIRMATION TEXT", m["dt"], m["sender"], None, squash(m["body"])[:120], m["id"])

# fee consistency
fees = defaultdict(list)
for b in bills:
    if b["status"] == "PAID + CASH-OUT FEE": fees[b["amount"]].append((b["diff"], b["pays"][0]["payer"], b["bid"]))
for amt, lst in fees.items():
    if len({round(d) for d, _, _ in lst}) > 1:
        exc("LOW", "INCONSISTENT CASH-OUT FEE", None, ", ".join(sorted({w for _, w, _ in lst})), amt, f"same amount {amt:,.0f} got fees {sorted({round(d) for d,_,_ in lst})}", ",".join(x for *_, x in lst))

# sequence gaps per Selcom counter run
seqrows = []
sp = sorted([p for p in uniq if p["seq"]], key=lambda p: p["txn_time"])
runs, cur = [], []
for p in sp:
    if cur and p["seq"] < cur[-1]["seq"]: runs.append(cur); cur = []
    cur.append(p)
if cur: runs.append(cur)
for r in runs:
    have = {p["seq"] for p in r}
    miss = sorted(set(range(min(have), max(have) + 1)) - have)
    for s in miss:
        before = max((p for p in r if p["seq"] < s), key=lambda p: p["seq"])
        after = min((p for p in r if p["seq"] > s), key=lambda p: p["seq"])
        seqrows.append({"counter_run_start": r[0]["txn_time"], "missing_seq": s, "between": f"{before['txn_time']:%d/%m %H:%M} (#{before['seq']}) and {after['txn_time']:%d/%m %H:%M} (#{after['seq']})"})
    if miss:
        exc("HIGH", "SELCOM TXNS NOT POSTED IN GROUP", r[0]["txn_time"], "Selcom account", None, f"counter {min(have)}..{max(have)}: missing {len(miss)} -> {miss[:25]}{'...' if len(miss) > 25 else ''}", "seq")

# ------------------------------------------------------------------ 8. Write workbook
import pandas as pd
def short(t, n=120): return squash(t)[:n]
P = pd.DataFrame([{ "date": p["dt"].date(), "time": p["dt"].strftime("%H:%M"), "txn_time": p["txn_time"], "posted_by": p["payer"], "channel": p["channel"],
    "reference": p["pid"], "amount": p["amount"], "fee": p["fee"], "commission": p["commission"], "payee": p["payee"], "network": p["network"],
    "account/phone": p["acct"], "selcom_seq": p["seq"], "trucks_in_msg": " ".join(p["msg_trucks"]), "bill": p.get("bill"), "link": p.get("link"),
    "repost_of": p["repost_of"]} for p in payments])
B = pd.DataFrame([{ "bill": b["bid"], "date": b["dt"].date(), "time": b["dt"].strftime("%H:%M"), "requester": b["requester"], "category": b["category"],
    "trucks": " ".join(b["trucks"]), "phones": " ".join(b["phones"]), "requested": b["amount"], "amount_rule": b["amount_how"],
    "approved": "YES" if b["approved"] else "", "cash_out": "YES" if b["cash_out"] else "", "status": b["status"], "paid": b["paid"],
    "difference": b["diff"], "payment_refs": ", ".join(p["pid"] for p in b["pays"]), "paid_by": ", ".join(sorted({p["payer"] for p in b["pays"]})),
    "minutes_to_pay": round((b["pays"][0]["dt"] - b["dt"]).total_seconds() / 60) if b["pays"] else None,
    "edited": "YES" if b["edited"] else "", "attachments": ", ".join(b["files"]), "replies": " | ".join(b["link_notes"]), "text": short(b["text"], 250)} for b in bills])
sev_order = {"HIGH": 0, "MEDIUM": 1, "REVIEW": 2, "LOW": 3}
E = pd.DataFrame(sorted(EXC, key=lambda e: (sev_order[e["severity"]], e["type"], str(e["date"]))))
M = pd.DataFrame(media)
S = pd.DataFrame(seqrows)
U = P[P.repost_of.isna()] if len(P) else P

daily = []
for d in sorted({m["dt"].date() for m in msgs}):
    bd = B[B.date == d]; pd_ = U[U.date == d]
    daily.append({"date": d, "bills": len(bd), "requested": bd.requested.sum(), "payments": len(pd_), "paid_out": pd_.amount.sum(),
                  "fees": pd_.fee.sum(), "bills_unpaid": int((bd.status.isin(["NO PAYMENT FOUND", "CLAIMED PAID - NO PROOF"])).sum()),
                  "payments_unlinked": int((pd_.link == "UNLINKED").sum()), "deleted_msgs": sum(1 for m in msgs if m["dt"].date() == d and m["deleted"])})
D = pd.DataFrame(daily)

truck_rows = []
for b in bills:
    for t in b["trucks"] or ["(none)"]:
        truck_rows.append({"truck": t, "category": b["category"], "paid": b["paid"] / max(1, len(b["trucks"]))})
T = pd.DataFrame(truck_rows).pivot_table(index="truck", columns="category", values="paid", aggfunc="sum", fill_value=0) if truck_rows else pd.DataFrame()
if len(T): T["TOTAL"] = T.sum(axis=1); T = T.sort_values("TOTAL", ascending=False)

head = [
    ("Period", f"{min(m['dt'] for m in msgs):%d %b %Y %H:%M} -> {end:%d %b %Y %H:%M}"),
    ("Messages", len(msgs)), ("Bills detected", len(B)), ("Payment confirmations (unique)", len(U)),
    ("Re-posted confirmations", int(P.repost_of.notna().sum()) if len(P) else 0),
    ("Total requested (TZS)", B.requested.sum()), ("Total paid out (TZS)", U.amount.sum()),
    ("Fees/charges (TZS)", U.fee.sum()),
    ("Bills paid", int(B.status.str.startswith("PAID").sum())), ("Bills with no payment found", int((B.status == "NO PAYMENT FOUND").sum())),
    ("Payments not linked to any bill", int((U.link == "UNLINKED").sum())), ("Paid without matched bill (TZS)", U[U.link == "UNLINKED"].amount.sum()),
    ("Links from reply-quotes (web export)", int((U.link == "reply-quote").sum())), ("Links by auto-matching", int(U.link.str.startswith("auto").sum())),
    ("Exceptions HIGH / MEDIUM / REVIEW / LOW", " / ".join(str(sum(1 for e in EXC if e["severity"] == s)) for s in sev_order)),
    ("Media files", len(M)), ("Deleted messages", sum(m["deleted"] for m in msgs)), ("Edited messages", sum(m["edited"] for m in msgs)),
]
by_payer = U.groupby(["posted_by", "channel"]).agg(count=("amount", "size"), total=("amount", "sum"), fees=("fee", "sum")).reset_index()
by_req = B.groupby("requester").agg(bills=("requested", "size"), requested=("requested", "sum"), paid=("paid", "sum")).reset_index().sort_values("requested", ascending=False)
by_cat = B.groupby("category").agg(bills=("requested", "size"), requested=("requested", "sum"), paid=("paid", "sum")).reset_index().sort_values("paid", ascending=False)
by_exc = E.groupby(["severity", "type"]).agg(count=("type", "size"), amount=("amount", lambda s: s.abs().sum())).reset_index() if len(E) else E

with pd.ExcelWriter(OUT, engine="openpyxl") as xw:
    r = 0
    pd.DataFrame(head, columns=["metric", "value"]).to_excel(xw, sheet_name="Summary", index=False, startrow=r); r += len(head) + 3
    for title, df in [("Exceptions by type", by_exc), ("By payer / channel", by_payer), ("By requester", by_req), ("By category", by_cat), ("Daily", D)]:
        pd.DataFrame([[title]]).to_excel(xw, sheet_name="Summary", index=False, header=False, startrow=r); r += 1
        df.to_excel(xw, sheet_name="Summary", index=False, startrow=r); r += len(df) + 3
    E.to_excel(xw, sheet_name="Exceptions", index=False)
    B.to_excel(xw, sheet_name="Bills", index=False)
    P.to_excel(xw, sheet_name="Payments", index=False)
    S.to_excel(xw, sheet_name="Selcom sequence gaps", index=False)
    if len(T): T.to_excel(xw, sheet_name="Spend by truck")
    M.to_excel(xw, sheet_name="Media", index=False)

# formatting
from openpyxl import load_workbook
from openpyxl.styles import Font, PatternFill, Alignment
wb = load_workbook(OUT)
fills = {"HIGH": "F8D7DA", "MEDIUM": "FFF3CD", "REVIEW": "DDEBF7", "LOW": "E2EFDA"}
for ws in wb.worksheets:
    ws.freeze_panes = "A2" if ws.title != "Summary" else None
    for c in ws[1]: c.font = Font(bold=True)
    for col in ws.columns:
        L = max((len(str(c.value)) for c in col[:300] if c.value is not None), default=8)
        ws.column_dimensions[col[0].column_letter].width = min(60, max(9, L + 2))
    for row in ws.iter_rows():
        for c in row:
            if isinstance(c.value, float): c.number_format = "#,##0"
    if ws.title != "Summary": ws.auto_filter.ref = ws.dimensions
    if ws.title == "Exceptions":
        for row in ws.iter_rows(min_row=2):
            f = fills.get(row[0].value)
            if f:
                for c in row: c.fill = PatternFill("solid", fgColor=f)
wb.save(OUT)

print(f"web quote links merged: {web_quotes}")
for k, v in head: print(f"{k:42} {v:,}" if isinstance(v, (int, float)) else f"{k:42} {v}")
print("\nExceptions by type:\n", by_exc.to_string(index=False) if len(by_exc) else "-")
print("\nBy payer:\n", by_payer.to_string(index=False))
print(f"\nunparsed confirmation messages: {len(unparsed)}")
for m in unparsed[:12]: print("  ", m["dt"], m["sender"], "|", squash(m["body"])[:150])
