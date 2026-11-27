#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Self-check a result.json before handing it in.

Every check is mechanical and reports a machine-readable code, so an agent can
fix the named problem instead of guessing. Exit code 0 only when no check fails.

Usage:
  python selfcheck.py --result /app/output/result.json [--case /input/case.json]
"""

import argparse
import json
import os
import sys

REQUIRED_STATES = ("ok", "partial", "failed")


def page_dims(result):
    return {p["index"]: (p.get("width") or 0, p.get("height") or 0)
            for p in result.get("pages", [])}


def install_checks(skill_dir):
    """Verify the Skill itself is intact, not just the result.json.

    A half-copied skill (SKILL.md without scripts/, or a missing reference file)
    fails in confusing ways at run time; these checks say exactly what is missing.
    """
    import re
    checks = []
    skill_md = os.path.join(skill_dir, "SKILL.md")
    exists = os.path.isfile(skill_md)
    checks.append({"code": "skill_md_present", "ok": exists, "detail": skill_md})
    if not exists:
        return checks
    with open(skill_md, encoding="utf-8") as fh:
        text = fh.read()
    name = re.search(r"^name:\s*(\S+)", text, re.M)
    desc = re.search(r"^description:\s*\S+", text, re.M)
    checks.append({"code": "skill_frontmatter", "ok": bool(name and desc),
                   "detail": "name=%s description=%s" % (bool(name), bool(desc))})
    refs = sorted(set(re.findall(r"(?:scripts|reference|examples)/[\w\-./]+", text)))
    missing = [r for r in refs if not os.path.exists(os.path.join(skill_dir, r.replace("/", os.sep)))]
    checks.append({"code": "skill_references", "ok": not missing,
                   "detail": "missing: %s" % missing[:5] if missing else "%d references resolve" % len(refs)})
    return checks


def run_checks(result, case=None):
    checks = []

    def add(code, ok, detail=""):
        checks.append({"code": code, "ok": bool(ok), "detail": detail})

    add("case_id_present", bool(result.get("case_id")), str(result.get("case_id")))
    status = result.get("status") or {}
    state = status.get("state")
    add("status_valid", state in REQUIRED_STATES, str(state))
    add("status_reasons", state != "failed" or bool(status.get("reasons")),
        "; ".join(status.get("reasons", []) or []))
    blocks = result.get("blocks") or []
    add("blocks_present", len(blocks) > 0, "%d blocks" % len(blocks))

    dims = page_dims(result)
    bad_bbox, bad_page, empty_text = 0, 0, 0
    for b in blocks:
        text = (b.get("text") or "").strip()
        if not text:
            empty_text += 1
        page = b.get("page")
        if not isinstance(page, int) or page < 1:
            bad_page += 1
            continue
        bbox = b.get("bbox") or []
        if len(bbox) != 4 or not all(isinstance(v, (int, float)) for v in bbox):
            bad_bbox += 1
            continue
        w, h = dims.get(page, (0, 0))
        if w and h and (bbox[2] > w + 2 or bbox[3] > h + 2 or bbox[0] < -2 or bbox[1] < -2):
            bad_bbox += 1
    add("block_pages", bad_page == 0, "%d bad page refs" % bad_page)
    add("block_bboxes", bad_bbox == 0, "%d bboxes outside page" % bad_bbox)
    add("block_text", empty_text == 0, "%d empty blocks" % empty_text)

    tables = result.get("tables") or []
    bad_tables = [t.get("id") for t in tables
                  if not (t.get("markdown") or "").strip() or (t.get("n_rows") or 0) < 2]
    add("tables_wellformed", not bad_tables, "broken: %s" % bad_tables[:5])

    evidence = result.get("evidence") or []
    with_bbox = sum(1 for e in evidence if len(e.get("bbox") or []) == 4)
    ratio = (with_bbox / float(len(evidence))) if evidence else 0.0
    add("evidence_locatable", ratio >= 0.9, "%.2f of evidence rows carry a bbox" % ratio)

    declared = (result.get("contract_fields") or {}).get("declared") or []
    filled = result.get("contract") or {}
    missing = [k for k in declared if k not in filled]
    add("contract_complete", not missing, "missing: %s" % missing[:5])
    unfilled = (result.get("contract_fields") or {}).get("unfilled") or []
    add("contract_nonempty", not unfilled, "empty: %s" % unfilled[:5])

    text = result.get("full_text") or ""
    replacement = text.count("\ufffd")
    add("encoding_clean", replacement <= max(3, len(text) // 200),
        "%d replacement chars in %d" % (replacement, len(text)))
    add("text_size", len(text) > 500, "%d chars" % len(text))

    quality = result.get("quality") or {}
    no_text_pages = quality.get("pages_without_text") or []
    if no_text_pages:
        add("scanned_pages_flagged", state == "partial",
            "pages without text: %s" % no_text_pages[:10])
    if quality.get("coordinates") == "synthetic":
        add("synthetic_coords_flagged", state == "partial",
            "bbox is synthetic; status must be partial so the reader knows")
    cross = quality.get("cross_column_blocks") or 0
    blocks_n = max(1, len(blocks))
    add("column_merge_flagged", cross <= max(3, 0.08 * blocks_n) or state == "partial",
        "%d blocks straddle the gutter" % cross)

    if case is not None:
        add("case_matched", True, "case.json was readable")

    failures = [c for c in checks if not c["ok"]]
    return {"pass": not failures, "score_like": len(checks) - len(failures),
            "total_checks": len(checks), "checks": checks,
            "failures": [c["code"] for c in failures]}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default="/app/output/result.json")
    ap.add_argument("--case", default="")
    ap.add_argument("--skill-dir", default="",
                    help="Skill root to verify (default: the directory above scripts/)")
    args = ap.parse_args(argv)

    skill_dir = args.skill_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    install = install_checks(skill_dir)

    if not os.path.isfile(args.result):
        print(json.dumps({"pass": False, "failures": ["result.json missing"],
                          "path": args.result, "install_checks": install},
                         ensure_ascii=False, indent=1))
        return 2
    with open(args.result, "r", encoding="utf-8") as fh:
        result = json.load(fh)
    case = None
    if args.case and os.path.isfile(args.case):
        with open(args.case, "r", encoding="utf-8") as fh:
            case = json.load(fh)
    report = run_checks(result, case)
    report["checks"] = install + report["checks"]
    bad = [c for c in report["checks"] if not c["ok"]]
    report["pass"] = not bad
    report["failures"] = [c["code"] for c in bad]
    report["total_checks"] = len(report["checks"])
    report["path"] = os.path.abspath(args.result)
    report["skill_dir"] = skill_dir
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
