# Third-party inventory

The source archive vendors no installed packages, wheels, fonts or LINE assets.
pip retrieves the exact versions in the two lock files. Preserve the notices
and full license files in the installed distributions if redistributing them.
Package labels below follow the distribution metadata or bundled license.

| Scope | Packages | Reported license |
| --- | --- | --- |
| Runtime | annotated-doc, annotated-types, anyio, et-xmlfile, fastapi, h11, openpyxl, pydantic, pydantic-core, typing-inspection | MIT |
| Runtime | click, idna, starlette, uvicorn | BSD-3-Clause |
| Runtime, Windows | colorama | BSD-3-Clause |
| Runtime | defusedxml, typing-extensions | PSF license |
| Runtime | opentelemetry-api, tzdata | Apache-2.0 |
| Tests | certifi | MPL-2.0 |
| Tests | httpcore2, httpx2 | BSD-3-Clause |
| Tests | pygments | BSD-2-Clause |
| Tests | iniconfig, pluggy, pytest, truststore | MIT |
| Tests | packaging | Apache-2.0 OR BSD-2-Clause |

The pinned CI actions `actions/checkout`, `actions/setup-python` and
`actions/upload-artifact` are upstream MIT actions executed by GitHub,
rather than files in this distribution. CPython, SQLite and Git are operator
prerequisites with their own terms.

The example menu painter uses original geometric shapes defined in
`tools/menu_image.py`, with no stock images, fonts or trademarks. The PNGs
under `docs/preview` were captured from a new browser run against an isolated
database of synthetic volunteers. The UI uses the browser and OS system font
fallbacks. No font file is bundled or required to render a custom font.

LINE, its hosted QR login and its cloud APIs are separate services governed by
their own terms. The project applies no license to LINE's services, marks or
assets.
