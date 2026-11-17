import io
import re
import csv
import random
import zipfile
import xml.etree.ElementTree as ET

try:                                    # PDF o'qish ixtiyoriy: pypdf o'rnatilmagan bo'lsa, PDF rad etiladi
    import pypdf
except Exception:                       # pragma: no cover
    pypdf = None
PDF_OK = pypdf is not None

QZ_MAX_Q = 1000
QZ_MAX_BYTES = 5 * 1024 * 1024
_QZ_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_QZ_ANS_RE = re.compile(r"^\s*(?:to['‘’ʻ`]?g['‘’ʻ`]?ri\s+)?(?:javob|answer|ans|kalit|key|ответ)\s*[:=\-–]\s*\(?([A-Ha-hА-Яа-я1-8])\)?\b", re.I)
_QZ_OPT_RE = re.compile(r"^\s*([*+#✅✔√]?)\s*\(?([A-Za-zА-Яа-я])\)?\s*[\.\)\]:]\s*(.*\S)\s*$")
_QZ_NUM_RE = re.compile(r"^\s*(?:savol|вопрос|question)?\s*№?\s*(\d{1,4})\s*[\.\)\-:]\s*", re.I)
_QZ_LOOK = {"А": 0, "В": 1, "С": 2, "Е": 4, "Н": 7}
_QZ_SEQ = {c: i for i, c in enumerate("АБВГДЕЖЗ")}
# Variant boshqa variantlarga HARF/RAQAM bilan murojaat qilsa ("A va B", "1, 2", "1 va 3"): umuman aralashtirilmaydi
_QZ_REF = re.compile(
    r"(\bva\s+[a-h]\b|\b[a-h]\s+va\b|\b[a-h]\s*[,;]\s*[a-h]\b|\b[a-h]\s+(?:и|and|&)\s+[a-h]\b"
    r"|\b[1-8]\s*(?:;|,\s|\s(?:va|и|and|&)\s)\s*[1-8]\b)", re.I)
# "Hammasi", "Hech biri", "All of the above" kabi umumiy variantlar: aralashmaydi, har doim oxirida turadi
_QZ_TAIL = re.compile(
    r"(?<!\w)(hammasi|barchasi|barcha\s+javoblar|yuqoridagi\w*|ikkalasi|ikkisi\s+ham|hech\s+biri|hech\s+qaysi|"
    r"javob\s+yo['‘’ʻ`]?q|все|всё|оба|обе|ни\s+одн\w+|ничего|all\s+of\s+the\s+above|none\s+of\s+the\s+above|"
    r"all\s+of\s+these|none\s+of\s+these|both|neither)(?!\w)", re.I)
_QZ_OPT_DIG = re.compile(r"^\s*([*+#✅✔√]?)\s*\(?([1-8])\s*[\)\]]\s*(.*\S)\s*$")
_ZIP_ONE = 40 * 1024 * 1024       # zip ichidagi bitta fayl ochilgandagi chegarasi (zip-bomba himoyasi)
_ZIP_ALL = 120 * 1024 * 1024


