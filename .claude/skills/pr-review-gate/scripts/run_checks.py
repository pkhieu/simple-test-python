#!/usr/bin/env python3
"""Deterministic checks for the PR review gate.

  tests    : pytest + coverage (junit xml + coverage json)
  security : bandit on base and head (only NEW findings count), optional semgrep with
             local rules, gitleaks over the PR commit range
Writes checks.json into the output directory. Never exits non-zero on findings:
the gate (gate.py) decides PASS/FAIL.
"""
import argparse
import json
import os
import shutil
import subprocess  # nosec B404 - runs local scanners with fixed argument lists
import sys
import xml.etree.ElementTree as ET  # nosec B405 - parses our own junit output
from collections import Counter

EXCLUDE_DIRS = "./.git,./.codegraph,./.venv,./venv,./.pr-review,./.claude,./tests"


def run(cmd, cwd=None):
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)  # nosec B603
    return proc.returncode, proc.stdout, proc.stderr


def check_tests(head, out):
    junit = os.path.join(out, "junit.xml")
    cov = os.path.join(out, "coverage.json")
    code, stdout, stderr = run([sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}",
                                "--ignore=.pr-review", "--ignore=.claude", "--cov=.", f"--cov-report=json:{cov}",
                                "--cov-config=.coveragerc"], cwd=head)
    res = {"ran": os.path.exists(junit), "exit_code": code, "total": 0, "failed": 0, "errors": 0,
           "skipped": 0, "coverage": None, "failures": [], "log_tail": (stdout + stderr)[-1500:]}
    if res["ran"]:
        root = ET.parse(junit).getroot()  # nosec B314
        suites = [root] if root.tag == "testsuite" else list(root)
        for s in suites:
            res["total"] += int(s.get("tests", 0))
            res["failed"] += int(s.get("failures", 0))
            res["errors"] += int(s.get("errors", 0))
            res["skipped"] += int(s.get("skipped", 0))
            for case in s.iter("testcase"):
                for bad in list(case.findall("failure")) + list(case.findall("error")):
                    res["failures"].append(f"{case.get('classname')}.{case.get('name')}: {(bad.get('message') or '')[:200]}")
    if os.path.exists(cov):
        with open(cov, encoding="utf-8") as fh:
            res["coverage"] = round(json.load(fh)["totals"]["percent_covered"], 1)
    return res


def bandit_scan(root, out_file):
    if not shutil.which("bandit"):
        return None
    run(["bandit", "-r", ".", "-f", "json", "-o", out_file, "-x", EXCLUDE_DIRS, "-q"], cwd=root)
    if not os.path.exists(out_file):
        return []
    with open(out_file, encoding="utf-8") as fh:
        data = json.load(fh)
    return [{"tool": "bandit", "rule": r["test_id"], "severity": r["issue_severity"].lower(),
             "confidence": r["issue_confidence"].lower(), "file": os.path.normpath(r["filename"]),
             "line": r["line_number"], "title": r["issue_text"], "code": r.get("code", "").strip()[:200]}
            for r in data.get("results", [])]


def semgrep_scan(root, rules, out_file):
    if not shutil.which("semgrep") or not os.path.exists(rules):
        return None
    run(["semgrep", "scan", "--config", rules, "--json", "--metrics=off", "--quiet",
         "--exclude", ".pr-review", "--exclude", ".claude", "--exclude", ".codegraph", "--exclude", "tests", "-o", out_file, "."], cwd=root)
    if not os.path.exists(out_file):
        return []
    with open(out_file, encoding="utf-8") as fh:
        data = json.load(fh)
    sev = {"ERROR": "high", "WARNING": "medium", "INFO": "low"}
    return [{"tool": "semgrep", "rule": r["check_id"].split(".")[-1], "severity": sev.get(r["extra"]["severity"], "low"),
             "confidence": "medium", "file": os.path.normpath(r["path"]), "line": r["start"]["line"],
             "title": r["extra"]["message"], "code": ""} for r in data.get("results", [])]


def new_findings(base, head):
    """Baseline diff: a finding is NEW when head has more of (tool, rule, file, title) than base."""
    key = lambda f: (f["tool"], f["rule"], f["file"], f["title"])
    budget = Counter(key(f) for f in base or [])
    new, existing = [], []
    for f in head or []:
        if budget[key(f)] > 0:
            budget[key(f)] -= 1
            existing.append(f)
        else:
            new.append(f)
    return new, existing


def gitleaks_scan(head, base_ref, head_ref, out):
    exe = shutil.which("gitleaks")
    if not exe:
        return None
    report = os.path.join(out, "gitleaks.json")
    run([exe, "git", "--no-banner", "--redact", "--exit-code", "0", "--report-format", "json",
         "--report-path", report, f"--log-opts={base_ref}..{head_ref}", "."], cwd=head)
    if not os.path.exists(report):
        return []
    with open(report, encoding="utf-8") as fh:
        data = json.load(fh) or []
    return [{"rule": d.get("RuleID"), "file": d.get("File"), "line": d.get("StartLine"),
             "commit": (d.get("Commit") or "")[:8]} for d in data]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--head", default=".")
    ap.add_argument("--base-dir", required=True, help="checkout of the base commit")
    ap.add_argument("--base-ref", required=True)
    ap.add_argument("--head-ref", required=True)
    ap.add_argument("--semgrep-rules", default=".pr-review/semgrep-rules.yml")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    out = os.path.abspath(args.out)

    tests = check_tests(args.head, out)
    sec_tools, head_all, base_all = [], [], []
    for name, fn in (("bandit", lambda r, o: bandit_scan(r, o)),
                     ("semgrep", lambda r, o: semgrep_scan(r, os.path.abspath(os.path.join(args.head, args.semgrep_rules)), o))):
        h = fn(args.head, os.path.join(out, f"{name}-head.json"))
        b = fn(args.base_dir, os.path.join(out, f"{name}-base.json"))
        if h is not None:
            sec_tools.append(name)
            head_all += h
            base_all += b or []
    new, existing = new_findings(base_all, head_all)
    secrets = gitleaks_scan(args.head, args.base_ref, args.head_ref, out)
    if secrets is not None:
        sec_tools.append("gitleaks")

    result = {
        "tests": tests,
        "security": {
            "tools": sec_tools,
            "new": new,
            "existing": existing,
            "secrets": secrets or [],
            "secrets_scanned": secrets is not None,
        },
    }
    with open(os.path.join(out, "checks.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(f"tests: {tests['total']} run, {tests['failed']} failed, {tests['errors']} errors, coverage {tests['coverage']}%")
    print(f"security ({', '.join(sec_tools)}): {len(new)} new, {len(existing)} pre-existing, {len(secrets or [])} secrets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
