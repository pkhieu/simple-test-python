#!/usr/bin/env python3
"""Staged LLM review: triage -> parallel reviewers -> finalize (merge + disprove) -> assemble.

Pattern adapted from the zeroshot `code-review` graph (MIT, the-open-engine/zeroshot):
fresh-context reviewers per review unit, whole-change hunters, and a skeptic finalizer that may
drop a finding only for a listed reason. Models return typed JSON; this script, not a model,
validates each stage, enforces the unit rules and computes the scores the gate uses.

Writes <out>/llm-review.json in the same shape as llm_review.sh, plus `stages`, `dropped`
and `warnings`, and keeps every stage's raw output in <out>/staged/.

Modes:
  --mode headless          run each stage with `claude -p --json-schema` (needs credentials)
  --mode files --files-dir D   read stage outputs from D (triage.json, unit-1.json ...,
                           claims.json, contracts.json, finalize.json), for example written by an
                           interactive Claude Code session that runs this skill.

Exit code is always 0; failures are reported as status "error" (the gate decides via gate.yaml).
"""
import argparse
import concurrent.futures
import fnmatch
import json
import math
import os
import subprocess
import sys
import time

import yaml

MAX_UNITS = 6
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REF = os.path.join(SKILL_DIR, "references", "staged")
DROP_REASONS = {"disproved_unreachable", "disproved_guarded", "disproved_context",
                "taste_without_convention", "generic_advice", "security_without_attacker_path"}


class StageError(Exception):
    pass


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def in_scope_files(out, policy_path):
    exclude = []
    if os.path.exists(policy_path):
        exclude = (yaml.safe_load(read(policy_path)).get("review_scope") or {}).get("exclude", [])
    path = os.path.join(out, "changed-files.txt")
    files = [l.strip() for l in read(path).splitlines() if l.strip()] if os.path.exists(path) else []
    return [f for f in files if not any(fnmatch.fnmatch(f, e) for e in exclude)]


# ---------------------------------------------------------------- stage runners

def run_claude(name, prompt, schema_file, out, budget, model):
    """One fresh headless session per stage. Returns (structured_output, cost_usd, seconds)."""
    cmd = ["bash", os.path.join(SKILL_DIR, "scripts", "claude_sandbox.sh")]  # scrubbed env, Read/Grep/Glob deny list
    if os.environ.get("ANTHROPIC_API_KEY"):
        cmd.append("--bare")
    cmd += ["-p", prompt, "--output-format", "json", "--json-schema", read(schema_file),
            "--allowedTools", "Read,Grep,Glob", "--permission-mode", "dontAsk",
            "--max-budget-usd", str(budget)]
    if model:
        cmd += ["--model", model]
    start = time.time()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    seconds = round(time.time() - start, 1)
    stage_dir = os.path.join(out, "staged")
    with open(os.path.join(stage_dir, f"{name}.raw.json"), "w", encoding="utf-8") as fh:
        fh.write(proc.stdout)
    with open(os.path.join(stage_dir, f"{name}.stderr.log"), "w", encoding="utf-8") as fh:
        fh.write(proc.stderr)
    try:
        raw = json.loads(proc.stdout)
    except ValueError as exc:
        raise StageError(f"{name}: unreadable output (exit {proc.returncode}): {exc}") from exc
    data = raw.get("structured_output")
    if proc.returncode != 0 or raw.get("is_error") or not isinstance(data, dict):
        raise StageError(f"{name}: exit {proc.returncode}: {str(raw.get('result'))[:200]}")
    return data, raw.get("total_cost_usd"), seconds


class Runner:
    def __init__(self, args):
        self.args = args
        self.stages = {}

    def stage(self, name, prompt_files, extra, schema):
        schema_file = os.path.join(REF, schema)
        if self.args.mode == "files":
            path = os.path.join(self.args.files_dir, f"{name}.json")
            if not os.path.exists(path):
                raise StageError(f"{name}: missing {path}")
            data, cost, seconds = json.loads(read(path)), None, None
        else:
            prompt = "\n\n".join(read(os.path.join(REF, p)) for p in ["common.md"] + prompt_files)
            prompt += (f"\n\nThe review context (ticket, repo context, deterministic checks, diff) is in "
                       f"the file {self.args.out}/context.md. Read it first.\n\n{extra}").rstrip()
            data, cost, seconds = run_claude(name, prompt, schema_file, self.args.out,
                                             self.args.stage_budget, self.args.model)
        validate(data, json.loads(read(schema_file)), name)
        with open(os.path.join(self.args.out, "staged", f"{name}.json"), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        self.stages[name] = {"status": "ok", "cost_usd": cost, "seconds": seconds}
        return data


def validate(value, schema, where):
    """Small JSON-schema subset check (type, required, enum, additionalProperties, items, maxItems)."""
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "integer": int}
    if t and not isinstance(value, types[t]) or (t == "integer" and isinstance(value, bool)):
        raise StageError(f"{where}: expected {t}")
    if "enum" in schema and value not in schema["enum"]:
        raise StageError(f"{where}: {value!r} not in {schema['enum']}")
    if t == "object":
        for key in schema.get("required", []):
            if key not in value:
                raise StageError(f"{where}: missing '{key}'")
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(props)
            if extra:
                raise StageError(f"{where}: unexpected {sorted(extra)}")
        for key, sub in props.items():
            if key in value:
                validate(value[key], sub, f"{where}.{key}")
    if t == "array":
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise StageError(f"{where}: more than {schema['maxItems']} items")
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise StageError(f"{where}: fewer than {schema['minItems']} items")
        for i, item in enumerate(value):
            validate(item, schema.get("items", {}), f"{where}[{i}]")


