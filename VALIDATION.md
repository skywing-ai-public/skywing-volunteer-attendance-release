# Independent validation

Use a disposable machine, virtual environment and database. Extract the source
archive into a new directory and follow either README. The test suite replaces
LINE and never requires an access token, channel ID or real roster. All sample
identities, credentials and appointments used by tests are synthetic. Demo
credentials are randomly generated at startup and discarded with the demo.

| Check | Reproduction and expected result |
| --- | --- |
| Fresh installation | Install `requirements-dev.txt` from the archive. `python -m pip check` reports no broken requirements. |
| Local independent startup | Run `python -m demo` and use the temporary terminal credentials at `/admin`. Health is HTTP 200, unauthenticated Basic Auth is 401, and the authenticated roster is empty. Restart with `--sample` to see one synthetic row. |
| Factory and settings | Run `python -m pytest -q tests/test_distribution.py`. The real production factory uses private temporary credential files and mocked LINE responses, initializes an empty database, serves the HTTPS password form and customized roster template, uses the fixed callback origin and checks signed webhooks. |
| Product and security regressions | Run `python -m pytest -q`. Tests cover duplicate and racing submissions, normalized binding, signed webhook and replay, seconds and month cutoffs, scoped Excel, atomic batch import, exceptions, audit, CSRF, expiry, OAuth nonce/state/PKCE, every roster appointment and immediate revocation. |
| Recovery | The same suite creates a synthetic legacy database, migrates it and verifies integrity, preserved history, an independent SQLite backup and a version-compatible restore. |
| Menu | Run `python -m tools.menu_image /path/to/new.png`. An automated test verifies dimensions, size and metadata. Actual upload requires your own LINE account. |
| Package identity | From a Git clone of the pinned commit, run `python -m tools.release_bundle artifacts` and compare ZIP SHA-256 and MANIFEST.sha256 with the supplied bundle. Every included byte is taken from the clean tree. |
| Dependency advisories | In a separate audit environment, install `pip-audit` and run `pip-audit -r requirements-dev.txt --no-deps --disable-pip`. Repeat when preparing a new release or update. |

The Windows Python 3.14 clean lock installation passed pip check and all 31 tests. The dependency locks were also checked against the PyPI advisory service with pip-audit. A local Microsoft Edge run with isolated data exercised sign-in, manual add,
duplicate rejection, paste preview/apply, roster editing, attendance search,
correction, Excel download and logout. See [roster](docs/preview/roster.png),
[attendance](docs/preview/attendance.png),
[exceptions](docs/preview/exceptions.png), [reports](docs/preview/reports.png),
[preview](docs/preview/import-preview.png) and [audit](docs/preview/audit.png).

This release does not claim an end-to-end test with a newly created real LINE
channel. The operator must validate account publication, real webhook delivery,
QR/mobile sign-in, same-provider identity match, menu activation and quotas in
their own environment before onboarding volunteers. Independently inspect
both the sanitation report and the source/screenshots, since pattern matching
does not decide all personal-data and licensing questions.
