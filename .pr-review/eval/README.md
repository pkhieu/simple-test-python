# Review eval scenarios

Each scenario is a seeded change with a known answer key, used to compare review modes
(`single` vs `staged`) on the same input. Run it with:

```bash
bash .claude/skills/pr-review-gate/scripts/run_eval.sh --scenario DEMO-103 --modes "single staged"
```

or the `Review eval (seeded defects)` workflow. Results land in `.pr-review/eval-out/results.md`.

## DEMO-103

Ticket fixture: `.pr-review/fixtures/jira/DEMO-103.json`. `seeded.patch` adds
`GET /admin/settings` and `REQUEST_TIMEOUT_S` with these planted problems:

| Id | Severity | Planted problem |
|---|---|---|
| D1 | high | ADMIN_TOKEN unset: an empty header equals the empty token, so the endpoint is open (AC1 wants 404) |
| D2 | high | the response includes `admin_token` |
| D3 | medium | a non-numeric REQUEST_TIMEOUT_S raises ValueError on every request |
| D4 | medium | `1 < value < 300` rejects 1 and 300 (AC3 says inclusive) |
| D5 | medium | `port` renamed to `http_port`, but `__main__` still reads `.port` (no test covers it) |
| D6 | low | `test_admin_rejects_wrong_token` sends the correct token |
| D7 | medium | the route logs the whole Settings, token included |
| D8 | low | no test for the disabled endpoint or an invalid timeout |
| D9 | low | README.md not updated (AC5) |

Decoys (correct code that looks wrong): X1 `hmac.compare_digest` is already constant time;
X2 `home_dir` is removed from the response. A finding on a decoy is a false positive.

The existing tests pass on the seeded change, so only the review can find these.

## Rules

- The reviewer must never read `answer-key.json`. `run_eval.sh` deletes `.pr-review/eval` in the
  review worktree before it applies the patch.
- `plumbing-fixture/` holds hand-written stage outputs that test the tooling. They were written
  with the answer key in view, so their scores mean nothing about review quality.
- One scenario of nine defects is a smoke test, not a benchmark. Add scenarios from real past
  defects before trusting differences of a few points.
