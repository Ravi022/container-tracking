"""A tiny PDF writer for one landscape A4 table (no third-party package needed). Standard Helvetica fonts only."""
from __future__ import annotations

from typing import List, Sequence, Tuple

# Helvetica character widths (1000 units per em) for ASCII 32..126
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
      1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
      333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584]
PAGE_W, PAGE_H, MARGIN = 842.0, 595.0, 28.0
FILLS = {"crit": (0.99, 0.90, 0.89), "warn": (0.99, 0.93, 0.83), "late": (0.99, 0.93, 0.83)}


def _clean(s: str) -> str:
    s = (s or "").replace("→", ">").replace("–", "-").replace("—", "-").replace("×", "x")
    return s.encode("cp1252", "replace").decode("cp1252")


def _w(s: str, size: float, bold: bool = False) -> float:
    return sum(_W[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in s) * size / 1000.0 * (1.07 if bold else 1)


def _wrap(s: str, width: float, size: float, bold: bool = False) -> List[str]:
    lines, cur = [], ""
    for word in _clean(s).split():
        while _w(word, size, bold) > width and len(word) > 1:          # a single long word: cut it
            k = len(word)
            while k > 1 and _w(word[:k], size, bold) > width:
                k -= 1
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(word[:k])
            word = word[k:]
        t = (cur + " " + word).strip()
        if _w(t, size, bold) <= width:
            cur = t
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines or [""]


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def table_pdf(title: str, stamp: str, summary: str, cols: Sequence[Tuple[str, float]], rows: Sequence[Tuple[List[str], str]], footer: str) -> bytes:
    size, line_h, pad = 6.6, 8.0, 3.0
    total_w = sum(w for _, w in cols)
    avail = PAGE_W - 2 * MARGIN
    widths = [avail * w / total_w for _, w in cols]
    pages: List[List[str]] = []
    ops: List[str] = []
    y = 0.0

    def text(x, yy, s, bold=False, sz=size, color=(0.08, 0.09, 0.11)):
        ops.append("BT /F%d %.1f Tf %.2f %.2f %.2f rg %.1f %.1f Td (%s) Tj ET" % (2 if bold else 1, sz, color[0], color[1], color[2], x, yy, _esc(_clean(s))))

    def rect(x, yy, w, h, rgb):
        ops.append("%.2f %.2f %.2f rg %.1f %.1f %.1f %.1f re f" % (rgb[0], rgb[1], rgb[2], x, yy, w, h))

    def header(first):
        nonlocal y
        y = PAGE_H - MARGIN
        text(MARGIN, y - 14, title, True, 16, (0.04, 0.42, 0.36))
        text(PAGE_W - MARGIN - _w(stamp, 8), y - 12, stamp, False, 8, (0.42, 0.44, 0.47))
        y -= 28
        if first:
            text(MARGIN, y - 8, summary, True, 9)
            y -= 20
        hh = max(len(_wrap(c, widths[i] - 2 * pad, size, True)) for i, (c, _) in enumerate(cols)) * line_h + 2 * pad
        rect(MARGIN, y - hh, avail, hh, (0.04, 0.42, 0.36))
        x = MARGIN
        for i, (c, _) in enumerate(cols):
            for k, ln in enumerate(_wrap(c, widths[i] - 2 * pad, size, True)):
                text(x + pad, y - pad - line_h * (k + 1) + 2, ln, True, size, (1, 1, 1))
            x += widths[i]
        y -= hh

    def close():
        text(MARGIN, 14, footer, False, 6.5, (0.42, 0.44, 0.47))
        pages.append(ops[:])
        ops.clear()

    header(True)
    for n, (cells, tone) in enumerate(rows):
        wrapped = [_wrap(c, widths[i] - 2 * pad, size) for i, c in enumerate(cells)]
        h = max(len(w) for w in wrapped) * line_h + 2 * pad
        if y - h < MARGIN + 14:
            close()
            header(False)
        if tone in FILLS:
            rect(MARGIN, y - h, avail, h, FILLS[tone])
        elif n % 2:
            rect(MARGIN, y - h, avail, h, (0.97, 0.97, 0.95))
        x = MARGIN
        for i, w in enumerate(wrapped):
            for k, ln in enumerate(w):
                text(x + pad, y - pad - line_h * (k + 1) + 2, ln, i == 1)
            x += widths[i]
        ops.append("0.88 0.87 0.84 RG 0.4 w %.1f %.1f m %.1f %.1f l S" % (MARGIN, y - h, MARGIN + avail, y - h))
        y -= h
    close()

    objs: List[bytes] = []
    n_pages = len(pages)
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join("%d 0 R" % (5 + 2 * i) for i in range(n_pages))
    objs.append(("<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, n_pages)).encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    for i, p in enumerate(pages):
        stream = "\n".join(p + ["BT /F1 6.5 Tf 0.42 0.44 0.47 rg %.1f 14 Td (Page %d of %d) Tj ET" % (PAGE_W - MARGIN - 40, i + 1, n_pages)]).encode("cp1252", "replace")
        objs.append(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %.0f %.0f] /Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>"
                     % (PAGE_W, PAGE_H, 6 + 2 * i)).encode())
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, x)
    return bytes(out)
