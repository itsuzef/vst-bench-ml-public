# SPDX-FileCopyrightText: 2026 Youssef Hemimy
# SPDX-License-Identifier: MIT

"""Split a verified dataset's POSIX tar stream into bounded, ordered parts."""

import hashlib
import io
import json
import os
import tarfile
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .provenance import IntegrityError, verify_manifest
from .signing import signature_path

DEFAULT_CHUNK_BYTES = 64 * 1024 * 1024


class _Parts:
    def __init__(self, directory, limit, checksums):
        self.directory = directory
        self.limit = limit
        self.checksums = checksums
        self.number = 0
        self.part = None

    def close(self):
        if self.part is not None:
            self.part.close()
            self.checksums.write(f"{self.digest.hexdigest()}  {Path(self.part.name).name}\n")
            self.part = None

    def write(self, data):
        remaining = memoryview(data)
        while remaining:
            if self.part is None:
                self.number += 1
                path = self.directory / f"part-{self.number:012d}.tarpart"
                self.part = path.open("xb")
                self.digest = hashlib.sha256()
                self.available = self.limit
            piece = remaining[:self.available]
            self.part.write(piece)
            self.digest.update(piece)
            self.available -= len(piece)
            remaining = remaining[len(piece):]
            if self.available == 0:
                self.close()
        return len(data)


class _HashedReader:
    def __init__(self, source):
        self.source = source
        self.digest = hashlib.sha256()

    def read(self, size):
        block = self.source.read(size)
        self.digest.update(block)
        return block


def _member(archive, name, size, source):
    info = tarfile.TarInfo(name)
    info.size = size
    archive.addfile(info, source)


def write_chunks(manifest_path, destination, chunk_bytes=DEFAULT_CHUNK_BYTES):
    """Publish a completed export by renaming its staging directory."""
    path = Path(manifest_path)
    root = path.parent.resolve()
    out = Path(destination).absolute()
    if chunk_bytes < 1:
        raise IntegrityError("chunk size must be positive")
    if out.resolve().is_relative_to(root):
        raise IntegrityError("chunk destination must be outside the dataset")
    if os.path.lexists(out):
        raise IntegrityError(f"export destination already exists: {out}")

    manifest = verify_manifest(path)
    manifest_bytes = path.read_bytes()
    try:
        captured = json.loads(manifest_bytes)
    except (ValueError, UnicodeError) as exc:
        raise IntegrityError("manifest changed during export") from exc
    if captured != manifest:
        raise IntegrityError("manifest changed during export")
    artifacts = manifest["artifacts"]
    members = [artifacts["records"], artifacts["failure_ledger"]]
    if "attempt_ledger" in artifacts:
        members.append(artifacts["attempt_ledger"])
    members.extend(artifacts["outputs"])

    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as temporary:
        stage = Path(temporary) / "parts"
        stage.mkdir()
        with ExitStack() as stack:
            checksums = stack.enter_context((stage / "SHA256SUMS").open("x", encoding="ascii", newline="\n"))
            parts = _Parts(stage, chunk_bytes, checksums)
            stack.callback(parts.close)
            archive = stack.enter_context(tarfile.open(fileobj=parts, mode="w|", format=tarfile.PAX_FORMAT))
            _member(archive, path.name, len(manifest_bytes), io.BytesIO(manifest_bytes))
            for identity in members:
                member_path = (root / identity["path"]).resolve()
                name = member_path.relative_to(root).as_posix()
                if name != identity["path"] or "\\" in name:
                    raise IntegrityError(f"nonportable artifact path: {name}")
                with member_path.open("rb") as source:
                    reader = _HashedReader(source)
                    _member(archive, name, identity["bytes"], reader)
                    if reader.digest.hexdigest() != identity["sha256"] or source.read(1):
                        raise IntegrityError(f"artifact changed during export: {name}")
            signature = signature_path(path)
            if signature.exists():
                if signature.is_symlink() or not signature.is_file():
                    raise IntegrityError("invalid signature file")
                with signature.open("rb") as source:
                    _member(archive, signature.name, os.fstat(source.fileno()).st_size, source)
        if os.path.lexists(out):
            raise IntegrityError(f"export destination already exists: {out}")
        stage.rename(out)
    return out
