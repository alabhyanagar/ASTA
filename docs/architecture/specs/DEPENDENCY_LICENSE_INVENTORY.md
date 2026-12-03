# M1 Dependency License and Vulnerability Inventory

**Evidence date:** 2026-12-02
**Lockfile:** uv.lock, 65 resolved dependency packages (66 records including ASTA).
**Audit tool:** uv 0.13.12; this standalone tool is not a uv.lock dependency.

## Vulnerability scan

Command: uv audit, using the project lockfile and network access.

Result on 2026-12-02: **Found no known vulnerabilities and no adverse project statuses in 65 packages.** This is a point-in-time dependency advisory result, not a source-code security assessment or a guarantee against unknown or future advisories. The uv audit command is documented as experimental and requires network access. Rerun it whenever the lock changes. See the [uv audit reference](https://docs.astral.sh/uv/reference/cli/#uv-audit).

## Locked dependency license metadata

This table records license information reported by exact PyPI release metadata for each package version in uv.lock. The role is based on pyproject.toml: runtime/dev means a direct dependency; transitive means pulled in by those dependencies. License names are kept as reported where possible and are not a legal conclusion.

| Package | Locked version | Role | PyPI-reported license |
|---|---:|---|---|
| [annotated-types](https://pypi.org/project/annotated-types/0.8.0/) | 0.8.0 | transitive | MIT |
| [anyio](https://pypi.org/project/anyio/4.16.0/) | 4.16.0 | transitive | MIT |
| [ast-serialize](https://pypi.org/project/ast-serialize/0.13.1/) | 0.13.1 | transitive | MIT |
| [attrs](https://pypi.org/project/attrs/26.1.0/) | 26.1.0 | transitive | MIT |
| [black](https://pypi.org/project/black/26.10.1/) | 26.10.1 | dev | MIT |
| [certifi](https://pypi.org/project/certifi/2026.11.20/) | 2026.11.20 | transitive | MPL-2.0 |
| [cffi](https://pypi.org/project/cffi/2.1.1/) | 2.1.1 | transitive | MIT-0 |
| [charset-normalizer](https://pypi.org/project/charset-normalizer/3.5.3/) | 3.5.3 | transitive | MIT |
| [click](https://pypi.org/project/click/8.5.1/) | 8.5.1 | runtime | BSD-3-Clause |
| [colorama](https://pypi.org/project/colorama/0.4.6/) | 0.4.6 | transitive | BSD License |
| [coverage](https://pypi.org/project/coverage/7.17.5/) | 7.17.5 | transitive | Apache-2.0 |
| [cryptography](https://pypi.org/project/cryptography/51.0.0/) | 51.0.0 | transitive | Apache-2.0 OR BSD-3-Clause |
| [docker](https://pypi.org/project/docker/7.2.0/) | 7.2.0 | runtime | Apache-2.0 |
| [graphql-core](https://pypi.org/project/graphql-core/3.3.2/) | 3.3.2 | transitive | MIT |
| [h11](https://pypi.org/project/h11/0.16.0/) | 0.16.0 | transitive | MIT |
| [harfile](https://pypi.org/project/harfile/0.7.1/) | 0.7.1 | transitive | MIT |
| [httpcore](https://pypi.org/project/httpcore/1.0.9/) | 1.0.9 | transitive | BSD-3-Clause |
| [httpx](https://pypi.org/project/httpx/0.28.1/) | 0.28.1 | runtime | BSD License |
| [hypothesis](https://pypi.org/project/hypothesis/6.170.17/) | 6.170.17 | transitive | MPL-2.0 |
| [hypothesis-graphql](https://pypi.org/project/hypothesis-graphql/0.13.7/) | 0.13.7 | transitive | MIT |
| [idna](https://pypi.org/project/idna/3.20/) | 3.20 | transitive | BSD-3-Clause |
| [iniconfig](https://pypi.org/project/iniconfig/2.3.1/) | 2.3.1 | transitive | MIT |
| [jaraco-classes](https://pypi.org/project/jaraco-classes/3.4.0/) | 3.4.0 | transitive | MIT License |
| [jaraco-context](https://pypi.org/project/jaraco-context/6.1.2/) | 6.1.2 | transitive | MIT |
| [jaraco-functools](https://pypi.org/project/jaraco-functools/4.6.0/) | 4.6.0 | transitive | MIT |
| [jeepney](https://pypi.org/project/jeepney/0.9.0/) | 0.9.0 | transitive | MIT |
| [jsonschema](https://pypi.org/project/jsonschema/4.26.0/) | 4.26.0 | runtime | MIT |
| [jsonschema-rs](https://pypi.org/project/jsonschema-rs/0.63.1/) | 0.63.1 | transitive | MIT License |
| [jsonschema-specifications](https://pypi.org/project/jsonschema-specifications/2025.9.1/) | 2025.9.1 | transitive | MIT |
| [keyring](https://pypi.org/project/keyring/25.7.0/) | 25.7.0 | runtime | MIT |
| [librt](https://pypi.org/project/librt/0.17.0/) | 0.17.0 | transitive | MIT |
| [markdown-it-py](https://pypi.org/project/markdown-it-py/4.3.0/) | 4.3.0 | transitive | MIT License |
| [markupsafe](https://pypi.org/project/markupsafe/3.0.4/) | 3.0.4 | transitive | BSD-3-Clause |
| [mdurl](https://pypi.org/project/mdurl/0.1.2/) | 0.1.2 | transitive | MIT License |
| [more-itertools](https://pypi.org/project/more-itertools/11.2.1/) | 11.2.1 | transitive | MIT |
| [mypy](https://pypi.org/project/mypy/2.4.1/) | 2.4.1 | dev | MIT |
| [mypy-extensions](https://pypi.org/project/mypy-extensions/1.2.0/) | 1.2.0 | transitive | MIT |
| [packaging](https://pypi.org/project/packaging/26.4/) | 26.4 | transitive | Apache-2.0 OR BSD-2-Clause |
| [pathspec](https://pypi.org/project/pathspec/1.1.1/) | 1.1.1 | transitive | Mozilla Public License 2.0 (MPL 2.0) |
| [platformdirs](https://pypi.org/project/platformdirs/4.14.8/) | 4.14.8 | transitive | MIT |
| [pluggy](https://pypi.org/project/pluggy/1.7.0/) | 1.7.0 | transitive | MIT License |
| [pycparser](https://pypi.org/project/pycparser/3.12/) | 3.12 | transitive | BSD-3-Clause |
| [pydantic](https://pypi.org/project/pydantic/2.14.4/) | 2.14.4 | runtime | MIT |
| [pydantic-core](https://pypi.org/project/pydantic-core/2.50.5/) | 2.50.5 | transitive | MIT |
| [pygments](https://pypi.org/project/pygments/2.21.0/) | 2.21.0 | transitive | BSD-2-Clause |
| [pyrate-limiter](https://pypi.org/project/pyrate-limiter/4.5.1/) | 4.5.1 | transitive | MIT |
| [pytest](https://pypi.org/project/pytest/9.2.0/) | 9.2.0 | runtime + dev | MIT |
| [pytest-cov](https://pypi.org/project/pytest-cov/7.1.0/) | 7.1.0 | dev | MIT |
| [pytokens](https://pypi.org/project/pytokens/0.4.1/) | 0.4.1 | transitive | MIT |
| [pywin32](https://pypi.org/project/pywin32/312/) | 312 | transitive | Python Software Foundation License |
| [pywin32-ctypes](https://pypi.org/project/pywin32-ctypes/0.2.3/) | 0.2.3 | transitive | BSD-3-Clause |
| [pyyaml](https://pypi.org/project/pyyaml/6.0.4/) | 6.0.4 | runtime | MIT License |
| [referencing](https://pypi.org/project/referencing/0.37.0/) | 0.37.0 | transitive | MIT |
| [requests](https://pypi.org/project/requests/2.34.2/) | 2.34.2 | runtime | Apache Software License |
| [rich](https://pypi.org/project/rich/15.0.0/) | 15.0.0 | transitive | MIT License |
| [rpds-py](https://pypi.org/project/rpds-py/2026.9.1/) | 2026.9.1 | transitive | MIT |
| [ruff](https://pypi.org/project/ruff/0.17.6/) | 0.17.6 | dev | MIT |
| [schemathesis](https://pypi.org/project/schemathesis/4.34.1/) | 4.34.1 | runtime | MIT |
| [secretstorage](https://pypi.org/project/secretstorage/3.5.0/) | 3.5.0 | transitive | BSD-3-Clause |
| [sortedcontainers](https://pypi.org/project/sortedcontainers/2.4.0/) | 2.4.0 | transitive | Apache Software License |
| [tomli](https://pypi.org/project/tomli/2.5.0/) | 2.5.0 | runtime | MIT |
| [typing-extensions](https://pypi.org/project/typing-extensions/4.16.0/) | 4.16.0 | transitive | PSF-2.0 |
| [typing-inspection](https://pypi.org/project/typing-inspection/0.4.5/) | 0.4.5 | transitive | MIT |
| [urllib3](https://pypi.org/project/urllib3/2.8.0/) | 2.8.0 | transitive | MIT |
| [werkzeug](https://pypi.org/project/werkzeug/3.1.9/) | 3.1.9 | transitive | BSD-3-Clause |

## Tools and ASTA project license

| Item | Version | Reported license | Evidence / status |
|---|---:|---|---|
| uv | 0.13.12 | MIT OR Apache-2.0, user choice | The official [Astral uv repository](https://github.com/astral-sh/uv) carries both license texts; uv is not in uv.lock. |
| ASTA | 1.0.0 | Not declared | No root LICENSE file and no project license declaration were present in pyproject.toml during this audit. The project owner must choose and add an ASTA license before redistribution. |

## Audit limits and release action

This inventory records publisher-supplied package metadata, not the complete notices in every wheel or source archive. Before distributing ASTA, the owner should complete a legal/redistribution review, select an ASTA project license, verify bundled third-party notices for the actual release artifact, and decide how to publish an SBOM. No redistribution approval is implied by the metadata table or a clean vulnerability scan.
