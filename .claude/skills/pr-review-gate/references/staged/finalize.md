# Stage 3: finalize (merge and try to disprove)

Several independent reviewers reviewed the same pull request. Their findings are in the
candidates file, each with an `id`. You produce the final list.

1. Merge duplicates: findings with the same root cause that one fix would resolve become one
   finding (keep the clearest explanation; list every merged id in `merged_ids`). Keep different
   defects separate, even on the same lines.
2. Try to disprove each remaining finding, as a skeptic. Open the code:
   - Reachability: can the trigger actually happen through the real callers, entry points and
     configuration?
   - Guards: does an existing check, validation, type, framework guarantee or caller already
     prevent it?
   - Context: does the claim hold against code the reviewer may not have read (other callers,
     configuration, tests)?
3. Drop a finding only for one of these reasons, recorded in `dropped` with its ids:
   `disproved_unreachable`, `disproved_guarded`, `disproved_context`, `taste_without_convention`,
   `generic_advice`, `security_without_attacker_path`. Misleading names, dead code and duplicated
   logic are defects, not taste. When unsure, keep the finding.
4. For each kept finding, fix `file`, `startLine`, `endLine` to cover the code that should
   change at the head revision, and make `title` and `body` precise. Keep or correct `severity`
   and `category`. Do not invent new findings.
