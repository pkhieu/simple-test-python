# Stage 1: triage

Plan the review. Do not report problems yet.

1. Read the ticket and the diff in the context file.
2. Write `change_summary` (one or two sentences) and `change_description` (one line per logical
   change, naming the file).
3. Split the changed files into review units, at most 6. A small change is one unit. Keep files
   that must be read together in the same unit (an implementation with its tests, callers or
   configuration). Each unit has a short `name`, its `files` (paths exactly as the diff names
   them) and a `focus`: what its reviewer should check first and which files outside the unit
   are worth reading.
4. Every changed file in review scope belongs to exactly one unit. Leave out only files that
   cannot hold reviewable content (lockfiles, generated code, binaries) and the review-tooling
   paths the context file marks as out of scope.
