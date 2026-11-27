#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Layout-aware PDF -> structured JSON with page / bbox evidence.

The parser is deliberately backend-tolerant: PyMuPDF first, then pdfplumber,
then pypdf, then poppler's pdftotext. A missing backend degrades the output
(with an explicit warning) instead of failing the run.

Outputs (written under --out):
  document.json    full structure: metadata, pages, blocks, sections, tables,
                   figures, equations, references, quality, status
  document.md      human-readable rendering with page markers
  pages/pNNN.txt   per-page reading-order text
  evidence.jsonl   one row per citable element: page + bbox + text hash
  meta.json        backend, timings, warnings, input fingerprint
  pages/pNNN.png   page renders (only when --render is on)

Usage:
  python parse_pdf.py --pdf paper.pdf --out out_dir [--render] [--ocr auto|off|force]
"""

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import time
import unicodedata
from collections import Counter

VERSION = "1.0.0"

# --------------------------------------------------------------------------
# backends
# --------------------------------------------------------------------------

def _try_import(name):
    try:
        return __import__(name)
    except Exception:
        return None


def open_document(path):
    """Return (backend_name, document, notes)."""
    notes = []
    fitz = _try_import("pymupdf")
    if fitz is None:
        fitz = _try_import("fitz")
    if fitz is not None:
        try:
            doc = fitz.open(path)
            return "pymupdf", doc, notes
        except Exception as exc:  # pragma: no cover - backend specific
            notes.append("pymupdf failed: %s" % exc)
    try:
        import pdfplumber  # noqa: F401
        return "pdfplumber", pdfplumber.open(path), notes
    except Exception as exc:
        notes.append("pdfplumber unavailable: %s" % exc)
    try:
        import pypdf
        return "pypdf", pypdf.PdfReader(path), notes
    except Exception as exc:
        notes.append("pypdf unavailable: %s" % exc)
    try:
        import subprocess
        txt = subprocess.run(["pdftotext", "-layout", path, "-"],
                             capture_output=True, text=True, timeout=120).stdout
        return "pdftotext", txt, notes
    except Exception as exc:
        notes.append("pdftotext unavailable: %s" % exc)
    raise RuntimeError("no PDF backend available (tried pymupdf, pdfplumber, pypdf, pdftotext)")


# --------------------------------------------------------------------------
# geometry / text helpers
# --------------------------------------------------------------------------

PAGE_HEADER_ZONE = 0.055
PAGE_FOOTER_ZONE = 0.055
SENT_END = re.compile(r"[.!?。！？;；:：]\s*$")
HYPHEN_END = re.compile(r"(\w)[-‐‑–]\s*$")
NUMBERED_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?|[IVXLC]+[.)]|[A-H][.)])\s+\S"
)
KNOWN_HEADINGS = {
    "abstract", "introduction", "background", "related work", "method",
    "methods", "methodology", "approach", "experiments", "experimental setup",
    "results", "discussion", "conclusion", "conclusions", "limitations",
    "acknowledgments", "acknowledgements", "references", "bibliography",
    "appendix", "supplementary material", "摘要", "引言", "相关工作", "方法",
    "实验", "结果", "讨论", "结论", "参考文献", "致谢",
}
MATH_CHARS = set("∑∫∏√±≤≥≈≠∞∂∇αβγδεζηθικλμνξπρστυφχψωΓΔΘΛΞΠΣΦΨΩ∈∉⊂⊃∪∩∀∃→←↔⇒⇔…·×÷")
FIGURE_CAPTION = re.compile(
    r"^\s*(?:figure|fig\.?|图)\s*([0-9]+[A-Za-z]?|[IVX]+)\s*[.:：|]?", re.I
)
TABLE_CAPTION = re.compile(
    r"^\s*(?:table|表)\s*([0-9]+[A-Za-z]?|[IVX]+)\s*[.:：|]?", re.I
)
EQUATION_NUMBER = re.compile(r"\((\d{1,3}[a-z]?)\)\s*$")
DOI_RE = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")
ARXIV_RE = re.compile(r"arXiv[:\s]*(\d{4}\.\d{4,5})(v\d+)?", re.I)
YEAR_RE = re.compile(r"\b(19|20)\d{2}[a-z]?\b")


def norm_space(text):
    return re.sub(r"[ \t\u00a0]+", " ", text).strip()


def strip_accents(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))


def bbox_area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def bbox_union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def overlap_1d(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def sha1(text):
    return hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest()[:16]


def file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# --------------------------------------------------------------------------
# line extraction
# --------------------------------------------------------------------------

MATH_FONT = re.compile(r"(CMMI|CMSY|CMEX|MSBM|EUSM|Symbol|Math|MTMI|MTSY|STIX.*Math|Asana)", re.I)
MATH_FONT_PRIMARY = re.compile(r"(CMMI|CMSY|CMEX|MSBM|EUSM|Symbol|Math|MTMI|MTSY)", re.I)


class Line(object):
    __slots__ = ("text", "bbox", "size", "bold", "italic", "font", "page",
                 "spans", "mratio", "bold_ratio")

    def __init__(self, text, bbox, size, bold, italic, font, page,
                 spans=None, mratio=0.0, bold_ratio=0.0):
        self.text = text
        self.bbox = bbox
        self.size = size
        self.bold = bold
        self.italic = italic
        self.font = font
        self.page = page
        self.spans = spans or []
        self.mratio = mratio
        self.bold_ratio = bold_ratio

    def as_dict(self):
        return {"text": self.text, "bbox": [round(v, 1) for v in self.bbox],
                "size": round(self.size, 2), "bold": self.bold,
                "font": self.font, "page": self.page}


def _span_stats(spans):
    """Character-weighted size / bold / math-font ratio.

    A single italic math token inside a body line must not mark the whole line
    bold (PyMuPDF sets that flag on some Computer Modern math fonts), so the
    flags are weighted by the characters each span contributes.
    """
    total = 0
    bold_chars = 0
    math_chars = 0
    size_weight = {}
    for s in spans:
        n = len(s["text"].strip())
        if not n:
            continue
        total += n
        if s["bold"]:
            bold_chars += n
        if MATH_FONT_PRIMARY.search(s["font"] or ""):
            math_chars += n
        key = round(s["size"], 1)
        size_weight[key] = size_weight.get(key, 0) + n
    if not total:
        return 0.0, 0.0, 0.0
    size = max(size_weight.items(), key=lambda kv: kv[1])[0] if size_weight else 0.0
    return size, bold_chars / float(total), math_chars / float(total)


def lines_pymupdf(page, page_no):
    out = []
    data = page.get_text("dict")
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            raw_spans = line.get("spans", [])
            if not raw_spans:
                continue
            spans = []
            for s in raw_spans:
                txt = s.get("text", "")
                if not txt:
                    continue
                flags = int(s.get("flags", 0))
                spans.append({
                    "text": txt,
                    "bbox": list(s.get("bbox", line["bbox"])),
                    "size": float(s.get("size", 0.0)),
                    "font": s.get("font", ""),
                    "bold": bool(flags & 16),
                    "italic": bool(flags & 2),
                    "origin_y": float(s.get("origin", (0, line["bbox"][3]))[1]),
                })
            text = "".join(s["text"] for s in spans)
            if not text.strip():
                continue
            size, bold_ratio, mratio = _span_stats(spans)
            bbox = list(line["bbox"])
            out.append(Line(text, bbox, size or max(s["size"] for s in spans),
                            bold_ratio > 0.5, any(s["italic"] for s in spans),
                            spans[0]["font"], page_no, spans, mratio, bold_ratio))
    return out


def lines_pdfplumber(page, page_no):
    out = []
    try:
        chars = page.chars
    except Exception:
        return out
    if not chars:
        return out
    buckets = {}
    for ch in chars:
        key = (round(ch["top"], 1), ch.get("block_no", 0))
        buckets.setdefault(key, []).append(ch)
    for (top, _blk), items in buckets.items():
        items.sort(key=lambda c: c["x0"])
        text = "".join(c["text"] for c in items)
        if not text.strip():
            continue
        bbox = [min(c["x0"] for c in items), top,
                max(c["x1"] for c in items), max(c["bottom"] for c in items)]
        sizes = [c.get("size", 0) for c in items if c.get("text", "").strip()]
        font = items[0].get("fontname", "")
        spans = [{"text": text, "bbox": bbox, "size": max(sizes) if sizes else 0.0,
                  "font": font, "bold": "bold" in font.lower(), "italic": False,
                  "origin_y": bbox[3]}]
        size, bold_ratio, mratio = _span_stats(spans)
        out.append(Line(text, bbox, size, bold_ratio > 0.5, False, font, page_no,
                        spans, mratio, bold_ratio))
    return out


def lines_from_plain_text(text, page_no):
    out, y = [], 10.0
    for raw in text.splitlines():
        if raw.strip():
            bbox = [0.0, y, 612.0, y + 12.0]
            spans = [{"text": raw, "bbox": bbox, "size": 10.0, "font": "plain",
                      "bold": False, "italic": False, "origin_y": bbox[3]}]
            out.append(Line(raw, bbox, 10.0, False, False, "plain", page_no, spans))
        y += 13.0
    return out


def math_text(line):
    """Re-render a line with superscript / subscript markers.

    Equation text loses its structure in plain extraction ("100002i/dmodel"),
    but the span origins and sizes still distinguish raised/smaller runs, so the
    structure can be restored as ^{...} / _{...}.
    """
    spans = line.spans
    if not spans:
        return line.text
    base = statistics.median([s["origin_y"] for s in spans]) if spans else 0.0
    out = []
    for s in spans:
        txt = s["text"]
        small = s["size"] < line.size * 0.92
        raised = s["origin_y"] < base - line.size * 0.18
        lowered = s["origin_y"] > base + line.size * 0.18
        if small and raised:
            out.append("^{%s}" % txt.strip())
        elif small and lowered:
            out.append("_{%s}" % txt.strip())
        else:
            out.append(txt)
    return "".join(out)


# --------------------------------------------------------------------------
# header / footer removal
# --------------------------------------------------------------------------

def _norm_for_repeat(text):
    t = re.sub(r"\d+", "#", text.lower())
    t = re.sub(r"[^\w#\u4e00-\u9fff]+", " ", t)
    return norm_space(t)


def drop_headers_footers(pages_lines, page_heights, page_widths):
    """Remove running heads, page numbers and repeated marginal furniture.

    A line is furniture when it sits in the top/bottom margin **and** either
    (a) its normalized text repeats on at least 30% of pages, or (b) it is a bare
    page number / short alphanumeric token in the margin.
    """
    if not pages_lines:
        return {}, []
    n_pages = len(pages_lines)
    repeats = Counter()
    for lines in pages_lines.values():
        seen = set()
        for ln in lines:
            seen.add(_norm_for_repeat(ln.text))
        for key in seen:
            if key and len(key) >= 3:
                repeats[key] += 1
    threshold = max(2, int(0.30 * n_pages))
    dropped = {}
    for idx, lines in pages_lines.items():
        height = page_heights.get(idx, 792.0)
        width = page_widths.get(idx, 612.0)
        keep = []
        for ln in lines:
            in_margin = ln.bbox[3] < height * PAGE_HEADER_ZONE or ln.bbox[1] > height * (1 - PAGE_FOOTER_ZONE)
            # rotated side stamps (arXiv id, copyright line) live in the outer margins;
            # they are narrow whatever their height, so width is the reliable signal
            side_margin = (ln.bbox[2] < width * 0.075 or ln.bbox[0] > width * 0.925) and \
                (ln.bbox[2] - ln.bbox[0]) < width * 0.14
            key = _norm_for_repeat(ln.text)
            bare_number = bool(re.fullmatch(r"[-–—]?\s*(?:\d{1,4}|[ivxlcdm]{1,7})\s*[-–—]?", ln.text.strip(), re.I))
            if side_margin and len(ln.text.strip()) < 90:
                dropped.setdefault(idx, []).append(ln.text.strip()[:120])
                continue
            if in_margin and (repeats.get(key, 0) >= threshold or bare_number):
                dropped.setdefault(idx, []).append(ln.text.strip()[:120])
                continue
            keep.append(ln)
        pages_lines[idx] = keep
    return dropped, [v for v in dropped.values()]


# --------------------------------------------------------------------------
# column detection + reading order
# --------------------------------------------------------------------------

def detect_columns(boxes, page_width, page_height=None):
    """Return column bands as (x0, x1) pairs.

    Columns are found from the distribution of *text left edges* of column-width
    lines, not from a projection over every box: a full-width figure or caption
    otherwise fills the gutter and makes every two-column page look single-column.
    Wide blocks are excluded first, the left edges then cluster at the column
    starts, and a gap wider than 10% of the page width is a gutter.
    """
    if not boxes:
        return [(0.0, page_width)]
    full = (min(b[0] for b in boxes), max(b[2] for b in boxes))
    narrow = [b for b in boxes if (b[2] - b[0]) < page_width * 0.62]
    if len(narrow) < 6:
        return [full]

    lefts = sorted(b[0] for b in narrow)
    clusters = []
    current = [lefts[0]]
    for x in lefts[1:]:
        if x - current[-1] <= 12.0:
            current.append(x)
        else:
            clusters.append(current)
            current = [x]
    clusters.append(current)

    merged = []                                    # (center, weight)
    for cluster in clusters:
        center = sum(cluster) / float(len(cluster))
        weight = len(cluster)
        if merged and center - merged[-1][0] < 22.0:
            prev_c, prev_w = merged[-1]
            merged[-1] = ((prev_c * prev_w + center * weight) / float(prev_w + weight),
                          prev_w + weight)
        else:
            merged.append((center, weight))

    floor = max(3, int(0.12 * len(narrow)))
    major = [(c, w) for c, w in merged if w >= floor]
    if len(major) < 2:
        return [full]

    gutters = []
    for (c1, _), (c2, _) in zip(major, major[1:]):
        if c2 - c1 > page_width * 0.10:
            gutters.append(c2 - 2.0)          # the next column starts here
    if not gutters or len(gutters) > 2:
        return [full]

    bands, prev = [], full[0]
    for g in gutters:
        left = sum(1 for b in narrow if b[2] <= g)
        right = sum(1 for b in narrow if b[0] >= g - 2)
        if min(left, right) < max(2, 0.15 * len(narrow)):
            return [full]
        bands.append((prev, g))
        prev = g
    bands.append((prev, full[1]))
    bands = [(max(b[0], full[0]), min(b[1], full[1])) for b in bands
             if b[1] - b[0] > page_width * 0.08]

    # A real column holds column-width text. Figure labels and table cells also
    # form left-edge clusters, but few of their lines are column-wide, so a band
    # whose wide-line share is small is noise, not a column.
    def band_ok(band):
        widths = [ln[2] - ln[0] for ln in narrow if band[0] - 2 <= ln[0] <= band[1]]
        if len(widths) < 3:
            return False
        wide = [w for w in widths if w >= page_width * 0.12]
        return len(wide) >= max(3, 0.25 * len(widths))

    if len(bands) < 2 or not all(band_ok(b) for b in bands):
        return [full]
    return bands


def reading_order(lines, page_width, page_height=None, bands=None):
    """Order lines by column, treating full-width lines as section barriers."""
    if not lines:
        return []
    if bands is None:
        boxes = [ln.bbox for ln in lines]
        bands = detect_columns(boxes, page_width, page_height)
    if len(bands) == 1:
        return sorted(lines, key=lambda l: (round(l.bbox[1], 1), l.bbox[0]))

    def column_of(ln):
        cx = (ln.bbox[0] + ln.bbox[2]) / 2.0
        for i, (x0, x1) in enumerate(bands):
            if x0 - 2 <= cx <= x1 + 2:
                return i
        if cx < bands[0][0]:
            return 0
        return len(bands) - 1

    def spans_columns(ln):
        return any(ln.bbox[0] < b[0] - 3 and ln.bbox[2] > b[1] + 3 for b in bands)

    ordered, i = [], 0
    by_y = sorted(lines, key=lambda l: (round(l.bbox[1], 1), l.bbox[0]))
    while i < len(by_y):
        if spans_columns(by_y[i]):
            ordered.append(by_y[i])
            i += 1
            continue
        segment = []
        while i < len(by_y) and not spans_columns(by_y[i]):
            segment.append(by_y[i])
            i += 1
        for col in range(len(bands)):
            col_lines = [ln for ln in segment if column_of(ln) == col]
            ordered.extend(sorted(col_lines, key=lambda l: (round(l.bbox[1], 1), l.bbox[0])))
    return ordered


# --------------------------------------------------------------------------
# paragraph assembly
# --------------------------------------------------------------------------

def _line_continues(prev, cur):
    """True when cur is a wrapped continuation of prev."""
    if cur.bbox[0] > prev.bbox[0] + 6:      # the *current* line is indented: new paragraph
        if not (prev.mratio > 0.30 and cur.mratio > 0.30):
            return False
    gap = cur.bbox[1] - prev.bbox[3]
    if gap > max(6.0, 0.85 * min(prev.size or 10, cur.size or 10)):
        return False
    if SENT_END.search(prev.text) and not HYPHEN_END.search(prev.text):
        return False
    if abs((prev.size or 0) - (cur.size or 0)) > 0.9:
        return False
    if prev.bold != cur.bold:
        return False
    return True


def assemble_paragraphs(ordered_lines):
    paragraphs, current = [], []
    for ln in ordered_lines:
        if not current:
            current = [ln]
            continue
        if _line_continues(current[-1], ln):
            current.append(ln)
        else:
            paragraphs.append(current)
            current = [ln]
    if current:
        paragraphs.append(current)

    out = []
    for group in paragraphs:
        mathish = sum(l.mratio for l in group) / float(len(group)) > 0.28
        text = ""
        for idx, ln in enumerate(group):
            piece = (math_text(ln) if mathish else ln.text).strip()
            if idx == 0:
                text = piece
                continue
            prev = (math_text(group[idx - 1]) if mathish else group[idx - 1].text).rstrip()
            if HYPHEN_END.search(prev) and piece[:1].islower():
                # keep the hyphen: "self-attention" broken at the hyphen must not
                # become "selfattention", and a syllabic break is still printable
                text = text.rstrip() + piece
            elif text.endswith(("-", "‐", "–")) and piece[:1].islower():
                text = text.rstrip() + piece
            else:
                text = text + " " + piece
        bbox = group[0].bbox
        for ln in group[1:]:
            bbox = bbox_union(bbox, ln.bbox)
        out.append({
            "text": norm_space(text),
            "bbox": [round(v, 1) for v in bbox],
            "size": round(max(l.size for l in group), 2),
            "bold": sum(1 for l in group if l.bold) > len(group) / 2.0,
            "font": group[0].font,
            "lines": len(group),
            "page": group[0].page,
            "mratio": round(mathish and 1.0 or sum(l.mratio for l in group) / float(len(group)), 3),
        })
    return out


# --------------------------------------------------------------------------
# classification
# --------------------------------------------------------------------------

def body_font_size(paragraphs):
    counter = Counter()
    for p in paragraphs:
        counter[round(p["size"], 1)] += len(p["text"])
    if not counter:
        return 10.0
    return counter.most_common(1)[0][0]


def math_ratio(text):
    if not text:
        return 0.0
    hits = sum(1 for ch in text if ch in MATH_CHARS)
    hits += len(re.findall(r"[_^]\{|[A-Za-z]\s*=\s*[^=]", text))
    return hits / float(max(1, len(text)))


def is_heading(p, body_size):
    """0 = body text, 1..4 = heading depth.

    Academic headings are short, end without sentence punctuation and are set
    larger and/or bold. Numbered list items ("2. ①...") and answer lines
    ("我的答案 C 正确答案 B") look bold+short but are body text, so sentence
    shape and length are checked before the font heuristics.
    """
    text = p["text"].strip()
    if not text or len(text) > 120:
        return 0
    words = len(text.split())
    size = p["size"]
    known = strip_accents(text).lower().strip(" .:") in KNOWN_HEADINGS
    numbered = bool(NUMBERED_HEADING.match(text)) and len(text) <= 90 and words <= 12
    sentence_like = bool(SENT_END.search(text)) or text.count("，") >= 3 or \
        text.count("；") >= 2 or text.count(",") >= 3 or text.count(";") >= 2
    big = size >= body_size * 1.18
    medium = size >= body_size * 1.05
    bold = p["bold"]
    if known:
        first = text.split()[0] if text.split() else ""
        return max(1, min(4, first.count("."))) if first[:1].isdigit() else 1
    if numbered and medium and (bold or big) and not sentence_like:
        token = text.split()[0]
        return max(1, min(4, token.count(".") + token.count("、") + 1))
    if big and words <= 18 and p["lines"] <= 2 and not sentence_like:
        return 1
    if bold and medium and words <= 8 and p["lines"] <= 1 and not sentence_like:
        return 1
    return 0


def classify(p, body_size, in_references):
    text = p["text"]
    level = is_heading(p, body_size)
    if level:
        return "heading", level
    if FIGURE_CAPTION.match(text) and len(text) < 400:
        return "caption", 0
    if TABLE_CAPTION.match(text) and len(text) < 400:
        return "caption", 0
    if in_references:
        return "reference", 0
    if "=" in text or "≈" in text or "≤" in text or "≥" in text:
        if (p.get("mratio", 0) >= 0.25 or math_ratio(text) >= 0.12) and len(text) < 220:
            return "equation", 0
    if p.get("mratio", 0) >= 0.55 and len(text) < 120 and re.search(r"[=<>]", text):
        return "equation", 0
    if re.match(r"^[\[\(]?\d{1,2}[\.\)]\s", text) and len(text) < 200:
        return "list", 0
    if len(text) < 60 and (p["size"] < body_size * 0.9):
        return "footnote", 0
    return "paragraph", 0


# --------------------------------------------------------------------------
# tables / figures
# --------------------------------------------------------------------------

def extract_tables(page, backend):
    tables = []
    if backend != "pymupdf":
        return tables
    try:
        finder = page.find_tables()
    except Exception:
        return tables
    for idx, table in enumerate(getattr(finder, "tables", []) or []):
        try:
            rows = table.extract()
        except Exception:
            continue
        clean = [[norm_space(c) if c else "" for c in row] for row in rows]
        clean = [r for r in clean if any(c for c in r)]
        if len(clean) < 2:
            continue
        clean = _split_stacked_rows(clean)
        n_cols = max(len(r) for r in clean)
        for r in clean:
            while len(r) < n_cols:
                r.append("")
        tables.append({
            "index": idx,
            "bbox": [round(v, 1) for v in table.bbox],
            "rows": clean,
            "n_rows": len(clean),
            "n_cols": n_cols,
        })
    return tables


def _inside_table(bbox, table_boxes):
    area = bbox_area(bbox)
    if area <= 0:
        return False
    for tb in table_boxes:
        inter = [max(bbox[0], tb[0]), max(bbox[1], tb[1]),
                 min(bbox[2], tb[2]), min(bbox[3], tb[3])]
        if bbox_area(inter) / area > 0.6:
            return True
    return False


def _ref_like(text):
    return bool(re.match(r"^\s*(\[\d+\]|\(\d+\)|\d+\.\s+[A-Z]|[A-Z][a-z]+,\s|[A-Z]\.\s+[A-Z])", text)) \
        or bool(YEAR_RE.search(text) and "," in text and len(text) > 40)


def _rejoin_wrapped(lines):
    """Join cell lines that are one value wrapped by the column width.

    A value split by the column shows up as an unbalanced parenthesis
    ("O(log" / "(n))") or a dangling operator; those pairs are re-joined before
    rows are counted, otherwise one wrapped cell shifts every row of the table.
    """
    out, buf = [], ""
    for line in lines:
        buf = (buf + " " + line).strip() if buf else line.strip()
        unbalanced = buf.count("(") > buf.count(")")
        dangling = buf.endswith(("·", "-", "/", "~", "^", "=", "+", "×"))
        if unbalanced or dangling:
            continue
        out.append(buf)
        buf = ""
    if buf:
        out.append(buf)
    return out


def _split_stacked_rows(rows):
    """Split cells that swallowed several physical rows into separate rows.

    Booktabs tables have no interior row rules, so table.extract() can return one
    row whose cells each hold N lines. The physical row count is the median line
    count across cells (a wrapped cell must not inflate it); a cell with one line
    is a row-spanning label and is repeated, which is what a rowspan means.
    """
    out = []
    for row in rows:
        parts = [_rejoin_wrapped(c.split("\n")) for c in row]
        counts = [len(p) for p in parts]
        high = int(statistics.median(counts)) if counts else 1
        spread = (max(counts) - min(counts)) if counts else 0
        multi = len([c for c in counts if c >= 2])
        if high < 2 or spread > 2 or multi < 2:
            out.append([norm_space(c) for c in row])
            continue
        for i in range(high):
            line = []
            for p in parts:
                if i < len(p):
                    line.append(p[i])
                elif len(p) == 1:
                    line.append(p[0])          # rowspan label
                else:
                    line.append(p[-1])
            out.append([norm_space(c) for c in line])
    return out


def table_to_markdown(rows):
    if not rows:
        return ""
    head = rows[0]
    lines = ["| " + " | ".join(c.replace("|", "\\|") for c in head) + " |",
             "| " + " | ".join("---" for _ in head) + " |"]
    for row in rows[1:]:
        lines.append("| " + " | ".join(c.replace("|", "\\|") for c in row) + " |")
    return "\n".join(lines)


def _merge_boxes(boxes, pad):
    """Union-find merge of padded boxes.

    Returns a list of (rect, member_indices) so callers can tell a dense figure
    (many paths) from a page of loose rules that happen to touch.
    """
    if not boxes:
        return []
    padded = [[b[0] - pad, b[1] - pad, b[2] + pad, b[3] + pad] for b in boxes]
    parent = list(range(len(padded)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(padded)):
        for j in range(i + 1, len(padded)):
            a, b = padded[i], padded[j]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(len(padded)):
        groups.setdefault(find(i), []).append(i)
    merged = []
    for idxs in groups.values():
        box = padded[idxs[0]]
        for i in idxs[1:]:
            box = bbox_union(box, padded[i])
        merged.append((box, idxs))
    return merged


def extract_figure_regions(page, page_width, page_height):
    """Vector/bitmap figure regions on a page.

    CVPR-style papers draw plots as vector paths, so image blocks alone miss most
    figures. Drawings are clustered into regions, and a region only counts as a
    figure when it holds an actual image or a dense set of paths: page furniture
    (rules, underlines, table borders) also produces drawings, and counting those
    would report hundreds of fake figures on a long manual.
    """
    rects, n_paths, n_images = [], 0, 0
    try:
        drawings = page.get_drawings()
    except Exception:
        drawings = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        w, h = r.width, r.height
        if w < 2.0 and h < 2.0:          # dots / hairlines
            continue
        rects.append([r.x0, r.y0, r.x1, r.y1])
        n_paths += 1
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") == 1:
            rects.append(list(block["bbox"]))
            n_images += 1
    if not rects:
        return []
    merged = _merge_boxes(rects, pad=10.0)
    page_area = max(1.0, page_width * page_height)
    regions = []
    for box, members in merged:
        area = bbox_area(box)
        if area < page_area * 0.015 or area > page_area * 0.80:
            continue
        if (box[2] - box[0]) < page_width * 0.15:
            continue
        dense = len(members) >= 20 or n_images > 0
        if not dense:
            continue
        regions.append([round(v, 1) for v in box])
    regions.sort(key=lambda b: (b[1], b[0]))
    return regions


def ocr_page_lines(page, page_no, dpi=200):
    """OCR a page that has no text layer. Returns [] when no OCR engine exists.

    Two engines are tried: pytesseract (if the binary is on PATH) and PyMuPDF's
    own OCR textpage (which also shells out to tesseract). Absence is reported by
    the caller as a warning, never silently papered over.
    """
    png_bytes = None
    try:
        pix = page.get_pixmap(dpi=dpi)
        png_bytes = pix.tobytes("png")
    except Exception:
        return []
    try:
        import io

        import pytesseract
        from PIL import Image
        image = Image.open(io.BytesIO(png_bytes))
        lang = "eng"
        try:
            available = set(pytesseract.get_languages(config=""))
            if {"chi_sim", "eng"} <= available:
                lang = "chi_sim+eng"
            elif "chi_sim" in available:
                lang = "chi_sim"
        except Exception:
            pass
        data = pytesseract.image_to_data(image, lang=lang, output_type=pytesseract.Output.DICT)
        lines, buf, box = [], [], None
        for i, word in enumerate(data.get("text", [])):
            word = (word or "").strip()
            if not word:
                continue
            x, y, w, h = (data["left"][i], data["top"][i], data["width"][i], data["height"][i])
            scale = 72.0 / dpi
            bbox = [x * scale, y * scale, (x + w) * scale, (y + h) * scale]
            box = bbox if box is None else bbox_union(box, bbox)
            buf.append(word)
            if len(buf) >= 12 or word.endswith("."):
                spans = [{"text": " ".join(buf), "bbox": box, "size": 10.0, "font": "ocr",
                          "bold": False, "italic": False, "origin_y": box[3]}]
                lines.append(Line(" ".join(buf), box, 10.0, False, False, "ocr", page_no, spans))
                buf, box = [], None
        if buf and box:
            spans = [{"text": " ".join(buf), "bbox": box, "size": 10.0, "font": "ocr",
                      "bold": False, "italic": False, "origin_y": box[3]}]
            lines.append(Line(" ".join(buf), box, 10.0, False, False, "ocr", page_no, spans))
        return lines
    except Exception:
        pass
    try:
        textpage = page.get_textpage_ocr(flags=0, dpi=dpi, full=True)
        data = page.get_text("dict", textpage=textpage)
        out = []
        for block in data.get("blocks", []):
            for line in block.get("lines", []):
                text = "".join(s.get("text", "") for s in line.get("spans", []))
                if text.strip():
                    spans = [{"text": text, "bbox": list(line["bbox"]),
                              "size": float(line["spans"][0].get("size", 10.0)), "font": "ocr",
                              "bold": False, "italic": False, "origin_y": line["bbox"][3]}]
                    out.append(Line(text, list(line["bbox"]), spans[0]["size"], False, False,
                                    "ocr", page_no, spans))
        return out
    except Exception:
        return []


def _caption_key(text):
    t = (text or "").lower()
    t = re.sub(r"\(?\s*(continued|cont\.?|续|续表)\s*\)?", "", t)
    m = re.match(r"\s*(?:table|表)\s*([0-9]+[a-z]?)", t)
    return m.group(1) if m else ""


def merge_continued_tables(tables, page_sizes):
    """Join a table that continues on the next page.

    A continuation is only accepted when it is unambiguous: same column count and
    either the same table number, or the previous part ends at the bottom of its
    page while the next part starts at the top of the following page. A repeated
    header row is dropped instead of being duplicated in the middle of the table.
    """
    merged = []
    for table in tables:
        prev = merged[-1] if merged else None
        take = False
        if prev and prev["n_cols"] == table["n_cols"]:
            key_prev = _caption_key(prev.get("caption", ""))
            key_cur = _caption_key(table.get("caption", ""))
            same_number = bool(key_prev) and key_prev == key_cur
            h_prev = page_sizes.get(prev["page"], (0, 0))[1] or 1
            h_cur = page_sizes.get(table["page"], (0, 0))[1] or 1
            flows = (table["page"] == prev["page"] + 1
                     and prev["bbox"][3] > h_prev * 0.82
                     and table["bbox"][1] < h_cur * 0.18)
            take = same_number or flows
        if take:
            rows = list(table["rows"])
            if rows and prev["rows"] and rows[0] == prev["rows"][0]:
                rows = rows[1:]                      # repeated header
            prev["rows"].extend(rows)
            prev["n_rows"] = len(prev["rows"])
            prev["markdown"] = table_to_markdown(prev["rows"])
            prev["continued"] = True
            prev["pages"] = prev.get("pages", [prev["page"]]) + [table["page"]]
            prev["bbox"] = bbox_union(prev["bbox"], table["bbox"])
            continue
        merged.append(table)
    return merged


def attach_captions(regions, captions):
    """Attach the nearest Figure/Table caption sitting just above or below a region."""
    out = []
    for bbox in regions:
        caption = None
        best = None
        for cap in captions:
            cb = cap["bbox"]
            gap_top = bbox[1] - cb[3]
            gap_bottom = cb[1] - bbox[3]
            if -20 < gap_top < 90:
                dist = abs(gap_top)
            elif -20 < gap_bottom < 90:
                dist = abs(gap_bottom)
            else:
                continue
            if best is None or dist < best[0]:
                best = (dist, cap)
        if best:
            caption = best[1]
        out.append({"bbox": bbox, "caption": caption["text"] if caption else "",
                    "caption_bbox": caption["bbox"] if caption else None})
    return out


# --------------------------------------------------------------------------
# document assembly
# --------------------------------------------------------------------------

def parse(path, render=False, ocr="auto"):
    started = time.time()
    backend, doc, notes = open_document(path)
    warnings = list(notes)
    pages_meta, pages_lines, page_heights, page_widths = [], {}, {}, {}
    page_tables, page_figures = {}, {}
    ocr_pages = []

    if backend in ("pymupdf", "pypdf"):
        try:
            encrypted = bool(getattr(doc, "is_encrypted", False))
            if encrypted and getattr(doc, "needs_pass", False):
                return {"status": {"state": "failed", "reasons": ["encrypted PDF: password required"]},
                        "backend": backend, "warnings": warnings}
            n_pages = doc.page_count
        except Exception:
            n_pages = len(doc.pages)
    else:
        n_pages = len(doc.pages)

    for i in range(n_pages):
        page_no = i + 1
        if backend == "pymupdf":
            page = doc.load_page(i)
            width, height = page.rect.width, page.rect.height
            lines = lines_pymupdf(page, page_no)
            if sum(len(l.text) for l in lines) < 30 and ocr != "off":
                ocr_lines = ocr_page_lines(page, page_no)
                if ocr_lines:
                    lines = ocr_lines
                    ocr_pages.append(page_no)
                else:
                    warnings.append("page %d has no text layer and no OCR engine was available" % page_no)
            tables = extract_tables(page, backend)
            captions = [{"text": ln.text, "bbox": ln.bbox} for ln in lines
                        if FIGURE_CAPTION.match(ln.text)]
            regions = extract_figure_regions(page, width, height)
            if tables:
                regions = [r for r in regions
                           if not _inside_table(r, [t["bbox"] for t in tables])]
            figures = attach_captions(regions, captions)
            if render:
                try:
                    pix = page.get_pixmap(dpi=110)
                    os.makedirs(os.path.join(OUT_DIR, "pages"), exist_ok=True)
                    pix.save(os.path.join(OUT_DIR, "pages", "p%03d.png" % page_no))
                except Exception as exc:
                    warnings.append("render p%d failed: %s" % (page_no, exc))
        elif backend == "pdfplumber":
            page = doc.pages[i]
            width, height = page.width, page.height
            lines = lines_pdfplumber(page, page_no)
            tables, figures = [], []
        elif backend == "pypdf":
            page = doc.pages[i]
            width, height = 612.0, 792.0
            try:
                box = page.mediabox
                width, height = float(box.width), float(box.height)
            except Exception:
                pass
            lines = lines_from_plain_text(page.extract_text() or "", page_no)
            tables, figures = [], []
        else:  # pdftotext: whole document already extracted
            width, height = 612.0, 792.0
            lines = lines_from_plain_text(doc, page_no) if i == 0 else []
            tables, figures = [], []

        page_heights[page_no] = height
        page_widths[page_no] = width
        pages_lines[page_no] = lines
        page_tables[page_no] = tables
        page_figures[page_no] = figures
        pages_meta.append({
            "index": page_no, "width": round(width, 1), "height": round(height, 1),
            "char_count": sum(len(l.text) for l in lines),
            "line_count": len(lines),
            "ocr": page_no in ocr_pages,
        })

    dropped, drop_samples = drop_headers_footers(pages_lines, page_heights, page_widths)

    all_paragraphs = []
    page_column_counts = {}
    page_bands = {}
    for page_no in sorted(pages_lines):
        lines = pages_lines[page_no]
        if not lines:
            page_column_counts[page_no] = 0
            continue
        bands = detect_columns([l.bbox for l in lines], pages_meta[page_no - 1]["width"],
                               pages_meta[page_no - 1]["height"])
        page_bands[page_no] = bands

    # A page whose own geometry is ambiguous (a big figure, a wide table) can be
    # misread as single-column inside an otherwise two-column paper, which is
    # exactly where left and right column lines start merging. When most pages
    # agree on a gutter, ambiguous pages adopt that gutter.
    two_col_pages = [p for p, b in page_bands.items() if len(b) == 2]
    one_col_pages = [p for p, b in page_bands.items() if len(b) == 1]
    if two_col_pages and len(two_col_pages) >= max(2, 0.6 * len(page_bands)):
        gutter = statistics.median(b[1] for p in two_col_pages for b in [page_bands[p][0]])
        for page_no in list(one_col_pages):
            lines = pages_lines[page_no]
            right_start = [ln for ln in lines if ln.bbox[0] >= gutter - 10]
            if len(right_start) < 5:
                continue
            widths = [ln.bbox[2] - ln.bbox[0] for ln in lines]
            left_edge = min((ln.bbox[0] for ln in lines), default=0.0)
            right_edge = max((ln.bbox[2] for ln in lines), default=pages_meta[page_no - 1]["width"])
            page_bands[page_no] = [(left_edge, gutter), (gutter, right_edge)]

    for page_no in sorted(pages_lines):
        lines = pages_lines[page_no]
        if not lines:
            page_column_counts[page_no] = 0
            continue
        bands = page_bands.get(page_no) or [(0.0, pages_meta[page_no - 1]["width"])]
        page_column_counts[page_no] = len(bands)
        ordered = reading_order(lines, pages_meta[page_no - 1]["width"],
                                pages_meta[page_no - 1]["height"], bands=bands)
        all_paragraphs.extend(assemble_paragraphs(ordered))

    body_size = body_font_size(all_paragraphs)
    table_boxes = {pg: [t["bbox"] for t in tbls] for pg, tbls in page_tables.items()}
    figure_boxes = {pg: [f["bbox"] for f in figs] for pg, figs in page_figures.items()}
    blocks, in_references = [], False
    for p in all_paragraphs:
        plain = strip_accents(p["text"]).lower().strip(" .:")
        kind, level = classify(p, body_size, False)
        if kind == "heading":
            if plain in ("references", "bibliography", "参考文献", "literature cited"):
                in_references = True
            elif in_references and (plain.startswith(("appendix", "supplementary", "附录"))
                                    or re.match(r"^[a-z]\.\s+\S", plain)
                                    or level <= 1):
                in_references = False
        elif in_references:
            if _ref_like(p["text"]) or len(p["text"]) < 200:
                kind = "reference"
            else:                       # prose after the list: the appendix, not a citation
                in_references = False
                kind = "paragraph"
        boxes = table_boxes.get(p["page"], [])
        if kind != "table_text" and _inside_table(p["bbox"], boxes):
            kind = "table_text"
        if kind not in ("table_text", "caption") and _inside_table(
                p["bbox"], figure_boxes.get(p["page"], [])):
            kind = "figure_text"
        blocks.append({
            "id": "b%04d" % (len(blocks) + 1),
            "page": p["page"], "bbox": p["bbox"], "type": kind, "level": level,
            "text": p["text"], "size": p["size"], "bold": p["bold"],
            "lines": p["lines"], "font": p["font"],
            "evidence": {"page": p["page"], "bbox": p["bbox"],
                         "method": "text-layer-bbox" if backend in ("pymupdf", "pdfplumber")
                         else "synthetic-line-order",
                         "backend": backend},
        })

    # Reference entries wrap across lines and are frequently broken into separate
    # blocks by the extractor; re-join the continuations so each entry is one record.
    merged_blocks = []
    for b in blocks:
        if b["type"] == "reference" and merged_blocks and merged_blocks[-1]["type"] == "reference":
            starts_new = re.match(r"^\s*(\[\d+\]|\(\d+\)|\d+\.\s|[A-Z][a-z]+,\s|[A-Z]\.\s)", b["text"])
            if not starts_new and (b["text"][:1].islower() or b["text"][:1] in "([0123456789"):
                prev = merged_blocks[-1]
                prev["text"] = (prev["text"] + " " + b["text"]).strip()
                prev["bbox"] = bbox_union(prev["bbox"], b["bbox"])
                prev["evidence"]["bbox"] = prev["bbox"]
                continue
        merged_blocks.append(b)
    blocks = merged_blocks

    # A heading number frequently arrives as its own line/block ("1", "3.1"); fold it
    # into the heading that follows it on the same baseline.
    folded = []
    for b in blocks:
        if folded and b["type"] == "heading" and folded[-1]["type"] == "heading" and \
                re.fullmatch(r"(?:\d+(?:\.\d+)*\.?|[IVXLC]+\.?|[A-Z]\.)", folded[-1]["text"].strip()):
            prev = folded[-1]
            same_line = overlap_1d(b["bbox"][1], b["bbox"][3],
                                   prev["bbox"][1], prev["bbox"][3]) > 0
            just_below = 0 <= (b["bbox"][1] - prev["bbox"][3]) <= max(60.0, 3.5 * max(prev["size"], 8.0))
            if same_line or just_below:
                prev["text"] = (prev["text"].rstrip() + " " + b["text"]).strip()
                prev["bbox"] = bbox_union(prev["bbox"], b["bbox"])
                prev["evidence"]["bbox"] = prev["bbox"]
                prev["level"] = max(prev["level"], b["level"])
                continue
        folded.append(b)
    blocks = folded

    # On page 1 the byline sits between the title and the abstract. Those lines are
    # set large/bold like headings, but they are author names and affiliations, so
    # they must not open sections.
    first_page_blocks = [b for b in blocks if b["page"] == 1]
    if first_page_blocks:
        title_block = max((b for b in first_page_blocks if b["type"] == "heading"),
                          key=lambda b: b["size"], default=None)
        abstract_block = next((b for b in first_page_blocks if b["type"] == "heading"
                               and strip_accents(b["text"]).lower().strip(" .:") == "abstract"), None)
        if title_block and abstract_block and abstract_block["bbox"][1] > title_block["bbox"][3]:
            for b in blocks:
                if b["page"] != 1 or b is title_block or b is abstract_block:
                    continue
                if title_block["bbox"][3] <= b["bbox"][1] < abstract_block["bbox"][1] \
                        and b["type"] in ("heading", "paragraph"):
                    b["type"] = "author"
                    b["level"] = 0

    # sections
    sections, stack = [], []
    for b in blocks:
        if b["type"] == "heading":
            while stack and stack[-1]["level"] >= b["level"]:
                stack.pop()
            sec = {"id": "s%03d" % (len(sections) + 1), "level": b["level"],
                   "title": b["text"], "page": b["page"],
                   "block_id": b["id"], "parent": stack[-1]["id"] if stack else None}
            sections.append(sec)
            stack.append(sec)
    section_of_block = {}
    current = None
    for b in blocks:
        if b["type"] == "heading" and b["text"] == (current or {}).get("title"):
            current = sections[[s["block_id"] for s in sections].index(b["id"])]
        section_of_block[b["id"]] = current["id"] if current else None

    # tables + figures with ids
    tables_out, figures_out, equations_out = [], [], []
    for page_no, tables in page_tables.items():
        for t in tables:
            item = {
                "id": "t%03d" % (len(tables_out) + 1), "page": page_no,
                "bbox": t["bbox"], "n_rows": t["n_rows"], "n_cols": t["n_cols"],
                "markdown": table_to_markdown(t["rows"]), "rows": t["rows"],
                "caption": "",
                "evidence": {"page": page_no, "bbox": t["bbox"],
                             "method": "pymupdf-find-tables", "backend": backend},
            }
            for b in blocks:
                if b["type"] == "caption" and TABLE_CAPTION.match(b["text"]) and b["page"] == page_no:
                    if abs(b["bbox"][1] - t["bbox"][1]) < 120:
                        item["caption"] = b["text"]
                        break
            tables_out.append(item)

    page_sizes = {p["index"]: (p["width"], p["height"]) for p in pages_meta}
    tables_out = merge_continued_tables(tables_out, page_sizes)

    for page_no, figs in page_figures.items():
        for f in figs:
            caption = f["caption"] or ""
            label = ""
            m = FIGURE_CAPTION.match(caption) if caption else None
            if m:
                label = "Figure %s" % m.group(1)
            figures_out.append({
                "id": "f%03d" % (len(figures_out) + 1), "page": page_no,
                "bbox": f["bbox"], "caption": caption, "label": label,
                "evidence": {"page": page_no, "bbox": f["bbox"], "method": "embedded-image",
                             "backend": backend},
            })

    for b in blocks:
        if b["type"] == "equation":
            m = EQUATION_NUMBER.search(b["text"])
            equations_out.append({
                "id": "e%03d" % (len(equations_out) + 1), "page": b["page"],
                "bbox": b["bbox"], "text": b["text"],
                "number": "(%s)" % m.group(1) if m else "",
                "evidence": b["evidence"],
            })

    refs_out = []
    for b in blocks:
        if b["type"] == "reference":
            raw = b["text"]
            doi = DOI_RE.search(raw)
            year = YEAR_RE.search(raw)
            refs_out.append({
                "id": "r%03d" % (len(refs_out) + 1), "page": b["page"],
                "bbox": b["bbox"], "raw": raw,
                "year": year.group(0) if year else "",
                "doi": doi.group(0) if doi else "",
                "evidence": b["evidence"],
            })

    # metadata
    first_page = [b for b in blocks if b["page"] == 1]
    title = ""
    if first_page:
        pw = pages_meta[0]["width"]
        ph = pages_meta[0]["height"]
        candidates = [b for b in first_page
                      if b["bbox"][1] < ph * 0.45                       # title sits at the top
                      and b["bbox"][0] > pw * 0.05 and b["bbox"][2] < pw * 0.95
                      and len(b["text"].strip()) >= 5
                      and b["size"] >= body_size * 1.08]
        if candidates:
            biggest = max(candidates, key=lambda b: (b["size"], len(b["text"])))
            title = biggest["text"]
            # a title that wraps onto a second line is two blocks; join the continuation
            below = [b for b in first_page
                     if b is not biggest and b["bbox"][1] >= biggest["bbox"][3] - 1
                     and b["bbox"][1] - biggest["bbox"][3] < 1.4 * biggest["size"]
                     and abs(b["size"] - biggest["size"]) < 0.12 * biggest["size"]
                     and not SENT_END.search(b["text"])]
            if below:
                title = (title + " " + min(below, key=lambda b: b["bbox"][1])["text"]).strip()
    full_text = "\n".join(b["text"] for b in blocks)
    abstract = ""
    for idx, b in enumerate(blocks):
        if b["type"] == "heading" and strip_accents(b["text"]).lower().strip(" .:") == "abstract":
            if idx + 1 < len(blocks):
                abstract = blocks[idx + 1]["text"]
            break
    doi = DOI_RE.search(full_text[:6000])
    arxiv = ARXIV_RE.search(full_text[:6000])
    authors = []
    if first_page and title:
        title_block = None
        for b in first_page:
            if b["text"].strip() == title.strip():
                title_block = b
                break
        abstract_block = None
        for b in first_page:
            if b["type"] == "heading" and strip_accents(b["text"]).lower().strip(" .:") == "abstract":
                abstract_block = b
                break
        # a title split over two blocks means the zone starts below the last of them
        title_parts = [b for b in first_page
                       if b["text"].strip() and b["text"].strip() in title]
        y_from = max((b["bbox"][3] for b in title_parts), default=None)
        if y_from is None:
            y_from = title_block["bbox"][3] if title_block else 0.0
        y_to = abstract_block["bbox"][1] if abstract_block else \
            y_from + pages_meta[0]["height"] * 0.30
        for b in first_page:
            if b is title_block or b["bbox"][1] < y_from - 2 or b["bbox"][1] > y_to:
                continue
            text = b["text"].strip()
            if len(text) > 120 or text.lower().startswith(("provided proper", "arxiv")):
                continue
            name_like = bool(re.search(r"([A-Z][\w'’.\-]+[ ]){1,3}[A-Z][\w'’.\-]+", text)) \
                or "@" in text or "∗" in text or "†" in text
            affil_like = bool(re.search(
                r"(University|Institute|Department|College|Laborator|Research|School|Academy|"
                r"Google|Microsoft|Meta|OpenAI|Inc\.|Ltd)", text, re.I))
            if b["type"] in ("paragraph", "author") and (name_like or affil_like):
                authors.append(text)
            if len(authors) >= 12:
                break

    # A body block that straddles the gutter on a multi-column page is the
    # signature of a column merge; report the count instead of hiding it.
    cross_column = []
    for b in blocks:
        bands = page_bands.get(b["page"]) or []
        if len(bands) < 2 or b["type"] in ("table", "table_text", "figure_text", "caption",
                                           "author", "heading", "equation"):
            continue
        col_width = max(band[1] - band[0] for band in bands)
        # wider than a column and positioned across the gutter: a merged block
        if (b["bbox"][2] - b["bbox"][0]) > col_width * 1.15:
            cross_column.append(b["id"])

    total_chars = sum(p["char_count"] for p in pages_meta)
    no_text_pages = [p["index"] for p in pages_meta if p["char_count"] < 30]
    quality = {
        "text_coverage": round(total_chars / float(max(1, n_pages * 1200)), 3),
        "pages_without_text": no_text_pages,
        "tables_detected": len(tables_out),
        "figures_detected": len(figures_out),
        "equations_detected": len(equations_out),
        "references_detected": len(refs_out),
        "sections_detected": len(sections),
        "header_footer_lines_removed": sum(len(v) for v in dropped.values()),
        "ocr_pages": ocr_pages,
        "coordinates": "real" if backend in ("pymupdf", "pdfplumber") else "synthetic",
        "body_font_size": body_size,
        "cross_column_blocks": len(cross_column),
        "cross_column_examples": cross_column[:10],
        "single_column_pages": sum(1 for v in page_column_counts.values() if v <= 1),
        "two_column_pages": sum(1 for v in page_column_counts.values() if v == 2),
        "multi_column_pages": sum(1 for v in page_column_counts.values() if v > 2),
    }
    if no_text_pages:
        warnings.append("%d page(s) have no usable text layer: %s" % (len(no_text_pages), no_text_pages))
        if ocr != "off":
            warnings.append("OCR was requested but no OCR backend was used in this run; "
                            "text for those pages is missing rather than invented")

    state = "ok"
    reasons = []
    if not blocks and n_pages and len(no_text_pages) >= n_pages:
        state = "partial"
        reasons = ["image-only PDF: no text layer on any of %d pages, and no OCR engine was "
                   "available in this environment; page images are reported, text is not guessed"
                   % n_pages]
    elif not blocks:
        state, reasons = "failed", ["no text could be extracted"]
    elif no_text_pages and len(no_text_pages) >= max(1, n_pages // 2):
        state, reasons = "partial", ["scanned pages without text layer: %d/%d" % (len(no_text_pages), n_pages)]
    elif ocr_pages:
        state, reasons = "partial", ["%d page(s) read by OCR; characters may be misrecognised" % len(ocr_pages)]
    elif backend not in ("pymupdf", "pdfplumber"):
        state = "partial"
        reasons = ["no layout backend (PyMuPDF/pdfplumber missing): reading order is line-based and "
                   "bbox values are synthetic, so verify positions against the PDF"]
    elif blocks and len(cross_column) > max(3, 0.08 * len(blocks)):
        state = "partial"
        reasons = ["%d body blocks straddle the column gutter (pages %s): reading order may mix "
                   "columns there" % (len(cross_column),
                                      sorted({b["page"] for b in blocks if b["id"] in set(cross_column)})[:5])]
    elif quality["text_coverage"] < 0.05:
        state, reasons = "partial", ["very low text coverage"]

    document = {
        "schema": "dsh-pdf-parse/1.0",
        "parser_version": VERSION,
        "input": {"path": os.path.abspath(path), "sha256": file_sha256(path),
                  "bytes": os.path.getsize(path), "pages": n_pages},
        "backend": backend,
        "metadata": {
            "title": title, "authors": authors, "abstract": abstract,
            "doi": doi.group(0) if doi else "", "arxiv_id": arxiv.group(1) if arxiv else "",
        },
        "pages": [{**p, "columns": page_column_counts.get(p["index"], 0),
                   "header_footer_removed": dropped.get(p["index"], [])} for p in pages_meta],
        "blocks": blocks,
        "sections": sections,
        "tables": tables_out,
        "figures": figures_out,
        "equations": equations_out,
        "references": refs_out,
        "quality": quality,
        "status": {"state": state, "reasons": reasons},
        "warnings": warnings,
        "elapsed_s": round(time.time() - started, 2),
    }
    return document


# --------------------------------------------------------------------------
# writers
# --------------------------------------------------------------------------

OUT_DIR = "."


def write_outputs(document, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(os.path.join(out_dir, "pages"), exist_ok=True)
    with open(os.path.join(out_dir, "document.json"), "w", encoding="utf-8") as fh:
        json.dump(document, fh, ensure_ascii=False, indent=1)

    by_page = {}
    for b in document.get("blocks", []):
        by_page.setdefault(b["page"], []).append(b)
    for page_no, items in by_page.items():
        with open(os.path.join(out_dir, "pages", "p%03d.txt" % page_no), "w", encoding="utf-8") as fh:
            for b in items:
                fh.write("[%s]\t%s\n\n" % (b["type"], b["text"]))

    md = ["# %s" % (document["metadata"].get("title") or "Parsed document"), ""]
    md.append("- backend: `%s`" % document["backend"])
    md.append("- pages: %d" % document["input"]["pages"])
    md.append("- status: **%s**" % document["status"]["state"])
    md.append("")
    for b in document.get("blocks", []):
        if b["type"] == "heading":
            md.append("\n%s %s" % ("#" * min(6, b["level"] + 1), b["text"]))
        elif b["type"] in ("caption", "reference"):
            md.append("> %s" % b["text"])
        else:
            md.append(b["text"])
    md.append("\n## Tables\n")
    for t in document.get("tables", []):
        md.append("\n**Table %s** (page %d)\n" % (t["id"], t["page"]))
        md.append(t["markdown"])
    with open(os.path.join(out_dir, "document.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(md))

    with open(os.path.join(out_dir, "evidence.jsonl"), "w", encoding="utf-8") as fh:
        for b in document.get("blocks", []):
            fh.write(json.dumps({"id": b["id"], "type": b["type"], "page": b["page"],
                                 "bbox": b["bbox"], "text_sha1": sha1(b["text"]),
                                 "text": b["text"][:160]}, ensure_ascii=False) + "\n")
        for t in document.get("tables", []):
            fh.write(json.dumps({"id": t["id"], "type": "table", "page": t["page"],
                                 "bbox": t["bbox"], "text_sha1": sha1(t["markdown"])},
                                ensure_ascii=False) + "\n")

    meta = {"parser_version": VERSION, "backend": document["backend"],
            "elapsed_s": document["elapsed_s"], "warnings": document["warnings"],
            "status": document["status"]}
    with open(os.path.join(out_dir, "meta.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=1)


def main(argv=None):
    global OUT_DIR
    ap = argparse.ArgumentParser(description="Layout-aware PDF parser")
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--render", action="store_true", help="write page PNGs for evidence")
    ap.add_argument("--ocr", choices=["auto", "off", "force"], default="auto")
    args = ap.parse_args(argv)
    OUT_DIR = args.out

    if not os.path.isfile(args.pdf):
        print(json.dumps({"status": {"state": "failed", "reasons": ["file not found: %s" % args.pdf]}},
                         ensure_ascii=False))
        return 2
    try:
        document = parse(args.pdf, render=args.render, ocr=args.ocr)
    except Exception as exc:
        print(json.dumps({"status": {"state": "failed", "reasons": ["parser crashed: %s" % exc]}},
                         ensure_ascii=False))
        return 3
    write_outputs(document, args.out)
    summary = {
        "status": document.get("status"),
        "backend": document.get("backend"),
        "pages": document.get("input", {}).get("pages"),
        "blocks": len(document.get("blocks", [])),
        "tables": len(document.get("tables", [])),
        "figures": len(document.get("figures", [])),
        "equations": len(document.get("equations", [])),
        "references": len(document.get("references", [])),
        "sections": len(document.get("sections", [])),
        "quality": document.get("quality"),
        "warnings": document.get("warnings", [])[:6],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0 if document.get("status", {}).get("state") != "failed" else 4


if __name__ == "__main__":
    sys.exit(main())
