#!/usr/bin/env python3
"""Evaluate .pr-review/policy.yaml against the PR (title, ticket, diff). Writes policy.json."""
import argparse
import fnmatch
import json
import re
import sys

import yaml


def match(path, pattern):
    return fnmatch.fnmatch(path, pattern) or fnmatch.fnmatch(path, pattern.replace("**/", ""))


def parse_diff(diff_text):
    """Return {file: [added lines]} from a unified diff."""
    files, current = {}, None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            path = line[4:].strip()
            current = None if path == "/dev/null" else re.sub(r"^b/", "", path)
            if current:
                files.setdefault(current, [])
        elif line.startswith("+") and not line.startswith("+++") and current:
            files[current].append(line[1:])
    return files


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default=".pr-review/policy.yaml")
    ap.add_argument("--title", required=True)
    ap.add_argument("--ticket", required=True)
    ap.add_argument("--diff", required=True)
    ap.add_argument("--numstat", required=True, help="git diff --numstat output")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    with open(args.policy, encoding="utf-8") as fh:
        policy = yaml.safe_load(fh)
    with open(args.ticket, encoding="utf-8") as fh:
        ticket = json.load(fh)
    with open(args.diff, encoding="utf-8") as fh:
        added = parse_diff(fh.read())
    numstat = {}
    with open(args.numstat, encoding="utf-8") as fh:
        for line in fh:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 3:
                a, d, p = parts
                numstat[p] = (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)

    exclude = policy.get("review_scope", {}).get("exclude", [])
    in_scope = [p for p in numstat if not any(match(p, e) for e in exclude)]
    results = []
    for rule in policy.get("rules", []):
        t, ok, detail = rule["type"], True, ""
        if t == "title_regex":
            ok = re.search(rule["pattern"], args.title) is not None
            detail = f"title: {args.title!r}"
        elif t == "ticket_present":
            ok = bool(ticket.get("found") and ticket.get("description"))
            detail = f"{ticket.get('key')} from {ticket.get('source')}" if ok else (ticket.get("error") or "ticket has no description")
        elif t == "max_changed_lines":
            total = sum(numstat[p] for p in in_scope)
            ok = total <= rule["max"]
            detail = f"{total} changed lines in scope (max {rule['max']})"
        elif t == "tests_with_source":
            src = [p for p in in_scope if match(p, rule["source_glob"]) and not match(p, rule["test_glob"])]
            tst = [p for p in in_scope if match(p, rule["test_glob"])]
            ok = not src or bool(tst)
            detail = f"source changed: {src or 'none'}; tests changed: {tst or 'none'}"
        elif t == "forbidden_added_regex":
            hits = [f"{p}: {l.strip()[:80]}" for p, lines in added.items()
                    if p in in_scope for l in lines if re.search(rule["pattern"], l)]
            ok = not hits
            detail = "; ".join(hits[:5]) if hits else "no match in added lines"
        elif t == "protected_paths":
            hits = sorted(p for p in numstat if any(match(p, g) for g in rule["paths"]))
            ok = not hits
            detail = f"touched: {', '.join(hits)}" if hits else "not touched"
        else:
            detail = f"unknown rule type {t}"
        results.append({"id": rule["id"], "description": rule["description"], "severity": rule["severity"],
                         "passed": ok, "detail": detail})

    out = {"rules": results,
           "errors": sum(1 for r in results if not r["passed"] and r["severity"] == "error"),
           "warnings": sum(1 for r in results if not r["passed"] and r["severity"] == "warn")}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=2)
    print(f"policy: {out['errors']} errors, {out['warnings']} warnings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
