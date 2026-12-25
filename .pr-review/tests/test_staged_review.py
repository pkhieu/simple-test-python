"""Tests for the review tooling (not the product). Run: python -m pytest .pr-review/tests -q"""
import importlib.util
import json
import os
import shutil

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, ".claude", "skills", "pr-review-gate", "scripts")
FIXTURE = os.path.join(ROOT, ".pr-review", "eval", "DEMO-103", "plumbing-fixture")
KEY = os.path.join(ROOT, ".pr-review", "eval", "DEMO-103", "answer-key.json")


def load(name):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, f"{name}.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sr = load("staged_review")
ev = load("eval_review")
SCOPE = ["app.py", "config.py", "info.py", "tests/test_admin.py", "tests/test_config.py"]


def unit(name, files):
    return {"name": name, "files": files, "focus": "x"}


def test_units_unknown_file_removed_and_leftovers_go_to_rest():
    warnings = []
    units = sr.check_units([unit("a", ["app.py", "nope.py"]), unit("b", ["app.py", "config.py"])], SCOPE, warnings)
    assert [u["name"] for u in units] == ["a", "b", "rest"]
    assert units[1]["files"] == ["config.py"]
    assert set(units[2]["files"]) == {"info.py", "tests/test_admin.py", "tests/test_config.py"}
    assert len(warnings) == 3


def test_units_over_limit_fail_closed():
    with pytest.raises(sr.StageError):
        sr.check_units([unit(str(i), [f]) for i, f in enumerate(SCOPE + ["a", "b"])], SCOPE + ["a", "b"], [])


def finding(**kw):
    base = {"file": "app.py", "startLine": 1, "endLine": 1, "severity": "low", "category": "tests", "title": "t", "body": "b"}
    base.update(kw)
    return base


def test_finalize_accounting_keeps_unaccounted_and_ignores_bad_drops():
    cands = [dict(finding(title="one"), id="U1-1", source="unit-1"), dict(finding(title="two"), id="K-1", source="contracts"),
             dict(finding(title="three"), id="C-1", source="claims")]
    final = {"kept": [dict(finding(title="one merged"), merged_ids=["U1-1", "K-1"]),
                      dict(finding(title="invented"), merged_ids=["X-9"])],
             "dropped": [{"ids": ["C-1"], "reason": "not_a_listed_reason", "note": "n"}]}
    warnings = []
    kept, dropped = sr.finalize_accounting(cands, final, warnings)
    assert [k["title"] for k in kept] == ["one merged", "three"]
    assert dropped == []
    assert any("X-9" not in w and "invented" in w for w in warnings)


def test_scores_are_computed_not_trusted():
    reqs = [{"id": "AC1", "status": "met", "evidence": ""}, {"id": "AC2", "status": "partial", "evidence": ""},
            {"id": "AC3", "status": "not_applicable", "evidence": ""}]
    req, quality, risk = sr.scores(reqs, [finding(severity="high"), finding(severity="low")], {"external": []})
    assert (req, quality, risk) == (75, 65, "high")
    assert sr.scores([], [], {"external": []}) == (50, 100, "low")


def test_validate_rejects_extra_keys_and_bad_enum():
    schema = json.load(open(os.path.join(sr.REF, "findings-schema.json")))
    sr.validate({"findings": [finding()]}, schema, "x")
    with pytest.raises(sr.StageError):
        sr.validate({"findings": [finding(severity="critical")]}, schema, "x")
    with pytest.raises(sr.StageError):
        sr.validate({"findings": [], "extra": 1}, schema, "x")


def run_files(tmp_path, files_dir):
    out = tmp_path / "out"
    out.mkdir()
    (out / "changed-files.txt").write_text("\n".join(SCOPE) + "\n")
    args = type("A", (), dict(out=str(out), mode="files", files_dir=files_dir, policy=os.path.join(ROOT, ".pr-review", "policy.yaml"),
                              backend="ast", stage_budget=0.5, parallel=2, model=""))()
    return sr.run(args)


def test_files_mode_end_to_end(tmp_path):
    result = run_files(tmp_path, os.path.join(FIXTURE, "staged"))
    assert result["status"] == "ok"
    assert [u["name"] for u in result["units"]] == ["admin endpoint", "configuration", "rest"]
    assert result["candidates"] == 8
    assert [d["ids"] for d in result["dropped"]] == [["U1-3"]]
    assert len(result["review"]["findings"]) == 6           # 5 kept + C-1 kept because finalize forgot it
    assert list(result["stages"]) == ["triage", "unit-1", "unit-2", "unit-3", "claims", "contracts", "finalize"]
    assert result["review"]["requirements_score"] == 41      # met 1 + partial 3 * 0.5 over 6 -> 41


def test_missing_stage_fails_closed(tmp_path):
    partial = tmp_path / "partial"
    shutil.copytree(os.path.join(FIXTURE, "staged"), partial)
    os.remove(partial / "contracts.json")
    with pytest.raises(sr.StageError):
        run_files(tmp_path, str(partial))


def test_eval_scores_plumbing_fixture():
    key = json.load(open(KEY))
    single = ev.score(key, json.load(open(os.path.join(FIXTURE, "single.json"))))
    assert (single["tp"], single["fp"], single["decoy_hits"]) == (2, 2, 2)
    assert single["requirements_correct"] == "5/6"


def test_eval_merged_finding_can_match_two_defects():
    key = json.load(open(KEY))
    review = {"findings": [{"file": "config.py", "line": 22, "title": "REQUEST_TIMEOUT_S: int() raises ValueError and the range check excludes 1 and 300",
                            "recommendation": "Catch ValueError; use 1 <= value <= 300 (inclusive)."}], "requirements": []}
    res = ev.score(key, review)
    assert res["defects_found"] == ["D3", "D4"] and res["tp"] == 1
