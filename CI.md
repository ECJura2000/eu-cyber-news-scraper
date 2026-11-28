# CI change routing

Existing push/PR triggers, Python 3.11/3.12/3.13 matrix and job names are retained. Only an explicit allowlist of ordinary documentation (README, CHANGELOG, NOTICE and CI) qualifies for a lightweight path. Git diff whitespace/conflict validation (Markdown hard breaks allowed), canonical institution data checks and dependency audits still run in that path, but code lint/type checking, the 92% coverage suite and distribution build/install smoke are skipped. Generated ministry/source Markdown, registry JSON, ministry inventory, code, dependencies, packaging and all unknown paths use the complete original matrix. Manual runs, mixed/unknown changes and missing diffs use full checks.

The weekly news job, scheduled ministry and URL audits, paused-source canary, release workflow, source quality gates and durable-state handling are unchanged. The full matrix remains necessary for registry/data changes because the catalog is packaged and parsed by every supported Python version. No branch protection or source policy changes.

Security compatibility: patched Soup Sieve 4.x requires Python >=3.11.5. The supported minor versions and CI matrix (3.11/3.12/3.13) are unchanged; installations on 3.11.0–3.11.4 must upgrade Python before installing.
