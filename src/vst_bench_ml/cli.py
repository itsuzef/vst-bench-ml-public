# SPDX-FileCopyrightText: 2026 Youssef Hemimy
# SPDX-License-Identifier: MIT

"""Command-line interface for the generic rendering core."""

from __future__ import annotations

import argparse
import json
import math
import os
import tempfile
from pathlib import Path

from . import attempts, batch, chunks, export, identity, interop, introspect, provenance, quality, sampling, seeding, signing
from .client import TestHostClient, TestHostError
from .midi_signals import signal_names


def _processor(
    audio_dir: Path,
    target_lufs: float,
    keep_bad: bool,
    sink,
    dataset_root: Path,
    raw_outputs: dict,
):
    audio_dir.mkdir(parents=True, exist_ok=True)

    def process(record: dict, wav_path: str):
        # Identity of the audio as received from the host, before any processing.
        raw_outputs[attempts.attempt_id(record["patch_id"], record["signal"])] = {
            "bytes": os.path.getsize(wav_path),
            "sha256": provenance.sha256_file(wav_path),
        }
        samples, sample_rate = quality.load_wav(wav_path)
        report = quality.assess(samples, sample_rate)
        if not keep_bad and (report["silent"] or report["clipped"]):
            record["_drop_reason"] = (
                "quality:silent" if report["silent"] else "quality:clipped"
            )
            os.remove(wav_path)
            return None
        normalized, input_lufs = quality.normalize_lufs(
            samples, sample_rate, target_lufs
        )
        npz_path = audio_dir / (Path(wav_path).stem + ".npz")
        try:
            export.save_npz(normalized, sample_rate, str(npz_path))
            os.remove(wav_path)
            output_identity = provenance.file_identity(npz_path, dataset_root)
        except BaseException:
            # No record will exist for this output: do not leave an unlisted file.
            npz_path.unlink(missing_ok=True)
            raise
        record.update(
            {
                "audio_path": output_identity["path"],
                "sample_rate": int(sample_rate),
                "in_lufs": (
                    round(float(input_lufs), 2) if math.isfinite(input_lufs) else None
                ),
                "quality": report,
                "observed_at": provenance.observed_at(),
                "output": output_identity,
            }
        )
        sink.write(json.dumps(record, sort_keys=True) + "\n")
        sink.flush()
        return record

    return process


