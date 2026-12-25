#!/usr/bin/env python3
"""Aggregate all results, score each dimension, apply gate.yaml and render the PR comment.

Exit code: 0 = PASS, 1 = FAIL (use --no-fail to always exit 0).
Outputs: gate-result.json and comment.md in the output directory.
"""
import argparse
import datetime
import json
import os
import sys

import yaml

MARKER = os.environ.get("PR_GATE_MARKER", "<!-- pr-review-gate -->")  # sticky-comment key
ICON = {True: "PASS", False: "FAIL", None: "SKIPPED"}


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dedupe(items):
    seen, out = set(), []
    for i in items:
        k = i.strip().lower()
        if k and k not in seen:
            seen.add(k)
            out.append(i.strip())
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--gate", default=".pr-review/gate.yaml")
    ap.add_argument("--title", required=True)
    ap.add_argument("--head-sha", default="")
    ap.add_argument("--no-fail", action="store_true")
    args = ap.parse_args()
    o = args.out

    with open(args.gate, encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)
    hard, weights, sc = cfg["hard_rules"], cfg["weights"], cfg["score"]
    ticket = load(os.path.join(o, "ticket.json"), {})
    checks = load(os.path.join(o, "checks.json"), {})
    policy = load(os.path.join(o, "policy.json"), {"rules": [], "errors": 0, "warnings": 0})
    sdiff = load(os.path.join(o, "structure-diff.json"), {})
    llm = load(os.path.join(o, "llm-review.json"), {"status": "skipped", "reason": "not run", "review": None})
    review = llm.get("review") if llm.get("status") == "ok" else None
    required = ("change_summary", "requirements", "requirements_score", "quality_score", "findings", "impact", "risk")
    if review is not None and not all(k in review for k in required):
        llm = dict(llm, status="error", reason=f"review JSON misses keys: {[k for k in required if k not in review]}")
        review = None
    tests, sec = checks.get("tests", {}), checks.get("security", {})

    # ---- scores (0-100) ----
    scores, notes = {}, {}
    total = tests.get("total") or 0
    bad = (tests.get("failed") or 0) + (tests.get("errors") or 0)
    cov = tests.get("coverage") or 0
    pass_rate = (total - bad) / total if total else 0
    scores["tests"] = round(100 * pass_rate * min(cov, 100) / 100) if tests.get("ran") else 0
    notes["tests"] = f"{total - bad}/{total} passed, coverage {cov}%" if tests.get("ran") else "tests did not run"

    new = sec.get("new", [])
    count = {s: sum(1 for f in new if f["severity"] == s) for s in ("high", "medium", "low")}
    secrets = sec.get("secrets", [])
    sec_score = 100 - sum(sc["security_penalty"][s] * n for s, n in count.items())
    scores["security"] = 0 if secrets else max(0, sec_score)
    notes["security"] = (f"new: {count['high']} high, {count['medium']} medium, {count['low']} low; "
                         f"secrets: {len(secrets)}; pre-existing: {len(sec.get('existing', []))} "
                         f"({', '.join(sec.get('tools', [])) or 'no tools'})")

    scores["policy"] = max(0, 100 - sc["policy_penalty"]["error"] * policy["errors"] - sc["policy_penalty"]["warn"] * policy["warnings"])
    notes["policy"] = f"{policy['errors']} errors, {policy['warnings']} warnings"

    if review:
        scores["requirements"] = int(review["requirements_score"])
        scores["quality"] = int(review["quality_score"])
        reqs = review.get("requirements", [])
        notes["requirements"] = ", ".join(f"{s}: {sum(1 for r in reqs if r['status'] == s)}" for s in ("met", "partial", "missing"))
        notes["quality"] = f"{len(review.get('findings', []))} LLM findings, risk {review.get('risk')}"
    else:
        scores["requirements"] = scores["quality"] = None
        notes["requirements"] = notes["quality"] = f"LLM review {llm.get('status')}: {llm.get('reason')}"

    used = {k: w for k, w in weights.items() if scores.get(k) is not None}
    overall = round(sum(scores[k] * w for k, w in used.items()) / sum(used.values())) if used else 0

    # ---- hard rules ----
    rules = []
    def rule(name, threshold, actual, ok):
        rules.append({"rule": name, "threshold": threshold, "actual": actual, "passed": ok})

    if hard.get("tests_all_pass"):
        rule("All tests pass", "0 failed", f"{bad} failed of {total}", bool(tests.get("ran")) and total > 0 and bad == 0)
    if hard.get("min_coverage") is not None:
        rule("Coverage", f">= {hard['min_coverage']}%", f"{cov}%", cov >= hard["min_coverage"])
    rule("New high security findings", f"<= {hard['security_new_high']}", count["high"], count["high"] <= hard["security_new_high"])
    rule("New medium security findings", f"<= {hard['security_new_medium']}", count["medium"], count["medium"] <= hard["security_new_medium"])
    rule("Secrets in PR commits", f"<= {hard['secrets']}", len(secrets) if sec.get("secrets_scanned") else "not scanned",
         sec.get("secrets_scanned", False) and len(secrets) <= hard["secrets"])
    rule("Policy errors", f"<= {hard['policy_errors']}", policy["errors"], policy["errors"] <= hard["policy_errors"])
    llm_required = cfg.get("llm", {}).get("required", True)
    if review:
        rule("Requirements score (LLM)", f">= {hard['requirements_min_score']}", scores["requirements"],
             scores["requirements"] >= hard["requirements_min_score"])
        if hard.get("requirements_no_missing"):
            missing = [r["id"] for r in review.get("requirements", []) if r["status"] == "missing"]
            rule("No acceptance criterion missing (LLM)", "0 missing", ", ".join(missing) or "0", not missing)
    else:
        rules.append({"rule": "LLM review ran", "threshold": "required" if llm_required else "optional",
                      "actual": llm.get("status"), "passed": False if llm_required else None})
    rule("Overall score", f">= {hard['overall_min_score']}", overall, overall >= hard["overall_min_score"])
    passed = all(r["passed"] is not False for r in rules)

    # ---- findings ----
    findings = [{"severity": f["severity"], "source": f"{f['tool']} {f['rule']}", "where": f"{f['file']}:{f['line']}",
                 "title": f["title"], "fix": ""} for f in new]
    findings += [{"severity": "high", "source": f"gitleaks {s['rule']}", "where": f"{s['file']}:{s['line']} ({s['commit']})",
                  "title": "Secret committed", "fix": "Rotate the secret and remove it from history"} for s in secrets]
    findings += [{"severity": "high" if r["severity"] == "error" else "low", "source": f"policy {r['id']}", "where": "-",
                  "title": r["description"], "fix": (r["detail"][:160] + " ...") if len(r["detail"]) > 160 else r["detail"]}
                 for r in policy["rules"] if not r["passed"]]
    if review:
        findings += [{"severity": f["severity"], "source": f"llm {f['category']}", "where": f"{f['file']}:{f.get('line', '')}",
                      "title": f["title"], "fix": f["recommendation"]} for f in review.get("findings", [])]
    order = {"high": 0, "medium": 1, "low": 2, "info": 3}
    findings.sort(key=lambda f: order.get(f["severity"], 9))

    backend = (open(os.path.join(o, "repo-backend.txt")).read().strip() if os.path.exists(os.path.join(o, "repo-backend.txt")) else "ast")
    impact = load(os.path.join(o, f"impact-{backend}.json"), None) or sdiff.get("impact", {"internal": [], "external": []})
    repo_metrics = load(os.path.join(o, "repo-context.json"), {})
    if review:
        impact = {k: dedupe(impact.get(k, []) + review["impact"].get(k, [])) for k in ("internal", "external")}

    numstat = []
    ns_path = os.path.join(o, "numstat.txt")
    if os.path.exists(ns_path):
        with open(ns_path, encoding="utf-8") as fh:
            numstat = [l.rstrip("\n").split("\t") for l in fh if l.strip()]

    # ---- comment ----
    status = "PASS" if passed else "FAIL"
    L = [MARKER, f"## PR Review Gate: {'✅' if passed else '❌'} {status}", "",
         f"**Ticket:** {ticket.get('key')} {ticket.get('summary', '')} (source: {ticket.get('source')})  ",
         f"**Overall score:** {overall}/100 (gate >= {hard['overall_min_score']})  ",
         f"**Risk:** {review.get('risk') if review else 'n/a (LLM skipped)'}  ", ""]
    failed = [r["rule"] for r in rules if r["passed"] is False]
    if failed:
        L += [f"**Blocking:** {'; '.join(failed)}", ""]

    L += ["### 1. Change description", ""]
    if review:
        L += [review["change_summary"], ""] + [f"- {c}" for c in review.get("change_description", [])] + [""]
    tooling = [r for r in numstat if r[2].startswith((".claude/", ".pr-review/", ".github/"))]
    product = [r for r in numstat if r not in tooling]
    L += ["| File | + | - |", "|---|---:|---:|"] + [f"| `{p}` | {a} | {d} |" for a, d, p in product] + [""]
    if tooling:
        L += [f"<details><summary>{len(tooling)} review-tooling files (out of review scope)</summary>", "",
              "| File | + | - |", "|---|---:|---:|"] + [f"| `{p}` | {a} | {d} |" for a, d, p in tooling] + ["", "</details>", ""]

    L += ["### 2. Structure before / after", "",
          "Green = added, amber = changed, red = removed. Generated from the repo map (AST), not by the LLM.", "",
          "**Before**", "", "```mermaid", sdiff.get("mermaid_before", "flowchart LR\n  none[no data]"), "```", "",
          "**After**", "", "```mermaid", sdiff.get("mermaid_after", "flowchart LR\n  none[no data]"), "```", ""]

    L += ["### 3. Impact", "", f"Repo context backend: `{backend}`.", "", "**External** (API, config, dependencies, other systems)", ""]
    L += [f"- {i}" for i in impact.get("external", [])] or ["- none detected"]
    L += ["", "**Internal** (code, tests)", ""]
    L += [f"- {i}" for i in impact.get("internal", [])] or ["- none detected"]
    L += [""]

    L += ["### 4. Scores", "", "| Dimension | Weight | Score | Detail |", "|---|---:|---:|---|"]
    for k in ("tests", "security", "policy", "requirements", "quality"):
        val = "skipped" if scores[k] is None else f"{scores[k]}/100"
        L.append(f"| {k} | {weights[k]:.2f} | {val} | {notes[k]} |")
    L += [f"| **overall** | | **{overall}/100** | weighted over dimensions that ran |", ""]

    L += ["### 5. Gate rules", "", "| Rule | Threshold | Actual | Result |", "|---|---|---|---|"]
    L += [f"| {r['rule']} | {r['threshold']} | {r['actual']} | {ICON[r['passed']]} |" for r in rules] + [""]

    L += ["### 6. Findings", ""]
    if findings:
        L += ["| Severity | Source | Where | Finding | Fix |", "|---|---|---|---|---|"]
        L += [f"| {f['severity']} | {f['source']} | `{f['where']}` | {f['title']} | {f['fix']} |" for f in findings]
    else:
        L += ["No findings."]
    existing = sec.get("existing", [])
    if existing:
        L += ["", f"<details><summary>{len(existing)} pre-existing security findings (not gating)</summary>", ""]
        L += [f"- {f['severity']} {f['tool']} {f['rule']} `{f['file']}:{f['line']}` {f['title']}" for f in existing]
        L += ["", "</details>"]
    L += [""]

    if llm.get("stages"):
        L += ["### Review stages", "",
              f"{llm.get('reason')}. Scores and risk are computed by `staged_review.py` from the kept findings "
              "and the acceptance-criteria statuses, not by a model.", "",
              "| Stage | Status | Cost | Time |", "|---|---|---:|---:|"]
        for name, st in llm["stages"].items():
            cost = f"${st['cost_usd']:.3f}" if st.get("cost_usd") is not None else "-"
            secs = f"{st['seconds']}s" if st.get("seconds") is not None else "-"
            L.append(f"| {name} | {st.get('status')} | {cost} | {secs} |")
        L += [""]
        if llm.get("dropped"):
            n = sum(len(d["ids"]) for d in llm["dropped"])
            L += [f"<details><summary>{n} candidate finding(s) dropped by the finalizer</summary>", "",
                  "| Ids | Reason | Candidate | Note |", "|---|---|---|---|"]
            for d in llm["dropped"]:
                title = "; ".join(c["title"] for c in d.get("candidates", []))
                L.append(f"| {', '.join(d['ids'])} | {d['reason']} | {title} | {d['note']} |")
            L += ["", "</details>", ""]
        if llm.get("warnings"):
            L += ["<details><summary>Stage warnings</summary>", ""] + [f"- {w}" for w in llm["warnings"]] + ["", "</details>", ""]

    if repo_metrics:
        L += ["### Repo context backends", "",
              "| Backend | Used | Context size | ~Tokens (chars/4) | Time | Impact items (int / ext) |", "|---|---|---:|---:|---:|---|"]
        for name, m in repo_metrics.items():
            if m.get("available"):
                L.append(f"| {name} | {'yes' if name == backend else ''} | {m['chars']} chars | {m['approx_tokens']} | {m['seconds']}s | {m['impact_internal']} / {m['impact_external']} |")
            else:
                L.append(f"| {name} | | unavailable | | | {m.get('error', '')[:80]} |")
        L += [""]

    L += ["### 7. Acceptance criteria", ""]
    if review and review.get("requirements"):
        ac_text = {a["id"]: a["text"] for a in ticket.get("acceptance_criteria", [])}
        L += ["| AC | Criterion | Status | Evidence |", "|---|---|---|---|"]
        L += [f"| {r['id']} | {r.get('text') or ac_text.get(r['id'], '')} | {r['status']} | {r['evidence']} |" for r in review["requirements"]]
    else:
        L += [f"- {a['id']}: {a['text']} (not judged: LLM review {llm.get('status')})" for a in ticket.get("acceptance_criteria", [])] or ["- none"]
    L += ["", "---",
          f"<sub>Checks: {', '.join(sec.get('tools', []))}, pytest, policy.yaml. LLM: {llm.get('producer', '-')} ({llm.get('status')})"
          f"{', cost ~$' + format(llm['cost_usd'], '.3f') if llm.get('cost_usd') else ''}. "
          f"Head {args.head_sha[:8]}. {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. "
          f"Rules: `.pr-review/gate.yaml`, `.pr-review/policy.yaml`.</sub>"]

    with open(os.path.join(o, "comment.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")
    result = {"status": status, "overall": overall, "scores": scores, "rules": rules, "findings": findings, "impact": impact}
    with open(os.path.join(o, "gate-result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(f"GATE {status}: overall {overall}/100; failed rules: {failed or 'none'}")
    return 0 if (passed or args.no_fail) else 1


if __name__ == "__main__":
    sys.exit(main())
