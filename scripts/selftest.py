#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline self-test: build the example PDF, parse it, self-check the result.

Proves the Skill runs end to end in this environment without any network access
and without touching a real case. Exit 0 only when every stage passes.

Usage:
  python3 scripts/selftest.py [--workdir /tmp/pdf-skill-selftest]
"""

import argparse
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def run(cmd, **kwargs):
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", default="")
    args = ap.parse_args(argv)
    work = args.workdir or tempfile.mkdtemp(prefix="pdf-skill-selftest-")
    os.makedirs(work, exist_ok=True)
    out_dir = os.path.join(work, "out")

    steps = []

    pdf = os.path.join(work, "mini.pdf")
    r = run([sys.executable, os.path.join(HERE, "make_mini_example.py"), "--out", pdf])
    steps.append({"step": "build_example", "ok": r.returncode == 0,
                  "detail": (r.stderr or r.stdout).strip()[:300]})

    case = os.path.join(ROOT, "examples", "mini", "case.json")
    r = run([sys.executable, os.path.join(HERE, "parse_case.py"),
             "--case", case, "--out", out_dir, "--pdf", pdf])
    steps.append({"step": "parse", "ok": r.returncode == 0,
                  "detail": (r.stderr or r.stdout).strip()[:300]})

    result_path = os.path.join(out_dir, "result.json")
    steps.append({"step": "result_written", "ok": os.path.isfile(result_path),
                  "detail": result_path})

    if os.path.isfile(result_path):
        r = run([sys.executable, os.path.join(HERE, "selfcheck.py"), "--result", result_path])
        passed = r.returncode == 0
        detail = ""
        try:
            report = json.loads(r.stdout)
            detail = "failures: %s" % report.get("failures")
        except Exception:
            detail = (r.stdout or r.stderr)[:300]
        steps.append({"step": "selfcheck", "ok": passed, "detail": detail})

        with open(result_path, encoding="utf-8") as fh:
            result = json.load(fh)
        steps.append({"step": "has_sections", "ok": len(result.get("sections", [])) >= 2,
                      "detail": "%d sections" % len(result.get("sections", []))})
        steps.append({"step": "has_tables", "ok": len(result.get("tables", [])) >= 1,
                      "detail": "%d tables" % len(result.get("tables", []))})
        steps.append({"step": "evidence_pages", "ok": all(e.get("page") for e in result.get("evidence", [])[:5]),
                      "detail": "evidence rows carry page numbers"})

    ok = all(s["ok"] for s in steps)
    print(json.dumps({"pass": ok, "workdir": work, "steps": steps}, ensure_ascii=False, indent=1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