def cmd_render(args: argparse.Namespace) -> None:
    started_at = provenance.observed_at()
    manifest_path = Path(args.param_manifest)
    if not manifest_path.is_file():
        raise SystemExit(f"parameter manifest does not exist: {manifest_path}")
    if args.n < 1 or args.seconds <= 0 or args.sr < 1:
        raise SystemExit("--n, --seconds, and --sr must be positive")
    signals = tuple(filter(None, args.signals.split(",")))
    unknown = sorted(set(signals) - set(signal_names()))
    if not signals or unknown:
        raise SystemExit(f"invalid --signals value; unknown signals: {unknown}")
    if len(signals) != len(set(signals)):
        raise SystemExit("invalid --signals value; duplicate signals are not allowed")

    try:
        specs_all = introspect.load_manifest(manifest_path)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise SystemExit(f"malformed parameter manifest: {manifest_path}") from exc
    specs = introspect.audio_relevant(specs_all)
    if args.exclude_groups:
        specs = introspect.exclude_groups(specs, set(args.exclude_groups.split(",")))
    if not specs:
        raise SystemExit("parameter manifest has no parameters eligible for rendering")
    varied_indices = [spec.index for spec in specs]
    try:
        parameter_identity = provenance.parameter_manifest_identity(
            manifest_path, varied_indices
        )
    except provenance.IntegrityError as exc:
        raise SystemExit(str(exc)) from exc

    client = TestHostClient(port=args.port)
    try:
        reported = client.ensure_plugin(args.plugin)
    except (OSError, TestHostError) as exc:
        raise SystemExit(str(exc)) from exc
    if parameter_identity["plugin"] != reported["plugin_identifier"]:
        raise SystemExit(
            "parameter manifest plugin does not match loaded plugin: "
            f"{parameter_identity['plugin']} != {reported['plugin_identifier']}"
        )
    # Fail closed before rendering if the files are not the ones expected.
    try:
        expected = identity.load_expected(args.expect_identities) if args.expect_identities else None
        observed = identity.observe(args.plugin, args.host_executable)
        comparisons = identity.compare(expected, reported["host"], reported["plugin"], observed)
    except provenance.IntegrityError as exc:
        raise SystemExit(str(exc)) from exc

    seed = seeding.master_from_label(args.seed_label)
    rng = seeding.patch_rng(seed, reported["plugin_identifier"], "plan", 0)
    plan = sampling.plan(specs, args.n, rng)
    plan_identity = provenance.sampling_plan_identity(plan)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    records_path = out / "records.jsonl"
    ledger_path = out / "failures.jsonl"
    attempts_path = out / attempts.LEDGER_NAME
    records = []
    events = []
    raw_outputs = {}
    caught = None

    with (
        records_path.open("w", encoding="utf-8") as record_sink,
        ledger_path.open("w", encoding="utf-8") as ledger_sink,
    ):

        def preserve_event(event):
            entry = {
                "sequence": len(events),
                "observed_at": provenance.observed_at(),
                **event,
            }
            events.append(entry)
            ledger_sink.write(json.dumps(entry, sort_keys=True) + "\n")
            ledger_sink.flush()

        process = _processor(
            out / "audio", args.target_lufs, args.keep_bad, record_sink, out, raw_outputs
        )
        try:
            with tempfile.TemporaryDirectory(prefix="vst_bench_ml_") as wav_dir:
                batch.generate(
                    client,
                    specs,
                    plan,
                    out,
                    signals=signals,
                    signal_mode=args.signal_mode,
                    num_samples=int(args.seconds * args.sr),
                    wav_dir=wav_dir,
                    process=process,
                    event_sink=preserve_event,
                    records=records,
                )
        except (Exception, KeyboardInterrupt) as exc:
            caught = exc

    try:
        observed["plugin_sha256_after"] = identity.path_digest(args.plugin)
    except provenance.IntegrityError:
        observed["plugin_sha256_after"] = None
    if caught is None and observed["plugin_sha256_after"] != observed["plugin_sha256"]:
        caught = provenance.IntegrityError("plugin files changed during the run")
    dropped = sum(event["status"] == "drop" for event in events)
    failures = sum(event["status"] == "failure" for event in events)
    outputs = [record["output"] for record in records]
    rows = attempts.build_ledger(plan, signals, args.signal_mode, records, events, raw_outputs)
    attempts_path.write_text(
        "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8"
    )
    payload = {
        "schema": provenance.SCHEMA,
        "observation": {
            "started_at": started_at,
            "completed_at": provenance.observed_at(),
            "status": "failed" if caught else "completed",
        },
        "identities": {
            "package": provenance.package_identity(),
            "host": reported["host"],
            "plugin": reported["plugin"],
            "parameters": parameter_identity,
            "environment": provenance.environment_identity(),
            "dependencies": provenance.dependency_identity(),
            "rng": {
                "algorithm": "numpy.random.Generator(PCG64)",
                "seed_derivation": "vst_bench_ml.seeding.patch_rng/v1",
                "master_seed": seed,
                "seed_label": args.seed_label,
                "plugin_identifier": reported["plugin_identifier"],
                "stage": "plan",
                "stream_index": 0,
                "requested_patches": args.n,
                "plan_patches": plan_identity["patches"],
                "plan_sha256": plan_identity["sha256"],
            },
            "normalization": provenance.normalization_identity(args.target_lufs),
        },
        "request": {
            "requested_patches": args.n,
            "signals": list(signals),
            "signal_mode": args.signal_mode,
            "seconds": args.seconds,
            "sample_rate": args.sr,
            "keep_bad": args.keep_bad,
            "excluded_groups": sorted(filter(None, args.exclude_groups.split(","))),
        },
        "outcomes": {
            "kept": len(records),
            "dropped": dropped,
            "failures": failures,
        },
        "attempts": attempts.counts(rows),
        "identity_checks": identity.record(expected, observed, comparisons),
        "artifacts": {
            "records": provenance.file_identity(records_path, out),
            "failure_ledger": provenance.file_identity(ledger_path, out),
            "attempt_ledger": provenance.file_identity(attempts_path, out),
            "outputs": outputs,
            "outputs_sha256": provenance.canonical_sha256(outputs),
        },
        "record_schema": export.RECORD_SCHEMA,
    }
    provenance.write_manifest(out / "manifest.json", payload)
    provenance.verify_manifest(out / "manifest.json")
    if isinstance(caught, KeyboardInterrupt):
        raise caught
    if caught is not None:
        raise SystemExit(
            f"render failed after provenance was preserved: {caught}"
        ) from caught


