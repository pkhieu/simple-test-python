# Stage 2b: claims and acceptance criteria (whole change)

Compare what the change says with what it does.

1. Judge every acceptance criterion in the ticket separately as `met`, `partial`, `missing` or
   `not_applicable`. Evidence must point to a file:line or a test name. Do not mark `met`
   without evidence in the diff or in a file you read. Without criteria in the ticket, return an
   empty `requirements` list.
2. Report as findings (category `requirements` or `tests`): documentation, comments, names and
   messages that describe different behaviour; tests that do not check what their name or
   comment claims, cannot fail, or miss the new behaviour; and each unmet criterion anchored at
   the code that should provide it.
