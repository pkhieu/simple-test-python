# Plumbing fixture (not a model review)

Hand-written stage outputs that exercise `staged_review.py`, `run_eval.sh` and `eval_review.py`
without an LLM: a file the triage forgot (added as unit `rest`), a duplicate that the finalizer
merges, a decoy finding that the finalizer drops as `disproved_guarded`, and a candidate the
finalizer forgets (kept with a warning). They were written by the same session that wrote the
answer key, so the scores they produce say nothing about review quality. Use them only to test
the tooling. Real numbers come from `claude -p` runs (see `.pr-review/eval/README.md`).
