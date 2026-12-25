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

for MODE in $MODES; do
  echo "== mode: $MODE"
  ENVV=(REVIEW_MODE="$MODE")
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
done

{
  echo
  echo "TP: finding on a seeded defect. FP: finding on no seeded defect (decoys are traps: correct code that looks wrong)."
  echo "Recall = seeded defects found / $(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["defects"]))' "$KEY")."
  echo "ACs right = acceptance criteria judged met / not met as the key says."
} >> "$RESULTS"
cat "$RESULTS"
