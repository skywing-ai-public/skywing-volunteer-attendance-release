# Security

Report vulnerabilities privately through **Security → Report a vulnerability**
on this repository when available. If unavailable, contact the maintainers
privately through their GitHub profile and request a secure channel before
sharing details. Public issues are for ordinary bugs. Include affected version,
impact and a safe reproduction using synthetic data. Never include credentials,
LINE IDs, real roster records or an OAuth callback URL in your report.

Production requires HTTPS, one worker, private persistent state and separate
Messaging API and LINE Login credentials. Trust forwarded headers only from
your local proxy and have the proxy replace client-supplied IP headers. Disable
request logging, analytics and trace capture for OAuth callback URLs and
request bodies throughout the proxy/app chain. Restrict who can read the state
and backups. Publish your own privacy and retention policy.

Support targets the latest v1 release. Before updating, audit both locks in an
isolated environment with a current `pip-audit` installation, consult vendor
advisories, update all affected pins together, verify package provenance and
license changes, then run the suite and rehearse backup restoration. If
compromised, revoke and rotate the affected credential in its own LINE channel,
verify the dedicated bot and retest. Do not distribute backup data for debugging.
