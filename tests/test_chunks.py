# SPDX-FileCopyrightText: 2026 Youssef Hemimy
# SPDX-License-Identifier: MIT

import hashlib
import io
import json
import tarfile

import pytest

from vst_bench_ml import chunks, cli, provenance
from .scripted_host import render


@pytest.mark.parametrize("legacy", [False, True])
def test_parts_reassemble_as_a_standard_tar(tmp_path, monkeypatch, legacy):
    dataset, _ = render(tmp_path, monkeypatch, silent={"p000000_gate_c2"})
    path = dataset / "manifest.json"
    if legacy:
        manifest = json.loads(path.read_text())
        manifest["schema"] = provenance.SCHEMA_V1
        del manifest["attempts"], manifest["identity_checks"], manifest["artifacts"]["attempt_ledger"]
        (dataset / "attempts.jsonl").unlink()
        provenance.write_manifest(path, manifest)
    (dataset / "manifest.json.sig").write_bytes(b"signature byte-preservation test")
    out = tmp_path / "chunks"
    cli.main(["export", "--manifest", str(path), "--chunks", str(out), "--chunk-bytes", "1031"])

    stream = io.BytesIO()
    lines = (out / "SHA256SUMS").read_text().splitlines()
    assert len(lines) > 1
    for index, line in enumerate(lines, 1):
        digest, name = line.split("  ")
        assert name == f"part-{index:012d}.tarpart"
        data = (out / name).read_bytes()
        assert 0 < len(data) <= 1031
        if index != len(lines):
            assert len(data) == 1031
        assert hashlib.sha256(data).hexdigest() == digest
        stream.write(data)

    stream.seek(0)
    restored = tmp_path / "restored"
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for member in archive:
            source = archive.extractfile(member)
            assert member.isfile()
            target = restored / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read())
    original = {p.relative_to(dataset): p.read_bytes() for p in dataset.rglob("*") if p.is_file()}
    assert original == {p.relative_to(restored): p.read_bytes() for p in restored.rglob("*") if p.is_file()}
    provenance.verify_manifest(restored / path.name)


def test_export_refusals(tmp_path, monkeypatch):
    dataset, _ = render(tmp_path, monkeypatch)
    manifest = dataset / "manifest.json"
    existing = tmp_path / "existing"
    existing.mkdir()
    for target, limit, message in [
        (dataset / "nested" / "parts", 2048, "outside the dataset"),
        (existing, 2048, "already exists"),
        (tmp_path / "invalid", 0, "positive"),
    ]:
        with pytest.raises(provenance.IntegrityError, match=message):
            chunks.write_chunks(manifest, target, limit)
    assert not list(existing.iterdir())
    with pytest.raises(SystemExit, match="requires --chunks"):
        cli.main(["export", "--manifest", str(manifest), "--prov", "result.json", "--chunk-bytes", "3"])

    # Change one bound file after strict source verification, keeping its size.
    verify = chunks.verify_manifest

    def change_after_check(path):
        result = verify(path)
        output = dataset / result["artifacts"]["outputs"][0]["path"]
        output.write_bytes(b"x" * output.stat().st_size)
        return result

    monkeypatch.setattr(chunks, "verify_manifest", change_after_check)
    destination = tmp_path / "changed"
    with pytest.raises(provenance.IntegrityError, match="changed during export"):
        chunks.write_chunks(manifest, destination, 1024)
    assert not destination.exists()
    with pytest.raises(provenance.IntegrityError, match="mismatch"):
        chunks.write_chunks(manifest, destination)
