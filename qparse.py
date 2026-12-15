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
_QZ_ANS_RE = re.compile(r"^\s*(?:(?:to['‘’ʻ`]?g['‘’ʻ`]?ri|правильный|верный|correct|right)\s+)?(?:javob|жавоб|answer|ans|kalit|key|ответ)\s*[:=\-–—]\s*\(?([A-Ha-hА-Яа-я1-8])\)?(?![A-Za-zА-Яа-я])", re.I)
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


_QZ_LOOKALIKE = {"А": "A", "В": "B", "С": "C", "Е": "E", "Н": "H"}


def _qz_norm_lab(ch):
    """Variant belgisini solishtirish uchun: kirill A/В/С/Е/Н lotin A/B/C/E/H bilan bir xil deb olinadi."""
    c = ch.upper()
    return _QZ_LOOKALIKE.get(c, c)


def qz_norm_text(t):
    t = t.replace("\r\n", "\n").replace("\r", "\n")
    t = t.replace("\xa0", " ").replace("\u2007", " ").replace("\u202f", " ").replace("\t", " ")
    return re.sub("[\u200b\u200c\u200d\u2060\ufeff\u00ad]", "", t)


def qz_decode_text(data):
    """Matn kodlashini aniqlaydi: UTF-8, UTF-16 (BOM bilan yoki bo'sh), Windows-1251, DOS-866, KOI8-R."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", errors="replace")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    head = data[:600]
    if len(head) >= 20:                                           # BOM'siz UTF-16 (lotin yoki kirill matn)
        hi_le, hi_be = head[1::2], head[0::2]
        ok_le = sum(1 for b in hi_le if b in (0, 4)) / max(len(hi_le), 1)
        ok_be = sum(1 for b in hi_be if b in (0, 4)) / max(len(hi_be), 1)
        if max(ok_le, ok_be) >= 0.9 and (ok_le >= 0.9) != (ok_be >= 0.9):
            return data.decode("utf-16-le" if ok_le >= 0.9 else "utf-16-be", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    best, best_score = None, None
    for enc in ("cp1251", "cp866", "koi8-r"):
        t = data.decode(enc, errors="replace")[:30000]
        good = sum(1 for ch in t if "а" <= ch <= "я" or "А" <= ch <= "Я" or ch in "ёЁ")
        bad = sum(1 for ch in t if 0x2500 <= ord(ch) <= 0x259F or ch == "\ufffd")
        # kichik harflar ko'p bo'lishi tabiiy: bosh harflar haddan tashqari ko'p bo'lsa, noto'g'ri kodlash
        upper = sum(1 for ch in t if "А" <= ch <= "Я")
        score = good - 3 * bad - (upper if upper > good * 0.6 else 0)
        if best_score is None or score > best_score:
            best, best_score = enc, score
    if best_score is not None and best_score > 0:
        return data.decode(best, errors="replace")
    return data.decode("latin-1")


def qz_text_lines(text):
    return [(l, False) for l in qz_norm_text(text).split("\n")]


def _qz_split_inline(lines):
    """Savol va variantlar bitta qatorda bo'lsa ("1. Savol? A) ... B) ... C) ..."), qatorlarga ajratadi."""
    pat = re.compile(r"(?:^|(?<=\s))([A-Da-dА-Га-г])[\)\.]\s+")
    out = []
    for raw, b in lines:
        ms = list(pat.finditer(raw))
        labs = [_qz_norm_lab(m.group(1)) for m in ms]
        if len(ms) >= 3 and (labs[:3] in (["A", "B", "C"], ["A", "Б", "B"])):
            cuts = [m.start() for m in ms]
            if cuts[0] > 0 and raw[:cuts[0]].strip():
                out.append((raw[:cuts[0]], b))
            for k, st in enumerate(cuts):
                chunk = raw[st:(cuts[k + 1] if k + 1 < len(cuts) else len(raw))]
                if k + 1 == len(cuts):                            # oxirgi variantdan keyingi "Javob: B" alohida qator bo'ladi
                    ma = re.search(r"\s+((?:(?:to['‘’ʻ`]?g['‘’ʻ`]?ri|правильный|верный|correct)\s+)?(?:javob|ответ|answer)\s*[:=\-–—].*)$",
                                   chunk, re.I)
                    if ma:
                        out.append((chunk[:ma.start()], b))
                        out.append((ma.group(1), b))
                        continue
                out.append((chunk, b))
        else:
            out.append((raw, b))
    return out


