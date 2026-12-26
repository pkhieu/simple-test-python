#!/usr/bin/env bash
# Review-quality eval: apply a seeded scenario, run the gate in each review mode, score each
# review against the scenario's answer key.
#
#   run_eval.sh [--scenario DEMO-103] [--modes "single staged"] [--out .pr-review/eval-out]
#
# The reviewer must never see the answer key, so the review runs in a separate worktree whose
# base commit removes .pr-review/eval; the diff under review is the seeded patch only.
# EVAL_FILES_DIR=dir scores stage files instead of calling claude -p:
#   dir/single.json (one review JSON) and dir/staged/ (triage.json, unit-N.json, claims.json,
#   contracts.json, finalize.json).
# Exit code: 0 when every mode produced a score (whatever the score), 2 on setup errors.
set -euo pipefail

SCENARIO="DEMO-103" MODES="single staged" OUT=".pr-review/eval-out"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --scenario) SCENARIO="$2"; shift 2 ;;
    --modes) MODES="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

ROOT="$(git rev-parse --show-toplevel)"
S="$ROOT/.claude/skills/pr-review-gate/scripts"
SC="$ROOT/.pr-review/eval/$SCENARIO"
[[ -f "$SC/seeded.patch" && -f "$SC/answer-key.json" ]] || { echo "missing scenario files in $SC" >&2; exit 2; }
mkdir -p "$OUT" && OUT="$(cd "$OUT" && pwd)"
KEY="$OUT/answer-key.json"
cp "$SC/answer-key.json" "$KEY"
TITLE="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["title"])' "$KEY")"

WT="$(mktemp -d)/eval-worktree"
git -C "$ROOT" worktree add --detach --quiet "$WT" HEAD
cleanup() { git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || true; }
trap cleanup EXIT

GIT=(git -C "$WT" -c user.name=review-eval -c user.email=review-eval@example.invalid)
"${GIT[@]}" rm -rq .pr-review/eval
"${GIT[@]}" commit -qm "eval: hide answer keys from the reviewer"
BASE_SHA="$("${GIT[@]}" rev-parse HEAD)"
"${GIT[@]}" apply --index "$SC/seeded.patch"
"${GIT[@]}" commit -qm "$TITLE"
echo "== eval $SCENARIO: base ${BASE_SHA:0:8}, seeded head $("${GIT[@]}" rev-parse --short HEAD)"

RESULTS="$OUT/results.md"
{
  echo "## Review eval: $SCENARIO"
  echo
  echo "| Mode | Findings | TP | FP | Precision | Recall | F1 | ACs right | Cost USD |"
  echo "|---|---:|---:|---:|---:|---:|---:|---:|---:|"
} > "$RESULTS"

: > "$OUT/deterministic.md"
for MODE in $MODES; do
  echo "== mode: $MODE"
  ENVV=(REVIEW_MODE="$MODE" OUTPUT_GUARD_QUARANTINE="${OUT%/}.quarantine/$MODE")
  if [[ -n "${EVAL_FILES_DIR:-}" ]]; then
    if [[ "$MODE" == "staged" ]]; then ENVV+=(STAGED_REVIEW_DIR="$(cd "$EVAL_FILES_DIR/staged" && pwd)")
    else ENVV+=(LLM_REVIEW_FILE="$(cd "$EVAL_FILES_DIR" && pwd)/single.json"); fi
  fi
  set +e
  (cd "$WT" && env "${ENVV[@]}" bash "$S/run_all.sh" --base "$BASE_SHA" --head HEAD --title "$TITLE" \
     --branch "eval/$SCENARIO" --out "$OUT/$MODE") > "$OUT/$MODE.log" 2>&1
  echo "   gate exit $? (log: $OUT/$MODE.log)"
  set -e
  python3 "$S/eval_review.py" --key "$KEY" --review "$OUT/$MODE/llm-review.json" --label "$MODE" \
    --json "$OUT/$MODE-score.json" --md "$RESULTS"
  python3 - "$OUT/$MODE" "$MODE" >> "$OUT/deterministic.md" <<'PY2'
import json, os, sys
d, mode = sys.argv[1], sys.argv[2]
def load(name):
    p = os.path.join(d, name)
    return json.load(open(p)) if os.path.exists(p) else {}
t = load("checks.json").get("tests", {})
g = load("gate-result.json")
bad = [r["rule"] for r in g.get("rules", []) if r.get("passed") is False]
print(f"- {mode}: gate {g.get('status')} {g.get('overall')}/100; tests {t.get('total', 0) - (t.get('failed') or 0) - (t.get('errors') or 0)}"
      f"/{t.get('total')} passed, coverage {t.get('coverage')}%; failed rules: {', '.join(bad) or 'none'}")
PY2
done

{
  echo
  echo "TP: finding on a seeded defect. FP: finding on no seeded defect (decoys are traps: correct code that looks wrong)."
  echo "Recall = seeded defects found / $(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["defects"]))' "$KEY")."
  echo "ACs right = acceptance criteria judged met / not met as the key says."
  echo
  echo "Deterministic part of each run (same seeded change; differences come only from the LLM review):"
  cat "$OUT/deterministic.md"
} >> "$RESULTS"
# Everything under $OUT may be uploaded: guard it too (score files repeat finding titles).
python3 "$S/output_guard.py" --path "$OUT" --quarantine "${OUT%/}.quarantine/root" || {
  echo "output guard failed on $OUT; removing it so nothing unguarded is uploaded" >&2; rm -rf "$OUT"; exit 2; }
cat "$RESULTS" 2>/dev/null || true
