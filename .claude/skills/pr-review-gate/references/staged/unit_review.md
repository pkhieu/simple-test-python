# Stage 2a: review one unit

Your scope is one review unit, given below as `unit`. Other reviewers cover the rest of the
change, and separate reviewers check the ticket's acceptance criteria and cross-file contracts.

Read the diff hunks for your files, then the full current versions of those files and the code
they interact with. Examine every changed hunk. Start with the riskiest code: trace each changed
behaviour from its inputs to its effects, through callers and edge cases (empty, missing, zero,
very large or unusual input). Look for wrong logic, inverted or off-by-one conditions, unhandled
errors, data exposure, races, missing cleanup, misleading names, dead or debug code, and tests
that do not check what they claim.

You may report a problem in another file when a change in your unit causes it. Return every real
problem you find, or an empty list.
