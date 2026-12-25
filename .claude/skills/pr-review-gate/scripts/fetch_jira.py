#!/usr/bin/env python3
"""Fetch the Jira ticket linked to a PR and normalise it to ticket.json.

Key lookup order: --key, then a Jira key at the start of --title, then in --branch.

Real call (when JIRA_BASE_URL is set):
  GET {JIRA_BASE_URL}/rest/api/2/issue/{KEY}?fields=summary,description,issuetype,priority
  Auth: JIRA_EMAIL + JIRA_TOKEN -> Basic (Jira Cloud API token)
        JIRA_TOKEN only         -> Bearer (Jira Data Center / Server personal access token)
Fallback (no JIRA_BASE_URL): .pr-review/fixtures/jira/{KEY}.json
"""
import argparse
import base64
import json
import os
import re
import sys
import urllib.request

KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")


def find_key(args):
    if args.key:
        return args.key
    for text in (args.title or "", args.branch or ""):
        m = KEY_RE.search(text)
        if m:
            return m.group(1)
    return None


def fetch_live(key):
    base = os.environ["JIRA_BASE_URL"].rstrip("/")
    url = f"{base}/rest/api/2/issue/{key}?fields=summary,description,issuetype,priority"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    token = os.environ.get("JIRA_TOKEN", "")
    email = os.environ.get("JIRA_EMAIL")
    if email:
        cred = base64.b64encode(f"{email}:{token}".encode()).decode()
        req.add_header("Authorization", f"Basic {cred}")
    elif token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:  # nosec B310 - URL comes from trusted CI config
        return json.load(resp), "jira-api"


def fetch_fixture(key, fixtures_dir):
    path = os.path.join(fixtures_dir, f"{key}.json")
    with open(path, encoding="utf-8") as fh:
        return json.load(fh), f"fixture:{path}"


def parse_acceptance_criteria(description):
    """Return AC lines: bullets after an 'Acceptance Criteria' heading, else all bullets."""
    lines = (description or "").splitlines()
    start = 0
    for i, line in enumerate(lines):
        if re.search(r"acceptance criteria", line, re.I):
            start = i + 1
            break
    acs = []
    for line in lines[start:]:
        m = re.match(r"\s*(?:[-*#]|\d+[.)])\s+(.*\S)", line)
        if m:
            text = m.group(1)
            idm = re.match(r"(AC\d+)\s*[:.-]\s*(.*)", text)
            acs.append({"id": idm.group(1) if idm else f"AC{len(acs) + 1}",
                        "text": idm.group(2) if idm else text})
    return acs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--key")
    ap.add_argument("--title")
    ap.add_argument("--branch")
    ap.add_argument("--fixtures", default=".pr-review/fixtures/jira")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    key = find_key(args)
    result = {"key": key, "found": False, "source": None, "summary": "", "description": "",
              "acceptance_criteria": [], "error": None}
    if not key:
        result["error"] = "No Jira key in PR title or branch"
    else:
        try:
            raw, source = fetch_live(key) if os.environ.get("JIRA_BASE_URL") else fetch_fixture(key, args.fixtures)
            fields = raw.get("fields", {})
            desc = fields.get("description") or ""
            if isinstance(desc, dict):  # Jira Cloud v3 ADF; v2 returns text
                desc = json.dumps(desc)
            result.update(found=True, source=source, summary=fields.get("summary", ""),
                          description=desc,
                          issuetype=(fields.get("issuetype") or {}).get("name"),
                          acceptance_criteria=parse_acceptance_criteria(desc))
        except Exception as exc:  # noqa: BLE001 - report, never crash the gate
            result["error"] = f"{type(exc).__name__}: {exc}"

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    print(f"ticket {key}: found={result['found']} source={result['source']} ACs={len(result['acceptance_criteria'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
