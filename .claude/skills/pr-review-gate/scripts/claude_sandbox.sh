#!/usr/bin/env bash
# Run `claude` for a review stage with only the environment it needs, and with Read, Grep and
# Glob denied on host paths that hold secrets. Every argument is passed through to claude.
#
# Why: the reviewer reads untrusted PR content. If that content steers it to read the process
# environment or a credential file, the value could end up in a finding and then in a public
# comment. This removes other tokens (JIRA_TOKEN, GH_TOKEN, ...) from the process and blocks the
# obvious paths. output_guard.py is the backstop for anything that still slips through.
# The deny-rule syntax follows Claude Code permission rules ("//" = absolute path); it has not
# been exercised against a live claude -p run in this repo yet.
set -euo pipefail

KEEP=()
for name in $(compgen -e); do
  case "$name" in
    PATH|HOME|LANG|LC_ALL|TMPDIR|TERM|USER) ;;
    ANTHROPIC_*|CLAUDE_CODE_*|CLOUD_ML_*|VERTEX_*|GOOGLE_APPLICATION_CREDENTIALS) ;;
    AWS_REGION|AWS_PROFILE|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN|AWS_BEARER_TOKEN_BEDROCK) ;;
    HTTPS_PROXY|HTTP_PROXY|NO_PROXY|https_proxy|http_proxy|no_proxy|NODE_EXTRA_CA_CERTS|SSL_CERT_FILE) ;;
    *) continue ;;
  esac
  KEEP+=("$name=${!name}")
done

DENY=()
for tool in Read Grep Glob; do
  for path in "//proc/**" "//sys/**" "//dev/**" "//etc/**" "//root/**" "//run/secrets/**" \
              "~/.ssh/**" "~/.aws/**" "~/.config/**" "~/.claude/**" "~/.docker/**" "~/.kube/**" \
              "~/.netrc" "~/.git-credentials" "**/.env" "**/.env.*"; do
    DENY+=("$tool($path)")
  done
done

exec env -i "${KEEP[@]}" claude "$@" --disallowedTools "${DENY[@]}"
