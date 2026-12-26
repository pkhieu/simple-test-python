#!/usr/bin/env python3
"""Output guard: scan everything the gate is about to publish (PR comment, artifacts) for secrets.

    output_guard.py --path OUT_DIR [--comment OUT_DIR/comment.md] [--quarantine DIR]

Layers, from no false positives to some:

  1. exact     values of secret environment variables (OUTPUT_GUARD_ENV plus a fixed list),
               raw, base64 and URL-encoded. A hit is a real leak, never a false positive: the value
               is redacted, the gate verdict becomes FAIL, and exit code is 3.
  2. pattern   known token formats with fixed prefixes (sk-ant-, ghp_, github_pat_, AKIA, xox?-,
               private key blocks, JWTs). Redacted; the verdict is unchanged.
  3. scanner   gitleaks (`gitleaks dir`) and, if installed, kingfisher. Each finding's matched text is
               redacted where it can be located; the verdict is unchanged. A finding that cannot be
               located withholds that file: the comment is replaced by a short notice, an artifact
               file moves to the quarantine folder, which is never uploaded.

A false positive therefore costs a redacted word or a withheld comment, never a red pipeline.
Known false positives go in .pr-review/output-guard-allow.yaml as sha256 hashes of the matched
text (never the text itself). The guard writes OUT_DIR/output-guard.json with counts, rule names
and the sha256 of the final comment; post_comment.sh refuses to post a comment that does not match.
If the guard itself fails, it exits 2 and post_comment.sh posts only a fixed notice (fail closed).
"""
import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess  # nosec B404 - runs local scanners with fixed argument lists
import sys
import tempfile
import urllib.parse

import yaml

SECRET_ENV = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "GH_TOKEN",
              "GITHUB_TOKEN", "JIRA_TOKEN", "BB_TOKEN", "BB_APP_PASSWORD", "AWS_SECRET_ACCESS_KEY",
              "AWS_SESSION_TOKEN", "AWS_BEARER_TOKEN_BEDROCK", "GATEWAY_API_KEY"]
MIN_SECRET_LEN = 12
PATTERNS = {
    "anthropic-key": r"sk-ant-[A-Za-z0-9_\-]{20,}",
    "github-token": r"\bgh[pousr]_[A-Za-z0-9]{36,}\b",
    "github-pat": r"\bgithub_pat_[A-Za-z0-9_]{40,}\b",
    "aws-access-key-id": r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    "slack-token": r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b",
    "google-api-key": r"\bAIza[0-9A-Za-z_\-]{35}\b",
    "private-key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----",
    "jwt": r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b",
}
TEXT_EXT = {".md", ".json", ".txt", ".log", ".patch", ".yaml", ".yml", ".xml", ".html", ".csv", ""}
MAX_BYTES = 20 * 1024 * 1024
NOTICE = ("<!-- pr-review-gate -->\n## PR Review Gate: comment withheld\n\n"
          "The output guard flagged content in this review that it could not safely redact, so the "
          "comment is not shown. The gate verdict is unchanged: see the job result. "
          "Reviewers can inspect the run locally.\n")


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def secret_values(extra_names):
    values = {}
    for name in SECRET_ENV + extra_names:
        v = os.environ.get(name, "")
        if len(v) >= MIN_SECRET_LEN:
            for form in {v, base64.b64encode(v.encode()).decode(), urllib.parse.quote(v, safe="")}:
                values[form] = name
    return values


def text_files(root, skip):
    for d, _, files in os.walk(root):
        for f in files:
            p = os.path.join(d, f)
            if os.path.abspath(p) in skip or os.path.islink(p):
                continue
            if os.path.splitext(f)[1].lower() in TEXT_EXT and os.path.getsize(p) <= MAX_BYTES:
                yield p


def run_scanner(cmd, report):
    try:
        subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)  # nosec B603
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{cmd[0]} failed to run: {exc}") from exc
    if not os.path.exists(report):
        raise RuntimeError(f"{cmd[0]} wrote no report")
    with open(report, encoding="utf-8") as fh:
        raw = fh.read().strip()
    return json.loads(raw) if raw else []


