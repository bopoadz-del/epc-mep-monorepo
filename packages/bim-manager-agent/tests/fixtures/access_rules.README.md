# access_rules.json -- a TEST FIXTURE, not a code

This table exists so the IntegrityMonitor's access-zone check has something to
run against. Without it that branch is never executed by any test, because no
real project has approved an access rule in this service yet.

**The 600 mm figure is not sourced from any standard and carries no authority.**
It is a number chosen to make the check observable. Its citation points at this
file on purpose: anyone who traces the clause arrives here and reads this
paragraph rather than mistaking it for a requirement.

A real access rule comes from a project's specification: read out of it, then
approved by a named person with `applies_to: access` (`app/api/rules.py`). It
cites its document and clause like every other rule.
