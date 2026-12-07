# Code readability

Readability is advisory, never a build gate. Prefer about 80 displayed columns;
review natural breaks from 81–100 and actively seek a clear split above 100.
Break long calls and collections one item per line, group boolean terms by
meaning, and separate distinct logical steps. Preserve semantics, types,
comments, necessary long literals, Markdown structure, and meaningful docs.

Run `python scripts/audit.py readability` for a simple line-width report. The
report is a prompt for review, not a score or pass/fail quality measure.