def cmd_sign(args: argparse.Namespace) -> None:
    try:
        provenance.verify_manifest(args.manifest)  # never sign a dataset that would not verify
        signature = signing.sign(args.manifest, args.key)
    except provenance.IntegrityError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"signed: {signature} (manifest SHA-256 {provenance.sha256_file(args.manifest)})")


def cmd_verify(args: argparse.Namespace) -> None:
    signer = None
    try:
        # Outside trust first: a coherently rewritten dataset fails here.
        # "is not None": an empty value (an unset shell variable) must fail, not skip the check.
        if args.expect_manifest_sha256 is not None:
            signing.verify_digest(args.manifest, args.expect_manifest_sha256)
        if args.allowed_signers is not None:
            signer = signing.verify(args.manifest, args.allowed_signers, args.signer)
        elif args.signer is not None:
            raise provenance.IntegrityError("--signer needs --allowed-signers")
        manifest = provenance.verify_manifest(
            args.manifest,
            allow_extra_files=args.allow_extra_files,
            host_trace=args.host_trace,
            expected_identities=args.expect_identities,
        )
    except provenance.IntegrityError as exc:
        raise SystemExit(str(exc)) from exc
    outcomes = manifest["outcomes"]
    scope = "listed artifact integrity only" if args.allow_extra_files else "artifact integrity and file inventory"
    print(
        f"verified: {outcomes['kept']} kept, {outcomes['dropped']} dropped, "
        f"{outcomes['failures']} failures ({scope})"
    )
    if manifest["schema"] == provenance.SCHEMA_V1:
        print("attempts: not recorded by schema v1; planned attempts without a kept output or event are not accounted for")
    else:
        planned = manifest["attempts"]
        trace = "; host trace agrees" if args.host_trace else ""
        print(
            f"attempts: {planned['planned']} planned, each with one outcome: "
            f"{planned['kept']} kept, {planned['dropped']} dropped, {planned['failed']} failed, "
            f"{planned['not_attempted']} not attempted{trace}"
        )
        checks = manifest["identity_checks"]
        compared = ", ".join(sorted({item["subject"] for item in checks["comparisons"]})) or "nothing"
        against = ("expected identities given now" if args.expect_identities
                   else "expected identities given at render time" if checks["expected"]
                   else "no expected identities; host-reported values are otherwise unchecked")
        print(f"identities: compared {compared} ({against})")
    if signer:
        print(f"signature: valid, signed by {signer} according to {args.allowed_signers}")
    elif signing.signature_path(args.manifest).is_file():
        print("signature: present but not checked; pass --allowed-signers to check it")
    else:
        print("signature: none")
    if args.expect_manifest_sha256 is not None:
        print("manifest digest: equals the expected SHA-256")


