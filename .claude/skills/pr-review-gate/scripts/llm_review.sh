#!/usr/bin/env bash
# LLM review step: Claude Code headless (claude -p) with a JSON schema.
# Writes $OUT/llm-review.json = {"status": "ok|skipped|error", "reason": ..., "review": {...}, "cost_usd": ...}
#
# Modes:
#   LLM_REVIEW_FILE=path   use a review JSON already produced (e.g. by an interactive Claude Code
#                          session running this skill); it is validated by gate.py like any other.
#   ANTHROPIC_API_KEY set  run `claude --bare -p` (API key billing, no local hooks/CLAUDE.md loaded)
#   CLAUDE_CODE_OAUTH_TOKEN / Bedrock / Vertex env set -> run `claude -p` without --bare
#   none of the above      status=skipped (the gate decides via gate.yaml llm.required)
#
# REVIEW_MODE=staged switches to staged_review.py (triage -> unit reviewers + claims + contracts
# -> finalize). STAGED_REVIEW_DIR=path gives it stage outputs written by an interactive session.
set -euo pipefail

OUT="${1:?usage: llm_review.sh <out-dir>}"
SKILL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RESULT="$OUT/llm-review.json"

write_status() { # status reason
  python3 - "$RESULT" "$1" "$2" <<'PY'
import json, sys
json.dump({"status": sys.argv[2], "reason": sys.argv[3], "review": None, "cost_usd": None}, open(sys.argv[1], "w"), indent=2)
PY
}

if [[ -n "${LLM_REVIEW_FILE:-}" ]]; then
  python3 - "$LLM_REVIEW_FILE" "$RESULT" <<'PY'
import json, sys
review = json.load(open(sys.argv[1]))
json.dump({"status": "ok", "reason": f"provided file {sys.argv[1]}", "review": review, "cost_usd": None,
           "producer": "interactive Claude Code session (skill mode)"}, open(sys.argv[2], "w"), indent=2)
PY
  echo "llm review: using provided file $LLM_REVIEW_FILE"; exit 0
fi

if [[ "${REVIEW_MODE:-single}" == "staged" && -n "${STAGED_REVIEW_DIR:-}" ]]; then
  python3 "$SKILL_DIR/scripts/staged_review.py" --out "$OUT" --mode files --files-dir "$STAGED_REVIEW_DIR"; exit 0
fi

# Never send a diff that contains a secret to an LLM endpoint.
SECRETS="$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1])).get("security", {}).get("secrets", [])))' "$OUT/checks.json" 2>/dev/null || echo 0)"
if [[ "$SECRETS" != "0" ]]; then
  write_status skipped "gitleaks found $SECRETS secret(s); diff not sent to the LLM"; echo "llm review: skipped (secrets found)"; exit 0
fi

if ! command -v claude >/dev/null 2>&1; then
  write_status skipped "claude CLI not installed"; echo "llm review: skipped (no claude CLI)"; exit 0
fi

BARE=()
if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
  BARE=(--bare)
elif [[ -z "${CLAUDE_CODE_OAUTH_TOKEN:-}${CLAUDE_CODE_USE_BEDROCK:-}${CLAUDE_CODE_USE_VERTEX:-}" ]]; then
  write_status skipped "no LLM credentials (ANTHROPIC_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, Bedrock or Vertex)"
  echo "llm review: skipped (no credentials)"; exit 0
fi

if [[ "${REVIEW_MODE:-single}" == "staged" ]]; then
  python3 "$SKILL_DIR/scripts/staged_review.py" --out "$OUT" --mode headless; exit 0
fi

MODEL_ARGS=()
[[ -n "${CLAUDE_MODEL:-}" ]] && MODEL_ARGS=(--model "$CLAUDE_MODEL")

PROMPT="$(cat "$SKILL_DIR/references/review-prompt.md")

The review context is in the file $OUT/context.md. Read it first. Then return the JSON object."

set +e
bash "$SKILL_DIR/scripts/claude_sandbox.sh" ${BARE[@]+"${BARE[@]}"} -p "$PROMPT" \
  --output-format json \
  --json-schema "$(cat "$SKILL_DIR/references/review-schema.json")" \
  --allowedTools "Read,Grep,Glob" \
  --permission-mode dontAsk \
  --max-budget-usd "${CLAUDE_MAX_BUDGET_USD:-1.00}" \
  ${MODEL_ARGS[@]+"${MODEL_ARGS[@]}"} > "$OUT/llm-raw.json" 2> "$OUT/llm-stderr.log"
RC=$?
set -e

python3 - "$OUT/llm-raw.json" "$RESULT" "$RC" <<'PY'
import json, sys
raw_path, result_path, rc = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    raw = json.load(open(raw_path))
except Exception as exc:  # noqa: BLE001
    raw = {"is_error": True, "result": f"unreadable output: {exc}"}
ok = rc == 0 and not raw.get("is_error") and isinstance(raw.get("structured_output"), dict)
json.dump({
    "status": "ok" if ok else "error",
    "reason": "claude -p structured output" if ok else f"exit {rc}: {str(raw.get('result'))[:300]}",
    "review": raw.get("structured_output") if ok else None,
    "cost_usd": raw.get("total_cost_usd"),
    "producer": "claude -p (headless)",
}, open(result_path, "w"), indent=2)
print(f"llm review: {'ok' if ok else 'error'} cost_usd={raw.get('total_cost_usd')}")
PY