def gitleaks_findings(scan_dir):
    exe = shutil.which("gitleaks")
    if not exe:
        return None
    report = os.path.join(tempfile.mkdtemp(), "gitleaks.json")
    data = run_scanner([exe, "dir", "--no-banner", "--exit-code", "0", "--report-format", "json",
                        "--report-path", report, scan_dir], report) or []
    return [{"tool": "gitleaks", "rule": d.get("RuleID"), "file": d.get("File"),
             "texts": [t for t in (d.get("Secret"), d.get("Match")) if t]} for d in data]


def _strings(node, keys=("snippet", "match", "matched", "secret", "value")):
    """Kingfisher's JSON field names are not pinned here: collect candidate matched strings."""
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(v, str) and any(s in k.lower() for s in keys):
                yield v
            else:
                yield from _strings(v, keys)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v, keys)


def kingfisher_findings(path):
    exe = shutil.which("kingfisher")
    if not exe:
        return None
    report = os.path.join(tempfile.mkdtemp(), "kingfisher.json")
    data = run_scanner([exe, "scan", path, "--format", "json", "--output", report, "--quiet",
                        "--no-validate", "--no-update-check"], report)
    items = data if isinstance(data, list) else data.get("findings", data.get("results", []))
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items:
        texts = [t for t in _strings(it) if len(t) >= 8]
        out.append({"tool": "kingfisher", "rule": str(it.get("rule", it.get("rule_name", "finding")))
                    if isinstance(it, dict) else "finding", "file": None, "texts": texts})
    return out


def load_allow(path):
    if not path or not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh) or {}
    return {e["sha256"] for e in doc.get("allow", []) if "sha256" in e}


class Guard:
    def __init__(self, values, allow):
        self.values, self.allow = values, allow
        self.exact, self.redactions, self.rules = 0, 0, {}

    def _note(self, rule):
        self.rules[rule] = self.rules.get(rule, 0) + 1
        self.redactions += 1

    def redact(self, text):
        for value, name in sorted(self.values.items(), key=lambda kv: -len(kv[0])):
            n = text.count(value)
            if n:
                text = text.replace(value, f"[REDACTED:{name}]")
                self.exact += n
                for _ in range(n):
                    self._note(f"exact:{name}")
        for rule, pat in PATTERNS.items():
            def sub(m, rule=rule):
                if sha(m.group(0)) in self.allow:
                    return m.group(0)
                self._note(f"pattern:{rule}")
                return f"[REDACTED:{rule}]"
            text = re.sub(pat, sub, text)
        return text

    def redact_texts(self, text, texts, rule):
        """Redact scanner matches; return (text, located). Located: one match text was found and
        redacted (the secret and the full match usually overlap), or every text is allowlisted."""
        found, allowed = False, True
        for t in sorted(set(texts), key=len, reverse=True):
            if sha(t) in self.allow:
                continue
            allowed = False
            if t in text:
                n = text.count(t)
                text = text.replace(t, f"[REDACTED:{rule}]")
                found = True
                for _ in range(n):
                    self._note(f"scanner:{rule}")
        return text, found or (allowed and bool(texts))


