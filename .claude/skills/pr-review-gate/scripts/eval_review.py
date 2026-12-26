#!/usr/bin/env python3
"""Score an LLM review (llm-review.json) against a seeded answer key.

    eval_review.py --key .pr-review/eval/DEMO-103/answer-key.json --review OUT/llm-review.json [--label single]

A finding matches a seeded defect when it sits in one of the defect's locations (same file and
overlapping lines within `tolerance_lines`; a location without lines matches the whole file;
file "*" matches any file). When several entries overlap, keywords in the finding's title and
body pick the entry; a finding may match more than one defect when it names each of them.
Entries with "keywords_required" match only on a keyword. Findings on a decoy count as false
positives and are listed; findings on a neutral entry (real but not seeded) are not counted.

Prints a JSON summary; --md appends a Markdown row to a results file.
"""
import argparse
import json
import sys


def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def span(f):
    start = f.get("startLine") or f.get("line") or 0
    end = f.get("endLine") or start
    return start, end


def at(entry, finding, tol):
    start, end = span(finding)
    for loc in entry["locations"]:
        if loc["file"] not in ("*", finding.get("file")):
            continue
        if "start" not in loc or not start:
            return True
        if start <= loc["end"] + tol and end >= loc["start"] - tol:
            return True
    return False


def hits(entry, text):
    return sum(1 for k in entry.get("keywords", []) if k.lower() in text)


def score(key, review):
    tol = key.get("tolerance_lines", 2)
    findings = review.get("findings", []) if review else []
    matched, rows = {}, []
    tp = fp = neutral = decoy_hits = 0
    for f in findings:
        text = f"{f.get('title', '')} {f.get('recommendation', '')} {f.get('body', '')}".lower()
        cands = []
        for kind, entries in (("defect", key["defects"]), ("decoy", key.get("decoys", [])), ("neutral", key.get("neutral", []))):
            for e in entries:
                if at(e, f, tol):
                    h = hits(e, text)
                    if e.get("keywords_required") and not h:
                        continue
                    cands.append((kind, e, h))
        named = [c for c in cands if c[0] == "defect" and c[2] > 0 and c[1]["id"] not in matched]
        # Ties: an unmatched defect beats a decoy, and a decoy beats a defect that is already matched.
        def tie(c):
            if c[0] == "defect":
                return 3 if c[1]["id"] not in matched else 1
            return 2 if c[0] == "decoy" else 0
        best = max(cands, key=lambda c: (c[2], tie(c)), default=None)
        if named and max(c[2] for c in named) >= best[2]:
            ids = [c[1]["id"] for c in named]
            for i in ids:
                matched[i] = f.get("title", "")
            tp += 1
            rows.append({"finding": f.get("title"), "result": "TP", "matched": ids})
        elif best and best[0] == "defect":
            i = best[1]["id"]
            if i in matched:
                rows.append({"finding": f.get("title"), "result": "duplicate", "matched": [i]})
            else:
                matched[i] = f.get("title", "")
                tp += 1
                rows.append({"finding": f.get("title"), "result": "TP", "matched": [i]})
        elif best and best[0] == "neutral":
            neutral += 1
            rows.append({"finding": f.get("title"), "result": "neutral", "matched": [best[1]["id"]]})
        else:
            fp += 1
            if best and best[0] == "decoy":
                decoy_hits += 1
            rows.append({"finding": f.get("title"), "result": "FP", "matched": [best[1]["id"]] if best else []})
    total = len(key["defects"])
    dups = sum(1 for r in rows if r["result"] == "duplicate")
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = len(matched) / total if total else None
    f1 = (2 * precision * recall / (precision + recall)) if precision and recall else 0.0
    req_ok, req_rows = 0, []
    statuses = {r["id"]: r["status"] for r in (review or {}).get("requirements", [])}
    for ac, expect in key.get("requirements", {}).items():
        got = statuses.get(ac)
        ok = got is not None and ((got == "met") == (expect == "met"))
        req_ok += ok
        req_rows.append({"ac": ac, "expected": expect, "got": got, "ok": ok})
    return {
        "findings": len(findings), "tp": tp, "fp": fp, "duplicates": dups, "neutral": neutral,
        "decoy_hits": decoy_hits, "defects_found": sorted(matched), "defects_missed":
        sorted(d["id"] for d in key["defects"] if d["id"] not in matched),
        "precision": round(precision, 3) if precision is not None else None,
        "recall": round(recall, 3) if recall is not None else None, "f1": round(f1, 3),
        "requirements_correct": f"{req_ok}/{len(req_rows)}", "requirements": req_rows, "rows": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key", required=True)
    ap.add_argument("--review", required=True, help="llm-review.json written by llm_review.sh or staged_review.py")
    ap.add_argument("--label", default="review")
    ap.add_argument("--json", help="write the full result here")
    ap.add_argument("--md", help="append one Markdown table row here")
    args = ap.parse_args()
    key, llm = load(args.key), load(args.review)
    result = score(key, llm.get("review") if llm.get("status") == "ok" else None)
    result.update(label=args.label, llm_status=llm.get("status"), llm_reason=llm.get("reason"),
                  cost_usd=llm.get("cost_usd"), producer=llm.get("producer"))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2)
    if args.md:
        with open(args.md, "a", encoding="utf-8") as fh:
            if llm.get("status") != "ok":
                fh.write(f"| {args.label} | {llm.get('status')}: {llm.get('reason')} | | | | | | | |\n")
            else:
                fh.write(f"| {args.label} | {result['findings']} | {result['tp']} | {result['fp']} ({result['decoy_hits']} decoy) "
                         f"| {result['precision']} | {result['recall']} | {result['f1']} | {result['requirements_correct']} "
                         f"| {result['cost_usd'] if result['cost_usd'] is not None else '-'} |\n")
    print(json.dumps({k: result[k] for k in ("label", "llm_status", "findings", "tp", "fp", "decoy_hits",
                                             "precision", "recall", "f1", "defects_missed", "requirements_correct", "cost_usd")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
