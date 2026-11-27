#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the tiny two-column example PDF used by examples/mini.

Keeping the sample as a generator (instead of shipping a binary) keeps the Skill
package within the "text resources only" rule while still giving a runnable
example. Requires PyMuPDF.

Usage:
  python3 scripts/make_mini_example.py [--out examples/mini/mini-columns.pdf]
"""

import argparse
import os
import sys

LEFT = [
    ("1 Introduction", 12, True),
    ("Column detection must survive spanning elements.", 9, False),
    ("A naive projection merges the two columns whenever a", 9, False),
    ("wide footnote crosses the gutter. The occupancy grid", 9, False),
    ("keeps the gutter because it is empty for most of the", 9, False),
    ("page height, not for every single block.", 9, False),
    ("", 9, False),
    ("2 Method", 12, True),
    ("Text blocks are ordered per column, with spanning", 9, False),
    ("blocks acting as barriers between column segments.", 9, False),
]
RIGHT = [
    ("", 9, False),
    ("3 Results", 12, True),
    ("Table 1 reports the measured coverage on three", 9, False),
    ("documents, including one scanned paper.", 9, False),
    ("", 9, False),
    ("4 Conclusion", 12, True),
    ("Reading order can be recovered from geometry alone", 9, False),
    ("when spanning furniture is treated explicitly.", 9, False),
]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "..", "examples", "mini", "mini-columns.pdf"))
    args = ap.parse_args(argv)
    try:
        import pymupdf
    except ImportError:
        print("PyMuPDF is required to build the example PDF", file=sys.stderr)
        return 2

    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 70), "Mini two-column sample (generated, not a real case)",
                     fontsize=13, fontname="helv")
    y = 110
    for text, size, bold in LEFT:
        if text:
            page.insert_text((60, y), text, fontsize=size, fontname="hebo" if bold else "helv")
        y += 16
    y = 110
    for text, size, bold in RIGHT:
        if text:
            page.insert_text((320, y), text, fontsize=size, fontname="hebo" if bold else "helv")
        y += 16
    page.insert_text((60, 560), "Table 1: coverage on three documents (example data)",
                     fontsize=8, fontname="helv")
    rows = [["Document", "Pages", "Coverage"],
            ["two-column paper", "8", "98%"],
            ["scanned report", "12", "71%"],
            ["preprint", "4", "96%"]]
    top, height, width = 572, 16, [150, 70, 90]
    for r, row in enumerate(rows):
        x = 60
        for c, cell in enumerate(row):
            page.insert_text((x + 3, top + 12 + r * height), cell, fontsize=8)
            x += width[c]
    total_w = sum(width)
    for r in range(len(rows) + 1):
        y = top + r * height
        page.draw_line((60, y), (60 + total_w, y), width=0.6)
    x = 60
    for w in [0] + width:
        x += w
        page.draw_line((x, top), (x, top + height * len(rows)), width=0.6)

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    doc.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