def cmd_export(args: argparse.Namespace) -> None:
    if args.chunk_bytes is not None and not args.chunks:
        raise SystemExit("--chunk-bytes requires --chunks")
    if not args.ro_crate and not args.prov and not args.chunks:
        raise SystemExit("choose --ro-crate DIR, --prov FILE, or --chunks DIR")
    try:
        if args.chunks:
            size = chunks.DEFAULT_CHUNK_BYTES if args.chunk_bytes is None else args.chunk_bytes
            print(f"wrote chunked tar dataset: {chunks.write_chunks(args.manifest, args.chunks, size)}")
        if args.ro_crate:
            print(f"wrote RO-Crate 1.1: {interop.write_ro_crate(args.manifest, args.ro_crate, license=args.license)}")
        if args.prov:
            print(f"wrote W3C PROV-JSON: {interop.write_prov(args.manifest, args.prov)}")
    except (provenance.IntegrityError, KeyError, TypeError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


def cmd_identify(args: argparse.Namespace) -> None:
    try:
        print(f"{identity.path_digest(args.path)}  {identity.PATH_DIGEST}  {args.path}")
    except provenance.IntegrityError as exc:
        raise SystemExit(str(exc)) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vst-bench-ml")
    sub = parser.add_subparsers(dest="command", required=True)
    render = sub.add_parser("render", help="render a deterministic sampling plan")
    render.add_argument("--plugin", required=True)
    render.add_argument("--param-manifest", required=True)
    render.add_argument("--out", required=True)
    render.add_argument("--n", type=int, default=100)
    render.add_argument("--port", type=int, default=8765)
    render.add_argument("--signals", default="sus_c3")
    render.add_argument("--signal-mode", choices=("all", "cycle"), default="all")
    render.add_argument("--seconds", type=float, default=2.0)
    render.add_argument("--sr", type=int, default=44100)
    render.add_argument("--target-lufs", type=float, default=-14.0)
    render.add_argument("--seed-label", default="run")
    render.add_argument("--exclude-groups", default="")
    render.add_argument("--keep-bad", action="store_true")
    render.add_argument("--expect-identities",
                        help="JSON file of independently obtained host/plugin identities; refuse to render on mismatch")
    render.add_argument("--host-executable",
                        help="path of the host executable you started; its hash must equal the host's own report")
    render.set_defaults(func=cmd_render)

    verify = sub.add_parser(
        "verify", help="verify stored manifest and artifact integrity",
        description="Check stored artifacts without comparing this machine's installed dependency versions.",
    )
    verify.add_argument("--manifest", required=True)
    verify.add_argument("--allow-extra-files", action="store_true",
                        help="check listed artifacts only; skip directory inventory and link checks")
    verify.add_argument("--host-trace",
                        help="host-written attempt trace kept outside the dataset; compare it with the attempt ledger")
    verify.add_argument("--expect-identities",
                        help="JSON file of independently obtained host/plugin identities to compare with the manifest")
    verify.set_defaults(func=cmd_verify)

    verify.add_argument("--allowed-signers",
                        help="OpenSSH allowed-signers file obtained apart from the dataset; require a valid manifest signature")
    verify.add_argument("--signer", help="require this identity from the allowed-signers file")
    verify.add_argument("--expect-manifest-sha256",
                        help="SHA-256 of the manifest file recorded outside the dataset")

    sign = sub.add_parser(
        "sign", help="sign a verified manifest with an SSH key",
        description="Write MANIFEST.sig, an OpenSSH signature of the manifest file.",
    )
    sign.add_argument("--manifest", required=True)
    sign.add_argument("--key", required=True, help="SSH private key file (for example an Ed25519 key)")
    sign.set_defaults(func=cmd_sign)

    exporter = sub.add_parser(
        "export", help="export provenance or a chunked dataset",
        description="Export a verified dataset as split tar, RO-Crate or W3C PROV.",
    )
    exporter.add_argument("--manifest", required=True)
    exporter.add_argument("--ro-crate", help="new directory: the dataset copied under dataset/ plus ro-crate-metadata.json")
    exporter.add_argument("--prov", help="new file for a W3C PROV-JSON document")
    exporter.add_argument("--chunks", help="new directory for ordered tar parts and SHA256SUMS")
    exporter.add_argument("--chunk-bytes", type=int, help="maximum bytes per tar part (default: 64 MiB)")
    exporter.add_argument("--license", help="licence URL for the crate; if omitted the crate says none is stated")
    exporter.set_defaults(func=cmd_export)

    identify = sub.add_parser(
        "identify", help="print the digest of a plugin file or bundle",
        description="Print the package's digest of a plugin path, for an expected-identities file.",
    )
    identify.add_argument("path")
    identify.set_defaults(func=cmd_identify)
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
