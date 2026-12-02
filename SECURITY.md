# Security Policy

## Supported versions

Security fixes are released for the latest minor version of `kotan-audit`.

| Version | Supported |
| :--- | :--- |
| 0.1.x | Yes |
| < 0.1 | No |

## Reporting a vulnerability

**Do not open a public issue for security problems.**

Report vulnerabilities privately through
[GitHub Security Advisories](https://github.com/KOTAN-AI/yield-audit-report/security/advisories/new)
or by email to **contact@kotan.ai** with the subject line "Security".

Please include:

* A description of the issue and its impact.
* Steps or a minimal input to reproduce it (synthetic data only; never real publisher logs).
* The affected version (`kotan-audit --version`).

We aim to acknowledge reports within 3 business days and to provide a remediation plan
within 14 days. We will credit reporters who wish to be credited once a fix is released.

## Security model of the open-source edition

* kotan-audit runs locally and reads only the files you pass to it. The default telemetry
  hook sends nothing over the network.
* The default `NoOpAuthProvider` allows every action. It is intended for single-user local
  use only. Do not expose the SDK as a network service without an `AuthProvider` and a
  tenant-aware `StorageBackend`.
* Table and column identifiers used in generated SQL are validated against a strict pattern,
  and file paths are passed as escaped literals.
* Plugins discovered via the `kotan_audit.plugins` entry-point group run with the same
  privileges as kotan-audit itself. Only install plugins you trust, or set
  `KOTAN_AUDIT_DISABLE_PLUGINS=1`.
* Releases are published with PyPI Trusted Publishing (OIDC); no long-lived tokens exist.
  CI actions are pinned to full commit SHAs.
