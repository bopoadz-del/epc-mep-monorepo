# access_rules.json -- a TEST FIXTURE, not a code

This table exists so the IntegrityMonitor's access-zone check has something to
run against. Without it that branch is never executed by any test, because no
real project has supplied an access table to this service yet.

**The 600 mm figure is not sourced from any standard and carries no authority.**
It is a number chosen to make the check observable. Its citation points at this
file on purpose: anyone who traces the clause arrives here and reads this
paragraph rather than mistaking it for a requirement.

The service has no route that supplies an access table; clearance rules read from
a specification (`app/api/rules.py`) are separations between systems and go into
the clearance table. A real access table would have to cite the document and
clause of every rule in it.