def _qz_key_map(lines):
    """Fayl oxiridagi javoblar kaliti: "Javoblar: 1-B 2-C ..." → {1: 'B', 2: 'C'}."""
    txt = "\n".join(l for l, _ in lines)
    heads = list(re.finditer(r"(?im)^\s*(?:javoblar|kalitlar|javoblar\s+kaliti|ответы|ключи?|answers|answer\s+key|key)\b[^\n]*$", txt))
    for h in reversed(heads):
        region = txt[h.start():]
        found = re.findall(r"(?<![\d])(\d{1,4})\s*[-–—.):=]?\s*([A-Da-dА-Га-г])(?![A-Za-zА-Яа-я0-9])", region)
        if len(found) >= 3:
            return {int(n): ch for n, ch in found}
    return {}


def qz_preview(name, data, n=6):
    """Xato bo'lganda fayl boshidan bir necha qatorni ko'rsatish uchun (bot nimani ko'rgani bilinadi)."""
    low = name.lower()
    out = []
    try:
        if low.endswith((".xlsx", ".xlsm", ".xls", ".ods")):
            sheets = (qz_read_xlsx_sheets(data) if low.endswith((".xlsx", ".xlsm")) else
                      qz_read_xls_sheets(data) if low.endswith(".xls") else qz_read_ods_sheets(data))
            rows = next((r for r in sheets if r), [])
            out = [" | ".join(c.replace("\n", " ") for c in r)[:70] for r in rows[:n]]
        else:
            if low.endswith(".docx"):
                text = "\n".join(t for t, _ in qz_read_docx(data))
            elif low.endswith(".pdf"):
                text = qz_read_pdf(data)[1]
            elif low.endswith(".odt"):
                text = "\n".join(t for t, _ in qz_read_odt(data))
            elif low.endswith(".rtf"):
                text = qz_read_rtf(data)
            elif low.endswith((".html", ".htm")):
                text = qz_read_html(data)
            elif low.endswith((".txt", ".csv", ".tsv", ".md", ".text")):
                text = qz_decode_text(data)
            else:
                return []
            for l in qz_norm_text(text).split("\n"):
                l = l.strip()
                if l:
                    out.append(l[:70])
                if len(out) >= n:
                    break
    except Exception:
        return []
    return out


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


_RU_LET = "АБВГДЕЖЗИКЛМНОПРСТУФХЦЧШЩЭЮЯ"


