# Provenance JSON Schemas

These self-contained JSON Schema Draft 2020-12 documents describe files produced or consumed by vst-bench-ml (0.2.0 and 0.2.1) and the 0.2.3 companion host. The manifest schema also covers historical v1 datasets. For JSON Lines files, validate each line as a separate JSON object. An empty ledger has zero rows.

| Artifact | Schema |
|---|---|
| Sealed core or companion-finalized manifest, including identities, counts, and bound file references | [manifest.json](manifest.schema.json) |
| Kept observations | [records.jsonl row](record.schema.json) |
| Core quality drops and failures | [failures.jsonl row](event.schema.json) |
| Core v2 planned attempts, including interrupted runs | [attempts.jsonl row](attempt.schema.json) |
| Companion-finalized all-kept fixture ledger, including expected rejections | [finalized failures.jsonl row](fixture-event.schema.json) |
| Fixture, Vital, or u-he host trace | [trace row](host-trace.schema.json) |
| Independently supplied identities | [expected identities](expected-identities.schema.json) |
| Plugin parameter definitions | [parameter manifest](parameter-manifest.schema.json) |
| Exported RO-Crate metadata and W3C PROV-JSON | [crate](ro-crate.schema.json), [PROV](prov.schema.json) |
| Companion MIDI bank, expected fixture outputs, and dependency lock verification | [MIDI bank](midi-bank.schema.json), [reference outputs](fixture-expected.schema.json), [lock report](dependency-lock.schema.json) |
| Native plugin exercise inputs and results | [fixed plan](fixed-plan.schema.json), [profile report](profile-report.schema.json) |
| Release source inventories and archive receipts | [SOURCE-ARCHIVE.json](source-archive.schema.json), [archive receipt](archive-receipt.schema.json) |

The 0.2.1 wheel includes this directory. To locate it after installation, run
`python -c "from importlib.resources import files; print(files('vst_bench_ml') / 'schemas')"`.

## Validate locally

Install the Python package `jsonschema` (4.18 or later) in a validation environment. From the repository root, this example checks a v2 manifest and every row of the core attempt ledger.

```python
import json
from pathlib import Path
from jsonschema import Draft202012Validator

schemas = Path("docs/schemas")
dataset = Path("run")
manifest = json.loads((dataset / "manifest.json").read_text())
Draft202012Validator(json.loads((schemas / "manifest.schema.json").read_text())).validate(manifest)

attempt_schema = json.loads((schemas / "attempt.schema.json").read_text())
validator = Draft202012Validator(attempt_schema)
with (dataset / manifest["artifacts"]["attempt_ledger"]["path"]).open() as ledger:
    for line in ledger:
        validator.validate(json.loads(line))
```

A v1 manifest omits the core attempt ledger. In a finalized fixture run, the companion appends its own ledger entries to the initially empty failure ledger. The two files have different row schemas.

Use `vst-bench-ml verify --manifest run/manifest.json` to recompute hashes, check file inventory, and reconcile attempts, events and records. The companion gate additionally checks the fixture traces, expected outputs and bound negative cases. The export schemas describe this writer’s RO-Crate and PROV-JSON profiles. Standards-aware tools can also check their graph semantics. Audio files use NPZ and detached signatures use OpenSSH SSHSIG.

To run the schema regression checks, install the package's development dependencies and `jsonschema`, then run `python -m pytest tests/test_json_schemas.py`.
