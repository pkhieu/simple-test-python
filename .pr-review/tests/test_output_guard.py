"""Tests for output_guard.py and the post_comment.sh guard check. No real scanners or network."""
import base64
import hashlib
import importlib.util
import json
import os
import stat
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, ".claude", "skills", "pr-review-gate", "scripts")
spec = importlib.util.spec_from_file_location("output_guard", os.path.join(SCRIPTS, "output_guard.py"))
og = importlib.util.module_from_spec(spec)
spec.loader.exec_module(og)

KEY = "sk-ant-api03-" + "A1b2C3d4" * 6          # fake, built at runtime so no scanner flags this file
GHP = "ghp_" + "Z9y8X7w6" * 5


def setup(tmp_path, comment, extra=None):
    out = tmp_path / "out"
    out.mkdir()
    (out / "comment.md").write_text("<!-- pr-review-gate -->\n" + comment)
    (out / "gate-result.json").write_text(json.dumps({"status": "PASS", "rules": []}))
    for name, text in (extra or {}).items():
        (out / name).write_text(text)
    return out


def run(out, tmp_path, skip="gitleaks,kingfisher", allow=None):
    args = type("A", (), dict(path=str(out), comment=str(out / "comment.md"), quarantine=str(tmp_path / "q"),
                              allow=allow or str(tmp_path / "none.yaml"), skip_scanners=skip))()
    return og.guard(args)


def fake_tool(tmp_path, name, report):
    """A fake scanner that writes `report` to the path after --report-path / --output."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text("#!/usr/bin/env python3\nimport json, sys\na = sys.argv\n"
                 "i = a.index('--report-path') if '--report-path' in a else a.index('--output')\n"
                 f"open(a[i + 1], 'w').write(json.dumps({report!r}))\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(d)


def test_exact_env_value_is_redacted_and_fails_the_gate(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    out = setup(tmp_path, f"finding: {KEY}\nencoded: {base64.b64encode(KEY.encode()).decode()}\n",
                {"llm-raw.json": json.dumps({"result": KEY})})
    res = run(out, tmp_path)
    body = (out / "comment.md").read_text()
    assert KEY not in body and "[REDACTED:ANTHROPIC_API_KEY]" in body and "Output guard: FAIL" in body
    assert KEY not in (out / "llm-raw.json").read_text()
    assert res["status"] == "leak" and res["exact_leaks"] == 3
    assert json.loads((out / "gate-result.json").read_text())["status"] == "FAIL"


def test_pattern_is_redacted_without_touching_the_verdict(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    out = setup(tmp_path, f"token {GHP} here\n")
    res = run(out, tmp_path)
    assert GHP not in (out / "comment.md").read_text()
    assert res["status"] == "redacted" and res["rules"] == {"pattern:github-token": 1}
    assert json.loads((out / "gate-result.json").read_text())["status"] == "PASS"
    assert res["comment_sha256"] == hashlib.sha256((out / "comment.md").read_text().encode()).hexdigest()


def test_allowlisted_false_positive_stays(tmp_path):
    allow = tmp_path / "allow.yaml"
    allow.write_text(f"allow:\n  - sha256: {hashlib.sha256(GHP.encode()).hexdigest()}\n    reason: test fixture\n")
    out = setup(tmp_path, f"token {GHP}\n")
    res = run(out, tmp_path, allow=str(allow))
    assert GHP in (out / "comment.md").read_text() and res["status"] == "ok"


def test_gitleaks_match_is_redacted_and_unlocatable_artifact_quarantined(tmp_path, monkeypatch):
    out = setup(tmp_path, "password is hunter2hunter2 ok\n", {"notes.txt": "nothing here"})
    report = [{"RuleID": "generic", "File": str(out / "comment.md"), "Secret": "hunter2hunter2", "Match": "hunter2hunter2"},
              {"RuleID": "generic", "File": str(out / "notes.txt"), "Secret": "not-in-file-xyz", "Match": ""}]
    monkeypatch.setenv("PATH", fake_tool(tmp_path, "gitleaks", report) + os.pathsep + os.environ["PATH"])
    res = run(out, tmp_path, skip="kingfisher")
    assert "hunter2hunter2" not in (out / "comment.md").read_text()
    assert not (out / "notes.txt").exists() and (tmp_path / "q" / "notes.txt").exists()
    assert res["scanners"] == ["gitleaks"] and res["withheld"] == ["notes.txt"]


def test_unlocatable_kingfisher_finding_withholds_comment_only(tmp_path, monkeypatch):
    out = setup(tmp_path, "ordinary review text\n")
    monkeypatch.setenv("PATH", fake_tool(tmp_path, "kingfisher", {"findings": [{"rule": "x"}]}) + os.pathsep + os.environ["PATH"])
    res = run(out, tmp_path, skip="gitleaks")
    assert (out / "comment.md").read_text() == og.NOTICE
    assert res["status"] == "withheld"
    assert json.loads((out / "gate-result.json").read_text())["status"] == "PASS"   # verdict unchanged


def guarded(out):
    script = os.path.join(SCRIPTS, "post_comment.sh")
    snippet = f'MARKER="<!-- pr-review-gate -->"; source <(sed -n "/^guarded()/,/^}}/p" "{script}"); guarded "{out}/comment.md"'
    return subprocess.run(["bash", "-c", snippet], capture_output=True, text=True, check=True).stdout.strip()


def test_post_comment_posts_guarded_comment_and_refuses_changed_or_unguarded(tmp_path):
    out = setup(tmp_path, "fine\n")
    run(out, tmp_path)
    assert guarded(out) == f"{out}/comment.md"
    (out / "comment.md").write_text("changed after the guard\n")
    assert guarded(out) != f"{out}/comment.md"
    os.remove(out / "output-guard.json")
    notice = guarded(out)
    assert "comment withheld" in open(notice).read()
