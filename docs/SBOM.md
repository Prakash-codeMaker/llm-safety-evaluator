# Software Bill of Materials (SBOM)

This repository can produce a CycloneDX 1.6 JSON Software Bill of Materials (SBOM) for its Python runtime dependency environment.

## Generate on GitHub

Run the **Software Bill of Materials** workflow from the Actions tab using `workflow_dispatch`, or create a version tag beginning with `v`. The workflow:

1. installs the declared backend, frontend and research-harness dependencies;
2. installs the pinned CycloneDX generator;
3. inventories the installed environment;
4. validates the generated JSON; and
5. uploads `sbom.cdx.json` as a 90-day workflow artifact.

The SBOM represents resolved packages in that workflow environment. It is a snapshot, not a lockfile, and it does not replace review of the individual package licences or security advisories.

## Generate locally

Use Python 3.12 for parity with the workflow:

```bash
python -m pip install -r backend/requirements.txt
python -m pip install -r frontend/requirements.txt
python -m pip install -r requirements-evaluation.txt
python -m pip install cyclonedx-bom==7.6.0
cyclonedx-py environment --spec-version 1.6 --output-format JSON --output-file sbom.cdx.json --output-reproducible
python -m json.tool sbom.cdx.json > /dev/null
```

Do not commit a locally generated SBOM as if it described a different environment. Record the commit SHA and generation date when sharing an SBOM.
