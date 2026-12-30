"""The architectural safety net: rules R1-R14 over the source of `app`.

Specified by `architecture-audit/11-target-architecture-validation.md` (7.4 for
the rules, 7.6 for how they are enforced). Nothing here is a test: the tests are
`tests/unit/test_architecture_*.py`, which CI already collects.

* `ownership.json` - who will own each file and each symbol that leaves its file
  (appendices A and B). Temporary: every move deletes its own lines.
* `ownership.py`, `source.py` - that map, and the parsed source.
* `imports.py`, `data_access.py` - the rules an import shows, and the rules only
  the code shows.
* `baseline.json`, `baseline.py` - the violations that exist today, one by one.
"""