# ---------------------------------------------------------------- deterministic rules

def check_units(units, scope, warnings):
    """Every in-scope changed file in exactly one unit; unknown files removed; leftovers -> 'rest'."""
    if len(units) > MAX_UNITS:
        raise StageError(f"triage: {len(units)} units, limit {MAX_UNITS}")
    seen, clean = set(), []
    for u in units:
        files = []
        for f in u["files"]:
            if f not in scope:
                warnings.append(f"triage: unit '{u['name']}' lists '{f}', which is not a changed in-scope file; removed")
            elif f in seen:
                warnings.append(f"triage: '{f}' is in more than one unit; kept in the first")
            else:
                seen.add(f)
                files.append(f)
        if files:
            clean.append(dict(u, files=files))
    missing = [f for f in scope if f not in seen]
    if missing:
        warnings.append(f"triage left out {len(missing)} file(s); added unit 'rest': {', '.join(missing)}")
        clean.append({"name": "rest", "files": missing, "focus": "Files the triage did not assign."})
    if len(clean) > MAX_UNITS + 1:
        raise StageError("triage: too many units after adding 'rest'")
    return clean


def check_anchor(f, warnings, where):
    if not os.path.isfile(f["file"]):
        warnings.append(f"{where}: anchor file '{f['file']}' not found at head")
        return
    with open(f["file"], encoding="utf-8", errors="replace") as fh:
        n = sum(1 for _ in fh)
    if not (1 <= f["startLine"] <= f["endLine"] <= max(n, 1)):
        warnings.append(f"{where}: lines {f['startLine']}-{f['endLine']} outside '{f['file']}' (1-{n})")


def finalize_accounting(candidates, final, warnings):
    """Each candidate id must be kept (merged) or dropped with a listed reason; missing ids are kept."""
    ids = {c["id"] for c in candidates}
    accounted, kept, dropped = set(), [], []
    for d in final["dropped"]:
        good = [i for i in d["ids"] if i in ids and i not in accounted]
        if d["reason"] not in DROP_REASONS or not good:
            continue
        accounted.update(good)
        dropped.append(dict(d, ids=good, candidates=[c for c in candidates if c["id"] in good]))
    for k in final["kept"]:
        good = [i for i in k["merged_ids"] if i in ids]
        if not good:
            warnings.append(f"finalize: kept finding '{k['title']}' names no known candidate id; ignored (no new findings)")
            continue
        accounted.update(good)
        kept.append(dict(k, merged_ids=good))
    for c in candidates:
        if c["id"] not in accounted:
            warnings.append(f"finalize did not account for {c['id']}; kept as written (keep when unsure)")
            kept.append(dict({k: v for k, v in c.items() if k not in ("id", "source")}, merged_ids=[c["id"]]))
    return kept, dropped


def scores(requirements, findings, impact):
    applicable = [r for r in requirements if r["status"] != "not_applicable"]
    if applicable:
        met = sum(1 for r in applicable if r["status"] == "met")
        partial = sum(1 for r in applicable if r["status"] == "partial")
        req = math.floor(100 * (met + 0.5 * partial) / len(applicable))
    else:
        req = 50
    sev = {s: sum(1 for f in findings if f["severity"] == s) for s in ("high", "medium", "low")}
    quality = max(0, 100 - 30 * sev["high"] - 15 * sev["medium"] - 5 * sev["low"])
    risk = "high" if sev["high"] else "medium" if (sev["medium"] or impact.get("external")) else "low"
    return req, quality, risk


# ---------------------------------------------------------------- main