def _roman(n):
    out = ""
    for v, s in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"),
                 (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out += s
            n -= v
    return out


def _num_label(fmt, n):
    if fmt in ("upperLetter", "lowerLetter"):
        s, m = "", n
        while m > 0:
            m, r = divmod(m - 1, 26)
            s = chr(65 + r) + s
        return s if fmt == "upperLetter" else s.lower()
    if fmt in ("upperRoman", "lowerRoman"):
        r = _roman(n)
        return r if fmt == "upperRoman" else r.lower()
    if fmt in ("russianUpper", "russianLower"):
        c = _RU_LET[(n - 1) % len(_RU_LET)]
        return c if fmt == "russianUpper" else c.lower()
    if fmt in ("bullet", "none"):
        return ""
    return str(n)


def _docx_numbering(z):
    """word/numbering.xml: ({absId: {ilvl: (fmt, lvlText, start)}}, {numId: absId})."""
    if "word/numbering.xml" not in z.namelist():
        return {}, {}
    root = ET.fromstring(_zread(z, "word/numbering.xml"))
    absn, nums = {}, {}
    for an in root.findall(_QZ_W + "abstractNum"):
        lv = {}
        for lvl in an.findall(_QZ_W + "lvl"):
            il = int(lvl.get(_QZ_W + "ilvl", "0") or 0)
            nf, lt, st = lvl.find(_QZ_W + "numFmt"), lvl.find(_QZ_W + "lvlText"), lvl.find(_QZ_W + "start")
            sv = st.get(_QZ_W + "val", "1") if st is not None else "1"
            lv[il] = (nf.get(_QZ_W + "val", "decimal") if nf is not None else "decimal",
                      lt.get(_QZ_W + "val", "") if lt is not None else "",
                      int(sv) if str(sv).isdigit() else 1)
        absn[an.get(_QZ_W + "abstractNumId")] = lv
    for num in root.findall(_QZ_W + "num"):
        a = num.find(_QZ_W + "abstractNumId")
        if a is not None:
            nums[num.get(_QZ_W + "numId")] = a.get(_QZ_W + "val")
    return absn, nums


def _docx_style_nums(z):
    """pStyle -> (numId, ilvl): raqamlash uslub orqali berilgan bo'lsa."""
    out = {}
    if "word/styles.xml" not in z.namelist():
        return out
    root = ET.fromstring(_zread(z, "word/styles.xml"))
    for st in root.findall(_QZ_W + "style"):
        np_ = st.find(_QZ_W + "pPr/" + _QZ_W + "numPr")
        if np_ is None:
            continue
        nid = np_.find(_QZ_W + "numId")
        il = np_.find(_QZ_W + "ilvl")
        if nid is not None:
            out[st.get(_QZ_W + "styleId")] = (nid.get(_QZ_W + "val"), int(il.get(_QZ_W + "val", "0")) if il is not None else 0)
    return out


def _docx_par(p):
    """Abzats: ([(qator, qalin_mi)], matn)."""
    text, runs_bold = "", []
    for r in p.iter(_QZ_W + "r"):
        t = ""
        for n in r:
            if n.tag == _QZ_W + "t": t += n.text or ""
            elif n.tag == _QZ_W + "tab": t += " "
            elif n.tag in (_QZ_W + "br", _QZ_W + "cr"): t += "\n"
        if not t.strip():
            text += t
            continue
        rp = r.find(_QZ_W + "rPr")
        b = rp.find(_QZ_W + "b") if rp is not None else None
        bold = b is not None and b.get(_QZ_W + "val") not in ("0", "false")
        if rp is not None and not bold:                        # tagiga chizilgan, bo'yalgan (highlight) yoki rangli matn ham belgi
            u, hl, col = rp.find(_QZ_W + "u"), rp.find(_QZ_W + "highlight"), rp.find(_QZ_W + "color")
            bold = ((u is not None and u.get(_QZ_W + "val") not in ("none", "0", "false"))
                    or (hl is not None and hl.get(_QZ_W + "val") not in ("none",))
                    or (col is not None and (col.get(_QZ_W + "val") or "").upper() not in ("", "AUTO", "000000", "FFFFFF")))
        text += t
        runs_bold.append(bold)
    allbold = bool(runs_bold) and all(runs_bold)
    return [(line, allbold and bool(line.strip())) for line in text.split("\n")], text


def qz_read_docx(data):
    """[(matn, qalin_mi)]: abzatslar. Word'ning avtomatik raqamlari/harflari (A) B) 1.) matnga qo'shiladi."""
    z = _zopen(data)
    root = ET.fromstring(_zread(z, "word/document.xml"))
    try:
        absn, nums = _docx_numbering(z)
        styles = _docx_style_nums(z)
    except Exception:
        absn, nums, styles = {}, {}, {}
    pars = []                                    # (lines, key|None)
    for p in root.iter(_QZ_W + "p"):
        lines, text = _docx_par(p)
        key = None
        if absn and text.strip():
            np_ = p.find(_QZ_W + "pPr/" + _QZ_W + "numPr")
            nid = il = None
            if np_ is not None:
                n1, i1_ = np_.find(_QZ_W + "numId"), np_.find(_QZ_W + "ilvl")
                nid = n1.get(_QZ_W + "val") if n1 is not None else None
                il = int(i1_.get(_QZ_W + "val", "0")) if i1_ is not None else 0
            else:
                ps = p.find(_QZ_W + "pPr/" + _QZ_W + "pStyle")
                if ps is not None and ps.get(_QZ_W + "val") in styles:
                    nid, il = styles[ps.get(_QZ_W + "val")]
            if nid and nid != "0" and nums.get(nid) in absn:
                key = (nid, il)
        pars.append((lines, key))
    if not any(k for _, k in pars):
        return [l for lines, _ in pars for l in lines]
    # qatorlar (run) uzunligi: ro'yxat tez-tez uzilib, qisqa bo'laklarda kelsa, bu VARIANTLAR ro'yxati: har bo'lak A dan boshlanadi
    runs, prev = {}, None
    for lines, key in pars:
        if not any(l.strip() for l, _ in lines):
            continue
        if key is not None and key != prev:
            runs.setdefault(key, []).append(0)
        if key is not None:
            runs[key][-1] += 1
        prev = key
    def restart_per_run(key):
        fmt = absn[nums[key[0]]].get(key[1], ("decimal", "", 1))[0]
        r = runs.get(key, [])
        if fmt in ("upperLetter", "lowerLetter", "russianUpper", "russianLower", "upperRoman", "lowerRoman"):
            return len(r) >= 2
        return len(r) >= 2 and sorted(r)[len(r) // 2] >= 2
    rp_cache = {k: restart_per_run(k) for k in runs}
    counters, out, prev = {}, [], None
    for lines, key in pars:
        has_text = any(l.strip() for l, _ in lines)
        if key is not None and has_text:
            nid, il = key
            lv = absn[nums[nid]]
            fmt, ltxt, start = lv.get(il, ("decimal", "", 1))
            if rp_cache.get(key) and prev != key:
                counters[key] = start - 1
            counters[key] = counters.get(key, start - 1) + 1
            for k in [k for k in counters if k[0] == nid and k[1] > il]:
                del counters[k]
            label = ""
            if fmt not in ("bullet", "none") and "%" in ltxt:
                def sub(m):
                    lvl = int(m.group(1)) - 1
                    f2 = lv.get(lvl, ("decimal", "", 1))[0]
                    return _num_label(f2, counters.get((nid, lvl), 1))
                label = re.sub(r"%(\d)", sub, ltxt).strip()
                if label and label[-1].isalnum():
                    label += "."
            first = lines[0]
            lines = [((label + " " if label else "") + first[0], first[1])] + lines[1:]
        if has_text:
            prev = key
        out.extend(lines)
    return out


def qz_read_docx_tables(data):
    """Word jadvallari: [rows, ...] (har bir jadval uchun qatorlar ro'yxati)."""
    z = _zopen(data)
    root = ET.fromstring(_zread(z, "word/document.xml"))
    out = []
    for tbl in root.iter(_QZ_W + "tbl"):
        rows = []
        for tr in tbl.findall(_QZ_W + "tr"):
            cells = []
            for tc in tr.findall(_QZ_W + "tc"):
                parts = []
                for p in tc.iter(_QZ_W + "p"):
                    t = _docx_par(p)[1].replace("\n", " ").strip()
                    if t:
                        parts.append(t)
                cells.append(qz_norm_text(" ".join(parts)).strip())
            if any(cells):
                rows.append(cells)
        if len(rows) >= 2:
            out.append(rows)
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


try:
    import xlrd                          # eski .xls uchun (ixtiyoriy)
except Exception:                        # pragma: no cover
    xlrd = None

_ODF_T = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_ODF_TB = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"


def qz_read_xls_sheets(data):
    if xlrd is None:
        raise ValueError(("pe_fmt",))
    wb = xlrd.open_workbook(file_contents=data)
    out = []
    for sh in wb.sheets():
        rows = []
        for r in range(sh.nrows):
            cells = []
            for c in range(sh.ncols):
                v = sh.cell_value(r, c)
                if isinstance(v, float):
                    v = str(int(v)) if v.is_integer() else str(v)
                cells.append(str(v).strip())
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                rows.append(cells)
        out.append(rows)
    return out


def _odf_text(el):
    out = []

    def walk(e):
        if e.text: out.append(e.text)
        for c in e:
            if c.tag == _ODF_T + "line-break": out.append("\n")
            elif c.tag == _ODF_T + "tab": out.append(" ")
            elif c.tag == _ODF_T + "s": out.append(" " * int(c.get(_ODF_T + "c", "1") or 1))
            else: walk(c)
            if c.tail: out.append(c.tail)
    walk(el)
    return "".join(out)


def qz_read_odt(data):
    z = _zopen(data)
    root = ET.fromstring(_zread(z, "content.xml"))
    lines = []
    for p in root.iter():
        if p.tag in (_ODF_T + "p", _ODF_T + "h"):
            for l in _odf_text(p).split("\n"):
                lines.append((l, False))
    return lines


def qz_read_ods_sheets(data):
    z = _zopen(data)
    root = ET.fromstring(_zread(z, "content.xml"))
    out = []
    for tb in root.iter(_ODF_TB + "table"):
        rows = []
        for tr in tb.iter(_ODF_TB + "table-row"):
            cells = []
            for tc in tr:
                if tc.tag not in (_ODF_TB + "table-cell", _ODF_TB + "covered-table-cell"):
                    continue
                rep = int(tc.get(_ODF_TB + "number-columns-repeated", "1") or 1)
                val = "\n".join(_odf_text(p) for p in tc.findall(_ODF_T + "p")).strip()
                cells.extend([val] * min(rep, 1 if not val else 20))
            while cells and not cells[-1]:
                cells.pop()
            if any(cells):
                rows.append(cells)
        out.append(rows)
    return out


def qz_read_rtf(data):
    """RTF'dan oddiy matn (kirill harflar \\'xx va \\uN ko'rinishidan tiklanadi)."""
    s = data.decode("latin-1")
    m = re.search(r"\\ansicpg(\d{3,4})", s)
    cp = "cp" + m.group(1) if m else "cp1252"
    out, buf = [], bytearray()

    def flush():
        nonlocal buf
        if buf:
            try: out.append(bytes(buf).decode(cp))
            except Exception: out.append(bytes(buf).decode("latin-1"))
            buf = bytearray()

    i, n, stack, skip = 0, len(s), [], False
    while i < n:
        ch = s[i]
        if ch == "{":
            stack.append(skip)
            i += 1
            if re.match(r"\\\*|\\(?:fonttbl|colortbl|stylesheet|info|pict|header|footer|themedata|colorschememapping|latentstyles|datastore)\b", s[i:i + 30]):
                skip = True
            continue
        if ch == "}":
            flush()
            skip = stack.pop() if stack else False
            i += 1
            continue
        if ch == "\\":
            m3 = re.match(r"\\([a-zA-Z]+)(-?\d+)? ?", s[i:i + 40])
            if m3:
                w, arg = m3.group(1), m3.group(2)
                i += m3.end()
                if skip: continue
                if w in ("par", "line"):
                    flush(); out.append("\n")
                elif w == "tab":
                    flush(); out.append(" ")
                elif w == "u" and arg:
                    flush()
                    k = int(arg)
                    out.append(chr(k + 65536 if k < 0 else k))
                    if i < n and s[i] not in "\\{}": i += 1
                continue
            if s[i + 1:i + 2] == "'":
                hx = s[i + 2:i + 4]
                i += 4
                if not skip:
                    try: buf.append(int(hx, 16))
                    except Exception: pass
                continue
            nxt = s[i + 1:i + 2]
            i += 2
            if nxt and nxt in "\\{}" and not skip:
                flush(); out.append(nxt)
            continue
        if ch in "\r\n":
            i += 1
            continue
        if not skip:
            if ord(ch) < 128:
                flush(); out.append(ch)
            else:
                buf.append(ord(ch))
        i += 1
    flush()
    return "".join(out)


def qz_read_html(data):
    import html as _html
    t = qz_decode_text(data)
    t = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", t)
    t = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|tr|h\d|table|ul|ol)>", "\n", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    return "\n".join(re.sub(r"[ ]{2,}", " ", l) for l in _html.unescape(t).split("\n"))


def qz_read_csv(data):
    text = qz_norm_text(qz_decode_text(data))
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
            qs.append({"q": cur["q"].strip(), "o": cur["o"], "c": c, "n": cur.get("n"), "lab": cur["lab"]})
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
                labs = [_qz_norm_lab(x) for x in cur["lab"]]      # avval o'sha savoldagi variant belgilariga qarab (А Б В Г yoki A B C D)
                if _qz_norm_lab(ch) in labs:
                    idx = labs.index(_qz_norm_lab(ch))
                else:
                    cand = {k for k in _qz_idx(ch) if k < len(cur["o"])}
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
                cur["lab"].append(ch)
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
            cur = {"q": "", "o": [], "m": [], "b": [], "ans": None, "lab": [], "n": None}
        if not cur["q"]:
            mn = _QZ_NUM_RE.match(t)
            if mn: cur["n"] = int(mn.group(1))
        cur["q"] += (" " if cur["q"] else "") + _QZ_NUM_RE.sub("", t, count=1)
    flush()
    if not digits and any(q["c"] is None and q.get("n") for q in qs):     # fayl oxirida javoblar kaliti bo'lsa
        km = _qz_key_map(lines)
        for q in qs:
            if q["c"] is None and q.get("n") in km:
                labs = [_qz_norm_lab(x) for x in q["lab"]]
                k = _qz_norm_lab(km[q["n"]])
                if k in labs:
                    q["c"] = labs.index(k)
    return _qz_finish(qs, notes)


_MK_OK = "+=*#✓✔✅☑"
_MK_NO = "-~−–—•○●◦·▪◻☐❌"


def qz_parse_marked(lines):
    """? Savol / +to'g'ri / -xato / -xato ko'rinishi (Moodle, Aiken va shunga o'xshash)."""
    notes, qs = [], []
    cur, blank = None, False

    def flush():
        nonlocal cur
        if cur and cur["q"] and len(cur["o"]) >= 2:
            qs.append({"q": cur["q"].strip(), "o": cur["o"], "c": cur["c"] if cur["ok"] == 1 else None})
        cur = None

    for raw, _ in lines:
        t = raw.strip()
        if not t:
            if cur and cur["o"]: blank = True
            continue
        if t[0] in _MK_OK + _MK_NO and len(t) > 1 and not (t[0] in "-–—" and t[1:2] in "-–—"):
            body = t[1:].strip()
            if not body:
                continue
            if cur is None:
                cur = {"q": "", "o": [], "c": None, "ok": 0}
            if t[0] in _MK_OK:
                cur["ok"] += 1
                cur["c"] = len(cur["o"])
            cur["o"].append(_qz_clean_opt(body))
            blank = False
            continue
        if cur is not None and cur["o"]:
            if _QZ_NUM_RE.match(t) or t[0] == "?" or blank:
                flush()
            else:                                           # variantning davomi
                cur["o"][-1] += " " + t
                continue
        blank = False
        if cur is None:
            cur = {"q": "", "o": [], "c": None, "ok": 0}
        cur["q"] += (" " if cur["q"] else "") + re.sub(r"^\?+\s*", "", _QZ_NUM_RE.sub("", t, count=1))
    flush()
    return _qz_finish(qs, notes)


def qz_parse_plain(lines):
    """Harfsiz format: bo'sh qator bilan ajratilgan bloklar, 1-qator savol, qolganlari variantlar.
    To'g'ri javob *, +, ✓ yoki (+) bilan belgilanadi (belgilanmasa, 1-variant to'g'ri deb olinadi)."""
    notes, qs, paras, cur = [], [], [], []
    for raw, _ in lines:
        t = raw.strip()
        if t: cur.append(t)
        elif cur:
            paras.append(cur)
            cur = []
    if cur: paras.append(cur)
    for p in paras:
        if not 3 <= len(p) <= 11:
            continue
        marks, opts = [], []
        for o in p[1:]:
            m = bool(re.match(r"^[*+✓✔✅☑]\s*\S", o)) or bool(re.search(r"(?:\(\s*\+\s*\)|✅|✔|✓|\*)\s*$", o))
            marks.append(m)
            opts.append(_qz_clean_opt(re.sub(r"^[*+✓✔✅☑]\s*", "", o)))
        one = marks.count(True) == 1
        if not (p[0].rstrip().endswith(("?", ":")) or _QZ_NUM_RE.match(p[0]) or one):
            continue
        qs.append({"q": _QZ_NUM_RE.sub("", p[0], count=1).strip(), "o": opts, "c": marks.index(True) if one else None})
    return _qz_finish(qs, notes)


def qz_parse_any(lines, text=None):
    """Matn qatorlaridan savollarni ajratadi: bir nechta formatni sinab, eng yaxshi natijani tanlaydi."""
    lines = _qz_split_inline([(qz_norm_text(l), b) for l, b in lines])
    if text is None:
        text = "\n".join(l for l, _ in lines)
    if re.search(r"^\s*={3,}\s*$", text, re.M):
        qs, notes = qz_parse_block(text)
        if qs:
            return qs, notes
    best, best_score = ([], []), 0
    for fn in (lambda: qz_parse_letter(lines), lambda: qz_parse_letter(lines, digits=True),
               lambda: qz_parse_marked(lines), lambda: qz_parse_plain(lines)):
        try:
            qs, notes = fn()
        except Exception:
            continue
        score = len(qs) * (0.5 if any(k == "pn_first" for k, _ in notes) else 1)
        if score > best_score:
            best, best_score = (qs, notes), score
    return best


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


def _score(res):
    qs, notes = res
    return len(qs) * (0.5 if any(k == "pn_first" for k, _ in notes) else 1)


def _rows_to_lines(rows):
    """Jadval qatorlarini matn qatorlariga aylantiradi (variantlar bitta katakda ko'p qatorli bo'lsa ham)."""
    lines = []
    if rows and any(re.search(r"savol|question|вопрос|variant|вариант|javob|answer|ответ", c.lower()) and len(c) <= 20
                    and "?" not in c for c in rows[0]):
        rows = rows[1:]                                       # sarlavha qatori savol matniga qo'shilib ketmasin
    for r in rows:
        cells = [c for c in r if c.strip()]
        for k, c in enumerate(cells):
            if k == len(cells) - 1 and len(cells) >= 3 and re.fullmatch(r"[A-Ha-hА-Яа-я1-8]", c.strip()):
                lines.append(("Javob: " + c.strip(), False))
            else:
                for l in c.split("\n"):
                    lines.append((l, False))
        lines.append(("", False))
    return lines


def _parse_sheets(sheets):
    qs, notes = [], []
    for rows in sheets:                                       # barcha varaqlar o'qiladi
        try:
            q1, n1 = qz_parse_rows(rows)
        except Exception:
            continue
        qs += q1
        notes += n1
    notes = _merge_notes(notes)
    if not qs:                                                # ustunlar tartibi tanish bo'lmasa: katakdagi matnni qator-qator o'qiymiz
        for rows in sheets:
            try:
                q1, n1 = qz_parse_any(_rows_to_lines(rows))
            except Exception:
                continue
            qs += q1
            notes += n1
        notes = _merge_notes(notes)
    return qs, notes


def qz_parse_file(name, data):
    """(savollar, izohlar) qaytaradi yoki ValueError(xabar)."""
    if len(data) > QZ_MAX_BYTES:
        raise ValueError(("pe_big",))
    low = name.lower()
    try:
        if low.endswith(".docx"):
            lines = qz_read_docx(data)
            text = "\n".join(t for t, _ in lines)
            cands = [qz_parse_any(lines, text)]
            try:                                              # Word jadvali: Savol | A | B | C | D | Javob
                tq, tn = [], []
                for rows in qz_read_docx_tables(data):
                    q1, n1 = qz_parse_rows(rows)
                    tq += q1
                    tn += n1
                if tq:
                    cands.append((tq, _merge_notes(tn)))
            except Exception:
                pass
            qs, notes = max(cands, key=_score)
        elif low.endswith((".xlsx", ".xlsm")):
            qs, notes = _parse_sheets(qz_read_xlsx_sheets(data))
        elif low.endswith(".xls"):
            qs, notes = _parse_sheets(qz_read_xls_sheets(data))
        elif low.endswith(".ods"):
            qs, notes = _parse_sheets(qz_read_ods_sheets(data))
        elif low.endswith((".csv", ".tsv")):
            rows = qz_read_csv(data)
            qs, notes = _parse_sheets([rows])
        elif low.endswith(".pdf"):
            lines, text = qz_read_pdf(data)
            qs, notes = qz_parse_any(lines, text)
            if any(k == "pn_first" for k, _ in notes):        # PDFda qalin/belgilar yo'qoladi: javobsiz PDFni 1-variant deb olmaymiz
                raise ValueError(("pe_noans",))
        elif low.endswith(".odt"):
            lines = qz_read_odt(data)
            qs, notes = qz_parse_any(lines)
        elif low.endswith(".rtf"):
            text = qz_norm_text(qz_read_rtf(data))
            qs, notes = qz_parse_any(qz_text_lines(text), text)
        elif low.endswith((".html", ".htm")):
            text = qz_norm_text(qz_read_html(data))
            qs, notes = qz_parse_any(qz_text_lines(text), text)
        elif low.endswith((".txt", ".md", ".text")):
            text = qz_norm_text(qz_decode_text(data))
            qs, notes = qz_parse_any(qz_text_lines(text), text)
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
