#!/usr/bin/env bash
# Post or update ONE sticky review comment on the PR (found by the <!-- pr-review-gate --> marker).
#
#   post_comment.sh github    OWNER/REPO PR_NUMBER comment.md      (needs gh CLI + GH_TOKEN)
#   post_comment.sh bitbucket-dc  PR_NUMBER comment.md             (needs BB_URL BB_PROJECT BB_REPO BB_TOKEN)
#   post_comment.sh bitbucket-cloud PR_NUMBER comment.md           (needs BB_WORKSPACE BB_REPO BB_USER BB_APP_PASSWORD)
#
# GitHub renders ```mermaid blocks in comments. For Bitbucket, check that your version renders
# Mermaid; if not, the code block still shows as text.
set -euo pipefail
MARKER="${PR_GATE_MARKER:-<!-- pr-review-gate -->}"   # must match gate.py
TARGET="${1:?target: github|bitbucket-dc|bitbucket-cloud}"

# Post only what the output guard (output_guard.py) checked. A missing guard result or a comment
# changed after the guard ran is replaced by a fixed notice (fail closed on publication only).
guarded() { # comment-file -> prints the path of the file to post
  local body="$1" dir notice
  dir="$(dirname "$body")"
  if python3 -c '
import hashlib, json, sys
try:
    g = json.load(open(sys.argv[1]))
    body = open(sys.argv[2], encoding="utf-8").read()
    ok = g.get("comment_sha256") == hashlib.sha256(body.encode()).hexdigest()
except Exception:
    ok = False
sys.exit(0 if ok else 1)
' "$dir/output-guard.json" "$body"; then
    echo "$body"
  else
    notice="$(mktemp)"
    printf '%s\n## PR Review Gate: comment withheld\n\nThe output guard did not approve this comment, so it is not shown. The gate verdict is unchanged: see the job result.\n' "$MARKER" > "$notice"
    echo "post_comment: output guard result missing or comment changed; posting a notice instead" >&2
    echo "$notice"
  fi
}

case "$TARGET" in
  github)
    REPO="${2:?owner/repo}"; PR="${3:?pr number}"; BODY_FILE="${4:?comment file}"
    BODY_FILE="$(guarded "$BODY_FILE")"
    ID="$(gh api "repos/$REPO/issues/$PR/comments?per_page=100" \
          --jq "[.[] | select(.body | startswith(\"$MARKER\"))][-1].id // empty")"
    if [[ -n "$ID" && "${NEW_COMMENT:-0}" != "1" ]]; then
      gh api -X PATCH "repos/$REPO/issues/comments/$ID" -F "body=@$BODY_FILE" --jq .html_url
    else
      gh api -X POST "repos/$REPO/issues/$PR/comments" -F "body=@$BODY_FILE" --jq .html_url
    fi
    ;;
  bitbucket-dc)
    PR="${2:?pr id}"; BODY_FILE="${3:?comment file}"
    BODY_FILE="$(guarded "$BODY_FILE")"
    python3 - "$BODY_FILE" > /tmp/bb-body.json <<'PY'
import json, sys
print(json.dumps({"text": open(sys.argv[1]).read()}))
PY
    curl -sS -f -X POST -H "Authorization: Bearer $BB_TOKEN" -H "Content-Type: application/json" \
      --data @/tmp/bb-body.json \
      "$BB_URL/rest/api/1.0/projects/$BB_PROJECT/repos/$BB_REPO/pull-requests/$PR/comments" >/dev/null
    echo "posted to Bitbucket DC PR $PR"
    ;;
  bitbucket-cloud)
    PR="${2:?pr id}"; BODY_FILE="${3:?comment file}"
    BODY_FILE="$(guarded "$BODY_FILE")"
    python3 - "$BODY_FILE" > /tmp/bb-body.json <<'PY'
import json, sys
print(json.dumps({"content": {"raw": open(sys.argv[1]).read()}}))
PY
    curl -sS -f -X POST -u "$BB_USER:$BB_APP_PASSWORD" -H "Content-Type: application/json" \
      --data @/tmp/bb-body.json \
      "https://api.bitbucket.org/2.0/repositories/$BB_WORKSPACE/$BB_REPO/pullrequests/$PR/comments" >/dev/null
    echo "posted to Bitbucket Cloud PR $PR"
    ;;
  *) echo "unknown target $TARGET" >&2; exit 2 ;;
esac