def guard(args):
    root = os.path.abspath(args.path)
    quarantine = os.path.abspath(args.quarantine)
    g = Guard(secret_values([n for n in os.environ.get("OUTPUT_GUARD_ENV", "").split(",") if n]), load_allow(args.allow))
    files = list(text_files(root, {os.path.join(root, "output-guard.json")}))
    for p in files:                                     # layers 1 and 2
        with open(p, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        new = g.redact(text)
        if new != text:
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(new)

    scanners, withheld = [], []
    for name, fn in (("gitleaks", gitleaks_findings), ("kingfisher", kingfisher_findings)):  # layer 3
        if name in args.skip_scanners.split(","):
            continue
        found = fn(root)
        if found is None:
            continue
        scanners.append(name)
        for f in found:
            targets = [os.path.join(root, f["file"]) if f["file"] and not os.path.isabs(f["file"]) else f["file"]]
            if not f["file"]:
                targets = files
            located_anywhere = False
            for p in targets:
                if not p or not os.path.exists(p):
                    continue
                with open(p, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                new, ok = g.redact_texts(text, f["texts"], f["rule"] or f["tool"])
                if new != text:
                    located_anywhere = True
                    with open(p, "w", encoding="utf-8") as fh:
                        fh.write(new)
                if f["file"] and not ok:
                    withheld.append(p)
            if not f["file"] and f["texts"] and not located_anywhere and not all(sha(t) in g.allow for t in f["texts"]):
                withheld.append(args.comment or "")
            if not f["texts"] and not all_allowed(f, g):
                withheld.append(targets[0] if f["file"] else (args.comment or ""))

    comment = os.path.abspath(args.comment) if args.comment else None
    withheld_files = sorted({os.path.abspath(p) for p in withheld if p})
    for p in withheld_files:
        if p == comment:
            continue
        rel = os.path.relpath(p, root)
        dest = os.path.join(quarantine, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.move(p, dest)
    comment_withheld = comment in withheld_files
    if comment and (comment_withheld or not os.path.exists(comment)):
        with open(comment, "w", encoding="utf-8") as fh:
            fh.write(NOTICE)

    if comment and g.exact:
        with open(comment, encoding="utf-8") as fh:
            body = fh.read()
        banner = (f"**Output guard: FAIL.** The review output contained {g.exact} value(s) of a secret environment "
                  "variable (redacted below). This usually means content in the PR steered the reviewer. "
                  "The gate fails; treat the PR as hostile until a person has read it.\n\n")
        marker = "<!-- pr-review-gate -->\n"
        body = body.replace(marker, marker + banner, 1) if body.startswith(marker) else banner + body
        with open(comment, "w", encoding="utf-8") as fh:
            fh.write(body)
        gate_path = os.path.join(root, "gate-result.json")
        if os.path.exists(gate_path):
            with open(gate_path, encoding="utf-8") as fh:
                gate = json.load(fh)
            gate["status"] = "FAIL"
            gate.setdefault("rules", []).append({"rule": "No secret values in review output (output guard)",
                                                 "threshold": "0", "actual": g.exact, "passed": False})
            with open(gate_path, "w", encoding="utf-8") as fh:
                json.dump(gate, fh, indent=2)

    if comment and os.path.exists(comment) and g.redactions and not comment_withheld:
        with open(comment, "a", encoding="utf-8") as fh:
            fh.write(f"\n<sub>Output guard: {g.redactions} value(s) redacted "
                     f"({', '.join(f'{k} x{v}' for k, v in sorted(g.rules.items()))}).</sub>\n")

    result = {
        "status": "leak" if g.exact else "withheld" if withheld_files else "redacted" if g.redactions else "ok",
        "exact_leaks": g.exact, "redactions": g.redactions, "rules": g.rules,
        "scanners": scanners, "withheld": [os.path.relpath(p, root) for p in withheld_files],
        "comment_sha256": sha(open(comment, encoding="utf-8").read()) if comment and os.path.exists(comment) else None,
    }
    with open(os.path.join(root, "output-guard.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2)
    return result


def all_allowed(f, g):
    return bool(f["texts"]) and all(sha(t) in g.allow for t in f["texts"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--path", required=True, help="folder to scan and redact in place")
    ap.add_argument("--comment", help="the PR comment file inside --path")
    ap.add_argument("--quarantine", default=".pr-review/quarantine")
    ap.add_argument("--allow", default=".pr-review/output-guard-allow.yaml")
    ap.add_argument("--skip-scanners", default=os.environ.get("OUTPUT_GUARD_SKIP", ""))
    args = ap.parse_args()
    try:
        result = guard(args)
    except Exception as exc:  # noqa: BLE001 - any guard failure must stop publication
        print(f"output guard FAILED: {exc}", file=sys.stderr)
        stale = os.path.join(args.path, "output-guard.json")
        if os.path.exists(stale):
            os.remove(stale)
        return 2
    print(f"output guard: {result['status']}: {result['redactions']} redaction(s), "
          f"{result['exact_leaks']} exact leak(s), withheld {result['withheld'] or 'none'}, "
          f"scanners {result['scanners'] or 'none'}")
    return 3 if result["exact_leaks"] else 0


if __name__ == "__main__":
    sys.exit(main())