def run(args):
    os.makedirs(os.path.join(args.out, "staged"), exist_ok=True)
    runner, warnings = Runner(args), []
    scope = in_scope_files(args.out, args.policy)

    triage = runner.stage("triage", ["triage.md"], "", "triage-schema.json")
    units = check_units(triage["units"], scope, warnings)

    jobs = {f"unit-{i}": (["unit_review.md"], "Your unit:\n```json\n" + json.dumps(u, indent=2) + "\n```",
                          "findings-schema.json") for i, u in enumerate(units, 1)}
    impact_file = os.path.join(args.out, f"impact-{args.backend}.json")
    impact_hint = f"The deterministic impact list is also in {impact_file}." if os.path.exists(impact_file) else ""
    jobs["claims"] = (["claims.md"], "", "claims-schema.json")
    jobs["contracts"] = (["contracts.md"], impact_hint, "contracts-schema.json")
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        futures = {name: pool.submit(runner.stage, name, *job) for name, job in jobs.items()}
        results = {name: fut.result() for name, fut in futures.items()}  # any StageError -> fail closed

    candidates = []
    for name in jobs:
        prefix = {"claims": "C", "contracts": "K"}.get(name, "U" + name.split("-")[-1])
        for n, f in enumerate(results[name]["findings"], 1):
            check_anchor(f, warnings, f"{name} finding {n}")
            candidates.append(dict(f, id=f"{prefix}-{n}", source=name))
    cand_path = os.path.join(args.out, "staged", "candidates.json")
    with open(cand_path, "w", encoding="utf-8") as fh:
        json.dump(candidates, fh, indent=2)

    if candidates:
        final = runner.stage("finalize", ["finalize.md"], f"The candidates file is {cand_path}.",
                             "finalize-schema.json")
    else:
        final = {"kept": [], "dropped": []}
        runner.stages["finalize"] = {"status": "skipped", "cost_usd": None, "seconds": None,
                                     "reason": "no candidate findings"}
    kept, dropped = finalize_accounting(candidates, final, warnings)
    for n, k in enumerate(kept, 1):
        check_anchor(k, warnings, f"final finding {n}")

    requirements = results["claims"]["requirements"]
    impact = results["contracts"]["impact"]
    req_score, quality, risk = scores(requirements, kept, impact)
    findings = [{"severity": k["severity"], "category": k["category"], "file": k["file"],
                 "line": k["startLine"], "title": k["title"],
                 "recommendation": k["body"] + (f" (lines {k['startLine']}-{k['endLine']}; merged {', '.join(k['merged_ids'])})")}
                for k in kept]
    if not requirements:
        findings.append({"severity": "medium", "category": "requirements", "file": "-", "title":
                         "Ticket has no acceptance criteria", "recommendation": "Add acceptance criteria to the ticket."})
    review = {
        "change_summary": triage["change_summary"],
        "change_description": triage["change_description"],
        "requirements": requirements,
        "requirements_score": req_score,
        "quality_score": quality,
        "findings": findings,
        "impact": impact,
        "risk": risk,
    }
    order = ["triage", *jobs, "finalize"]
    runner.stages = {k: runner.stages[k] for k in order if k in runner.stages}
    costs = [s["cost_usd"] for s in runner.stages.values() if s.get("cost_usd") is not None]
    return {
        "status": "ok",
        "reason": f"staged review: {len(units)} unit(s), {len(candidates)} candidate(s), "
                  f"{len(kept)} kept, {sum(len(d['ids']) for d in dropped)} dropped",
        "review": review,
        "cost_usd": round(sum(costs), 4) if costs else None,
        "producer": "staged claude -p (headless)" if args.mode == "headless"
                    else f"staged, stage files from {args.files_dir}",
        "stages": runner.stages,
        "units": units,
        "candidates": len(candidates),
        "dropped": dropped,
        "warnings": warnings,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--mode", choices=["headless", "files"], required=True)
    ap.add_argument("--files-dir")
    ap.add_argument("--policy", default=".pr-review/policy.yaml")
    ap.add_argument("--backend", default=os.environ.get("REPO_MAP_BACKEND", "ast"))
    ap.add_argument("--stage-budget", type=float, default=float(os.environ.get("CLAUDE_STAGE_BUDGET_USD", "0.50")))
    ap.add_argument("--parallel", type=int, default=int(os.environ.get("STAGED_PARALLEL", "4")))
    ap.add_argument("--model", default=os.environ.get("CLAUDE_MODEL", ""))
    args = ap.parse_args()
    if args.mode == "files" and not args.files_dir:
        ap.error("--files-dir is required with --mode files")
    args.out = os.path.abspath(args.out)
    try:
        result = run(args)
    except StageError as exc:
        result = {"status": "error", "reason": f"staged review failed closed: {exc}", "review": None,
                  "cost_usd": None, "producer": f"staged ({args.mode})"}
    with open(os.path.join(args.out, "llm-review.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(f"staged review: {result['status']}: {result['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