def _zopen(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    if sum(i.file_size for i in z.infolist()) > _ZIP_ALL:
        raise ValueError(("pe_big",))
    return z


def _zread(z, name):
    if z.getinfo(name).file_size > _ZIP_ONE:
        raise ValueError(("pe_big",))
    return z.read(name)


def _qz_idx(ch):
    ch = ch.upper()
    if "A" <= ch <= "H":
        return {ord(ch) - 65}
    c = set()
    if ch in _QZ_LOOK: c.add(_QZ_LOOK[ch])
    if ch in _QZ_SEQ: c.add(_QZ_SEQ[ch])
    return c


def qz_read_docx(data):
    """[(matn, qalin_mi)] : abzatslar (bo'sh abzatslar ham saqlanadi)."""
    z = _zopen(data)
    root = ET.fromstring(_zread(z, "word/document.xml"))
    out = []
    for p in root.iter(_QZ_W + "p"):
        text, runs_bold = "", []
        for r in p.iter(_QZ_W + "r"):
            t = ""
            for n in r:
                if n.tag == _QZ_W + "t": t += n.text or ""
                elif n.tag == _QZ_W + "tab": t += " "
                elif n.tag == _QZ_W + "br": t += "\n"
            if not t.strip(): 
                text += t
                continue
            rp = r.find(_QZ_W + "rPr")
            b = rp.find(_QZ_W + "b") if rp is not None else None
            bold = b is not None and b.get(_QZ_W + "val") not in ("0", "false")
            text += t
            runs_bold.append(bold)
        allbold = bool(runs_bold) and all(runs_bold)
        for line in text.split("\n"):
            out.append((line, allbold and bool(line.strip())))
    return out


def qz_read_xlsx_sheets(data):
    """Excelning BARCHA varaqlari: [rows, rows, ...] (har biri qatorlar ro'yxati)."""
    z = _zopen(data)
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(_zread(z, "xl/sharedStrings.xml")).iter(ns + "si"):
            ts = [t.text or "" for t in si.findall(ns + "t")]
            for r in si.findall(ns + "r"):                      # (fonetik yozuv rPh ichidagi matn olinmaydi)
                ts += [t.text or "" for t in r.findall(ns + "t")]
            shared.append("".join(ts))
    sheets = sorted((n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml$", n)),
                    key=lambda n: int(re.search(r"(\d+)\.xml$", n).group(1)))
    if not sheets:
        raise ValueError(("pe_no_sheet",))
    out = []
    for sh in sheets:
        rows = []
        for row in ET.fromstring(_zread(z, sh)).iter(ns + "row"):
            cells, nxt = {}, 0
            for c in row.iter(ns + "c"):
                m = re.match(r"[A-Z]+", c.get("r", ""))
                if m:
                    col = 0
                    for ch in m.group(0):
                        col = col * 26 + (ord(ch) - 64)
                    col -= 1
                else:
                    col = nxt
                nxt = col + 1
                t = c.get("t")
                if t == "s":
                    v = c.find(ns + "v")
                    val = shared[int(v.text)] if v is not None and v.text and int(v.text) < len(shared) else ""
                elif t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter(ns + "t"))
                else:
                    v = c.find(ns + "v")
                    val = (v.text or "") if v is not None else ""
                cells[col] = val.strip()
            if any(cells.values()):                              # butunlay bo'sh (faqat formatlangan) qatorlar tashlanadi
                rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        out.append(rows)
    return out


def qz_read_xlsx(data):
    """Birinchi varaq (eski nom, moslik uchun)."""
    return qz_read_xlsx_sheets(data)[0]


def qz_read_csv(data):
    text = None
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        encs = ("utf-16",)
    else:
        encs = ("utf-8-sig", "cp1251", "latin-1")
    for enc in encs:
        try:
            text = data.decode(enc)
            break
        except Exception:
            pass
    if text is None:
        raise ValueError(("pe_unreadable",))
    sample = "\n".join(text.split("\n")[:20])
    delim = max(";\t,", key=lambda d: sample.count(d))
    rows = []
    for r in csv.reader(io.StringIO(text), delimiter=delim):
        r = [c.strip() for c in r]
        if any(r):
            rows.append(r)
    return rows


def qz_read_pdf(data):
    """PDFdagi matn qatorlari [(matn, False)]."""
    if pypdf is None:
        raise ValueError(("pe_fmt",))
    r = pypdf.PdfReader(io.BytesIO(data))
    if r.is_encrypted:
        try:
            r.decrypt("")
        except Exception:
            raise ValueError(("pe_unreadable",))
    if len(r.pages) > 400:
        raise ValueError(("pe_big",))
    text = "\n".join((p.extract_text() or "") for p in r.pages)
    if len(text.strip()) < 20:
        raise ValueError(("pe_scan",))
    return [(l, False) for l in text.split("\n")], text


def _qz_finish(qs, notes):
    """Tekshiruv va to'g'ri javobsiz savollarni hal qilish."""
    known = [q for q in qs if q["c"] is not None]
    if not qs:
        return [], notes
    if not known:   # hech bir savolda to'g'ri javob belgilanmagan: 1-variant to'g'ri deb olinadi
        for q in qs: q["c"] = 0
        notes.append(("pn_first", 0))
        return qs, notes
    miss = len(qs) - len(known)
    if miss:
        notes.append(("pn_miss", miss))
    return known, notes


def _qz_clean_opt(t):
    t = re.sub(r"\s*(?:\(\s*(?:\+|to['‘’ʻ`]?g['‘’ʻ`]?ri)\s*\)|✅|✔|\*)\s*$", "", t, flags=re.I)
    return t.strip()


def qz_parse_block(text):
    """Savol / ==== / #to'g'ri / ==== / xato ... ++++ ko'rinishi."""
    notes, qs = [], []
    blocks = re.split(r"\n\s*\+{3,}\s*\n", "\n" + text + "\n")
    if len(blocks) == 1:
        blocks = re.split(r"\n\s*\n(?=[^\n]+\n\s*={3,})", "\n" + text + "\n")
    bad = 0
    for b in blocks:
        parts = [p.strip() for p in re.split(r"\n\s*={3,}\s*\n", b.strip())]
        parts = [p for p in parts if p]
        if len(parts) < 3:
            if parts: bad += 1
            continue
        q = _QZ_NUM_RE.sub("", " ".join(parts[0].split("\n")), count=1).strip()
        opts, c, marks = [], None, 0
        for p in parts[1:]:
            p = " ".join(p.split("\n")).strip()
            if p[:1] in "#*+":
                marks += 1
                c = len(opts)
                p = p[1:].strip()
            opts.append(p)
        qs.append({"q": q, "o": opts, "c": c if marks == 1 else None})
    if bad: notes.append(("pn_badblock", bad))
    return _qz_finish(qs, notes)


def qz_parse_letter(lines, digits=False):
    """lines: [(matn, qalin)]. Variantlar A) B) C) D) ko'rinishida (digits=True bo'lsa 1) 2) 3) 4))."""
    notes, qs = [], []
    cur = None
    blank_after_opts = False
    OPT = _QZ_OPT_DIG if digits else _QZ_OPT_RE

    def idxs(ch):
        return {int(ch) - 1} if digits else _qz_idx(ch)

    def flush():
        nonlocal cur
        if cur and len(cur["o"]) >= 2:
            marks = [i for i, m in enumerate(cur["m"]) if m]
            c = None
            if len(marks) == 1: c = marks[0]
            elif not marks and cur.get("ans") is not None and cur["ans"] < len(cur["o"]): c = cur["ans"]
            else:
                bolds = [i for i, b in enumerate(cur["b"]) if b]
                if len(bolds) == 1 and len(cur["o"]) > 1: c = bolds[0]
            qs.append({"q": cur["q"].strip(), "o": cur["o"], "c": c})
        cur = None

    def continues(i, expect):
        """lines[i] variant emas. U oldingi variantning DAVOMIMI (True) yoki yangi savol boshimi (False)?
        Keyingi qatorlarga qaraymiz: kutilgan keyingi variant yoki 'Javob:' kelsa: davomi; A) kelsa: yangi savol."""
        seen = 0
        for j in range(i + 1, len(lines)):
            t2 = lines[j][0].strip()
            if not t2:
                continue
            if _QZ_ANS_RE.match(t2):
                return True
            mo2 = OPT.match(t2)
            if mo2:
                ids = idxs(mo2.group(2))
                if expect in ids: return True
                if 0 in ids: return False
            seen += 1
            if seen >= 4:
                return False
        return seen == 0

    for i, (raw, bold) in enumerate(lines):
        t = raw.strip()
        if not t:
            if cur and cur["o"]: blank_after_opts = True
            continue
        ma = _QZ_ANS_RE.match(t)
        if ma and cur and cur["o"]:
            ch = ma.group(1)
            if ch.isdigit(): idx = int(ch) - 1
            else:
                cand = _qz_idx(ch)
                idx = min(cand) if cand else None
            cur["ans"] = idx
            continue
        mo = OPT.match(t)
        if mo and cur is not None:
            mark, ch, body = mo.group(1), mo.group(2), mo.group(3)
            expect = len(cur["o"])
            if expect in idxs(ch):
                trail = bool(re.search(r"(?:\(\s*(?:\+|to['‘’ʻ`]?g['‘’ʻ`]?ri)\s*\)|✅|✔|\*)\s*$", body, re.I))
                lead = body[:1] in "*+#✅✔√"
                if lead: body = body[1:].strip()
                cur["o"].append(_qz_clean_opt(body))
                cur["m"].append(bool(mark) or trail or lead)
                cur["b"].append(bold)
                blank_after_opts = False
                continue
        # variant bo'lmagan qator
        if cur is not None and cur["o"]:
            new_q = bool(_QZ_NUM_RE.match(t)) or blank_after_opts or not continues(i, len(cur["o"]))
            if not new_q:   # variantning davomi (variant matni keyingi qatorga o'tgan)
                cur["o"][-1] += " " + t
                continue
            flush()
            blank_after_opts = False
        if cur is None:
            cur = {"q": "", "o": [], "m": [], "b": [], "ans": None}
        cur["q"] += (" " if cur["q"] else "") + _QZ_NUM_RE.sub("", t, count=1)
    flush()
    return _qz_finish(qs, notes)


def qz_parse_letter_auto(lines):
    """Avval A) B) C) D), topilmasa 1) 2) 3) 4) ko'rinishidagi variantlar sinab ko'riladi."""
    qs, notes = qz_parse_letter(lines)
    if not qs:
        qs2, notes2 = qz_parse_letter(lines, digits=True)
        if qs2:
            return qs2, notes2
    return qs, notes


def qz_parse_rows(rows):
    """Excel/CSV: Savol | To'g'ri javob | Variant 2 | Variant 3 ... (yoki Savol | A | B | C | D | Javob harfi)."""
    notes, qs = [], []
    if not rows: return [], notes
    Q_RE = r"savol|question|вопрос|topshiriq|topshirig|задани"
    OK_RE = r"to['‘’ʻ`]?g['‘’ʻ`]?ri|correct|right|верн|правиль"
    ANS_RE = OK_RE + r"|javob|answer|ответ|kalit|key"
    # "Noto'g'ri", "Incorrect", "Wrong", "Неправильный" kabi sarlavhalar to'g'ri javob ustuni emas
    NEG_RE = r"noto['‘’ʻ`]?g['‘’ʻ`]?ri|xato|muqobil|incorrect|wrong|distract|неправ|неверн|ошибоч"
    head = [c.lower() for c in rows[0]]
    has_head = any(len(c) <= 20 and "?" not in c and re.search(Q_RE, c) for c in head)
    ans_col = None        # to'g'ri javob HARFI/RAQAMI turgan ustun (A, B, 2...)
    correct_col = None    # to'g'ri VARIANT matni turgan ustun (\"To'g'ri javob\" sarlavhali)
    if has_head:
        body = rows[1:]
        q_col = next((i for i, c in enumerate(head) if re.search(Q_RE, c)), 0)
    else:
        q_col, body = 0, rows
    # Savoldan oldin raqam ustuni bo'lsa (1, 2, 3...), uni o'tkazib yuboramiz: savol keyingi ustunda
    def _numeric_col(c):
        vals = [r[c].strip() for r in body if len(r) > c and r[c].strip()]
        return bool(vals) and all(re.fullmatch(r"\d{1,5}[.)]?", v) for v in vals)
    while q_col < 3 and _numeric_col(q_col) and not (has_head and re.search(Q_RE, head[q_col] if q_col < len(head) else "")):
        q_col += 1
    if has_head:
        # sarlavhada A, B, C, D (yoki "Variant A") ustunlari bor bo'lsa: javob ustuni HARF/RAQAM ustuni
        letter_heads = sum(1 for i, c in enumerate(head) if i != q_col and
                           re.fullmatch(r"\s*[a-dа-г1-4]\s*[\).:]?\s*", c))     # faqat "A", "B", "1", "2" kabi sarlavhalar
        for i, c in enumerate(head):
            if i == q_col or re.search(NEG_RE, c) or not re.search(ANS_RE, c): continue
            vals = [r[i].strip() for r in body if len(r) > i and r[i].strip()][:60]
            right = sorted(sum(1 for x in r[i + 1:] if x.strip()) for r in body[:60] if len(r) > i and r[i].strip())
            right_med = right[len(right) // 2] if right else 0
            is_ok = bool(re.search(OK_RE, c))
            if is_ok and i > q_col and right_med >= 2 and letter_heads < 2:
                correct_col = i                       # "Savol | To'g'ri javob | Variant 2 | ...": to'g'ri javob MATNI
            elif vals and all(re.fullmatch(r"[A-Ha-h1-8]", v) for v in vals):
                ans_col = i
            elif correct_col is None and is_ok:
                correct_col = i
    else:
        sample = [r[-1].strip().upper() for r in body[:20] if len(r) > 3 and r[-1].strip()]
        if sample and all(re.fullmatch(r"[A-H1-8]", x) for x in sample):
            ans_col = max(len(r) for r in body) - 1
    for r in body:
        r = r + [""] * 30
        q = r[q_col].strip()
        if not q: continue
        opt_idx = [i for i in range(len(r)) if i > q_col and i != ans_col and r[i].strip()]
        c = None
        if correct_col is not None and correct_col in opt_idx:
            # to'g'ri javob matni boshqa variantlar orasida ham yozilgan bo'lsa (oxirgi ustun), takrorlanmasin
            txt = r[correct_col].strip().lower()
            same = [i for i in opt_idx if i != correct_col and r[i].strip().lower() == txt]
            if same:
                opt_idx.remove(correct_col)
                c = opt_idx.index(same[0])
            else:
                c = opt_idx.index(correct_col)
        opts = [r[i].strip() for i in opt_idx]
        if len(opts) < 2: continue
        if ans_col is not None and r[ans_col].strip():
            a = r[ans_col].strip()
            if re.fullmatch(r"[A-Ha-h]", a): c = ord(a.upper()) - 65
            elif re.fullmatch(r"[1-8]", a): c = int(a) - 1
            if c is not None and c >= len(opts): c = None
        qs.append({"q": q, "o": opts, "c": c})
    return _qz_finish(qs, notes)


def _merge_notes(notes):
    out = {}
    for k, n in notes:
        out[k] = out.get(k, 0) + n
    return list(out.items())


def qz_parse_file(name, data):
    """(savollar, izohlar) qaytaradi yoki ValueError(xabar)."""
    if len(data) > QZ_MAX_BYTES:
        raise ValueError(("pe_big",))
    low = name.lower()
    try:
        if low.endswith(".docx"):
            lines = qz_read_docx(data)
            text = "\n".join(t for t, _ in lines)
            qs, notes = qz_parse_block(text) if re.search(r"^\s*={3,}\s*$", text, re.M) else qz_parse_letter_auto(lines)
        elif low.endswith(".xlsx"):
            qs, notes = [], []
            for rows in qz_read_xlsx_sheets(data):            # barcha varaqlar o'qiladi
                try:
                    q1, n1 = qz_parse_rows(rows)
                except Exception:
                    continue
                qs += q1
                notes += n1
            notes = _merge_notes(notes)
        elif low.endswith((".csv", ".tsv")):
            qs, notes = qz_parse_rows(qz_read_csv(data))
        elif low.endswith(".pdf"):
            lines, text = qz_read_pdf(data)
            qs, notes = qz_parse_block(text) if re.search(r"^\s*={3,}\s*$", text, re.M) else qz_parse_letter_auto(lines)
            if any(k == "pn_first" for k, _ in notes):        # PDFda qalin/belgilar yo'qoladi: javobsiz PDFni 1-variant deb olmaymiz
                raise ValueError(("pe_noans",))
        elif low.endswith(".txt"):
            text = None
            for enc in ("utf-8-sig", "cp1251", "latin-1"):
                try: text = data.decode(enc); break
                except Exception: pass
            qs, notes = qz_parse_block(text) if re.search(r"^\s*={3,}\s*$", text, re.M) else qz_parse_letter_auto([(l, False) for l in text.split("\n")])
        else:
            raise ValueError(("pe_fmt",))
    except ValueError:
        raise
    except Exception:
        raise ValueError(("pe_unreadable",))
    if not qs:
        raise ValueError(("pe_empty",))
    clean = []
    for q in qs:
        # bir xil variantlar (Telegram takrorni rad etishi mumkin) bitta qoldiriladi, to'g'ri variant indeksi saqlanadi
        o, seen, c = [], {}, None
        for k, x in enumerate(q["o"]):
            x = x.strip()
            if not x:
                continue
            key = x.lower()
            if key in seen:
                if k == q["c"]: c = seen[key]
                continue
            seen[key] = len(o)
            if k == q["c"]: c = len(o)
            o.append(x)
        if len(o) < 2 or len(o) > 10 or not q["q"] or c is None:
            continue
        clean.append({"q": q["q"], "o": o, "c": c})
    if len(clean) > QZ_MAX_Q:
        notes.append(("pn_cut", QZ_MAX_Q))
        clean = clean[:QZ_MAX_Q]
    if not clean:
        raise ValueError(("pe_noans",))
    return clean, notes


def qz_shuffle_options(q, rnd=random):
    """Variantlarni aralashtiradi.
    - Variant boshqa variantlarga harf/raqam bilan murojaat qilsa ("A va B", "1, 3"): tegmaydi.
    - "Hammasi", "Hech biri", "All of the above" kabilar aralashmaydi, oxirida qoladi; qolganlari aralashadi."""
    o = q["o"]
    if any(_QZ_REF.search(x) for x in o):
        return q
    tail = [i for i, x in enumerate(o) if _QZ_TAIL.search(x)]
    head = [i for i in range(len(o)) if i not in tail]
    if len(head) < 2:
        return q
    rnd.shuffle(head)
    order = head + tail
    out = dict(q)
    out["o"] = [o[i] for i in order]
    out["c"] = order.index(q["c"])
    return out
