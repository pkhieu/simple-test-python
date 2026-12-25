#!/usr/bin/env bash
# One-shot PR review gate. Run from the repository root.
#
#   run_all.sh --base origin/master --head HEAD --title "DEMO-101: Add /health endpoint" [--branch NAME] [--out DIR]
#
# Exit code: 0 = gate PASS, 1 = gate FAIL, 2 = usage or setup error.
set -euo pipefail

BASE="" HEAD_REF="HEAD" TITLE="" BRANCH="" OUT=".pr-review/out"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --base) BASE="$2"; shift 2 ;;
    --head) HEAD_REF="$2"; shift 2 ;;
    --title) TITLE="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --out) OUT="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[[ -n "$BASE" && -n "$TITLE" ]] || { echo "usage: run_all.sh --base REF --title TITLE [--head REF] [--branch NAME] [--out DIR]" >&2; exit 2; }

S="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"
[[ -z "$BRANCH" ]] && BRANCH="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || true)"

rm -rf "$OUT" && mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
MERGE_BASE="$(git merge-base "$BASE" "$HEAD_REF")"
HEAD_SHA="$(git rev-parse "$HEAD_REF")"

echo "== 1/9 diff ${MERGE_BASE:0:8}..${HEAD_SHA:0:8}"
git diff "$MERGE_BASE" "$HEAD_SHA" > "$OUT/diff.patch"
git diff --numstat "$MERGE_BASE" "$HEAD_SHA" > "$OUT/numstat.txt"
git diff --name-only "$MERGE_BASE" "$HEAD_SHA" > "$OUT/changed-files.txt"

echo "== 2/9 base checkout"
git worktree remove --force "$OUT/base" >/dev/null 2>&1 || true
git worktree add --detach --quiet "$OUT/base" "$MERGE_BASE"
trap 'git worktree remove --force "$OUT/base" >/dev/null 2>&1 || true' EXIT

echo "== 3/9 jira ticket"
"$PY" "$S/fetch_jira.py" --title "$TITLE" --branch "$BRANCH" --out "$OUT/ticket.json"

echo "== 4/9 repo map + structure diff"
"$PY" "$S/repo_map.py" --root "$OUT/base" --json "$OUT/repo-map-base.json"
"$PY" "$S/repo_map.py" --root . --json "$OUT/repo-map.json" --md "$OUT/repo-map.md"
"$PY" "$S/structure_diff.py" --base "$OUT/repo-map-base.json" --head "$OUT/repo-map.json" \
  --changed-files "$OUT/changed-files.txt" --out "$OUT/structure-diff.json"

echo "== 4b/9 repo context backends (${REPO_MAP_BACKENDS:-ast,repomix,codegraph}; LLM uses ${REPO_MAP_BACKEND:-ast})"
"$PY" "$S/repo_context.py" --root . --base-dir "$OUT/base" --out "$OUT" --backends "${REPO_MAP_BACKENDS:-ast,repomix,codegraph}"
echo "${REPO_MAP_BACKEND:-ast}" > "$OUT/repo-backend.txt"

echo "== 5/9 tests + security"
"$PY" "$S/run_checks.py" --head . --base-dir "$OUT/base" --base-ref "$MERGE_BASE" --head-ref "$HEAD_SHA" --out "$OUT"

echo "== 6/9 policy"
"$PY" "$S/policy_check.py" --title "$TITLE" --ticket "$OUT/ticket.json" --diff "$OUT/diff.patch" \
  --numstat "$OUT/numstat.txt" --out "$OUT/policy.json"

echo "== 7/9 llm review"
"$PY" "$S/build_context.py" --out "$OUT" --title "$TITLE" --base-ref "$MERGE_BASE" --head-ref "$HEAD_SHA"
bash "$S/llm_review.sh" "$OUT"

echo "== 8/9 gate"
set +e
"$PY" "$S/gate.py" --out "$OUT" --title "$TITLE" --head-sha "$HEAD_SHA"
GATE_RC=$?
set -e

echo "== 9/9 output guard (secrets in anything the gate publishes)"
git worktree remove --force "$OUT/base" >/dev/null 2>&1 || true   # never scan or upload the base checkout
set +e
"$PY" "$S/output_guard.py" --path "$OUT" --comment "$OUT/comment.md" --quarantine "${OUTPUT_GUARD_QUARANTINE:-${OUT%/}.quarantine}"
GUARD_RC=$?
set -e
# Guard exit: 0 ok or redacted (false positives never fail the gate), 3 exact secret value leaked
# (gate FAIL), 2 guard error (post_comment.sh then posts only a fixed notice; verdict unchanged).
if [[ $GUARD_RC -eq 3 ]]; then exit 1; fi
exit $GATE_RC
