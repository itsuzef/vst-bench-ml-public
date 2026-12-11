# SPDX-FileCopyrightText: 2026 Youssef Hemimy
# SPDX-License-Identifier: MIT

"""Documentation contract for released provenance artifacts. Install jsonschema to run."""

import json
from pathlib import Path

import pytest

from .scripted_host import render

jsonschema = pytest.importorskip("jsonschema")
SCHEMAS = Path(__file__).resolve().parents[1] / "docs" / "schemas"


def validator(name):
    schema = json.loads((SCHEMAS / f"{name}.schema.json").read_text())
    return jsonschema.Draft202012Validator(schema)


@pytest.mark.parametrize("path", sorted(SCHEMAS.glob("*.schema.json")), ids=lambda p: p.stem)
def test_schema_is_valid_draft_2020_12(path):
    jsonschema.Draft202012Validator.check_schema(json.loads(path.read_text()))


def test_schema_matches_preserved_interrupted_render(tmp_path, monkeypatch):
    dataset, _ = render(tmp_path, monkeypatch, silent={"p000000_gate_c2"}, fail_at=3)
    manifest = json.loads((dataset / "manifest.json").read_text())
    check_manifest = validator("manifest")
    check_manifest.validate(manifest)
    for filename, name in [("records", "record"), ("failures", "event"), ("attempts", "attempt")]:
        check = validator(name)
        for line in (dataset / f"{filename}.jsonl").read_text().splitlines():
            check.validate(json.loads(line))

    attempts = [json.loads(line) for line in (dataset / "attempts.jsonl").read_text().splitlines()]
    outcomes = {row["disposition"]: row for row in attempts}
    assert outcomes.keys() == {"kept", "dropped", "failed", "not_attempted"}
    invalid_unattempted = dict(outcomes["not_attempted"], output=outcomes["kept"]["output"])
    assert not validator("attempt").is_valid(invalid_unattempted)
    del outcomes["dropped"]["reason"]
    assert not validator("attempt").is_valid(outcomes["dropped"])

    manifest["schema"] = "vst-bench-ml.provenance/v1"
    assert not check_manifest.is_valid(manifest)
    manifest["schema"] = "vst-bench-ml.provenance/v2"
    del manifest["artifacts"]["attempt_ledger"]
    assert not check_manifest.is_valid(manifest)
