# RO-Crate and W3C PROV exports

`vst-bench-ml export` projects a verified dataset into two standard provenance
formats. The exports restate the sealed manifest and its ledgers; they add no
facts and are not themselves sealed. The dataset remains the source of truth.

```sh
vst-bench-ml export --manifest output/manifest.json --ro-crate crate --prov prov.json
```

- `--ro-crate DIR` creates a new [RO-Crate 1.1](https://w3id.org/ro/crate/1.1)
  directory: the dataset copied unchanged under `dataset/` (it still passes
  `verify`), and `ro-crate-metadata.json` beside it.
- `--prov FILE` writes a [PROV-JSON](https://www.w3.org/submissions/prov-json/)
  document using PROV-DM terms.
- `--license URL` states the crate's licence. Without it the crate links a notice
  that no licence is stated; rendered audio may fall under the plugin's terms.

Both destinations must not exist yet, and a dataset that fails verification is not
exported.

## Mapping

| Source | RO-Crate 1.1 | PROV |
| --- | --- | --- |
| Manifest, ledgers, each stored output | `File` with `contentSize` and `sha256`, listed in `hasPart` | `data:manifest`, `data:output-<attempt>` entities with `vbm:sha256` |
| The run (start, end, status) | `CreateAction` `#run` | activity `data:run` |
| Each planned attempt and its outcome | `CreateAction` `#attempt-<id>`; status completed, failed or potential; outcome in `description` | entity `data:planned-<id>` (member of the plan) and, if attempted, activity `data:attempt-<id>` |
| Parameter vector | one `PropertyValue` per patch and parameter index, the attempt's `object` | `vbm:parameters` on the planned-attempt entity |
| Kept output | the attempt's `result` | `wasGeneratedBy` the attempt, `wasDerivedFrom` the host audio |
| Audio as received from the host (hash only, not retained) | not represented | entity `data:host-audio-<id>`, `wasAttributedTo` the host |
| Sampling plan digest, parameter-definition digest | `PropertyValue` objects of the run | `prov:Plan` collection; entity `data:parameter-definitions` |
| Package | `SoftwareApplication` `#package` | software agent `data:package`, role `core package` |
| Host and plugin | `SoftwareApplication` `#host`, `#plugin`, described as host-reported | agent `data:host`, entity `data:plugin`, `vbm:identitySource` `host-reported` |
| Identity checks | `PropertyValue` `#identity-checks` | `vbm:identityChecks`, `vbm:packageObservedSha256` on the plugin |

The `vbm:` terms are local attribute names defined by this table. The crate adds
one term to the 1.1 context, `sha256` (`http://schema.org/sha256`).

## What is left unknown

- The person or organization who ran the software is not in the manifest, so the
  crate has no `author` or `publisher` and PROV has no person agent. RO-Crate
  recommends both; a validator reports their absence at the recommended level.
- Host and plugin identities are the host's report unless the identity checks
  compared them; the exports label them and carry the check result.
- A schema v1 dataset has no attempt ledger. Its exports contain kept renders
  only and say so in the run description and on the plan.
- The manifest records when the run completed, not a publication date. The crate's
  required `datePublished` is that completion time.
- Records written by a companion validation workflow outside the core manifest
  (for example its kept-attempt ledger) are not exported.

## Checking an export

The exports were checked with independent tools: `rocrate-validator` (profile
`ro-crate-1.1`, required severity) and `ro-crate-py` for the crate, and the Python
`prov` library (parse PROV-JSON, serialize PROV-N) for PROV. Install them with
`pip install 'vst-bench-ml[interop]'` and run for example:

```sh
rocrate-validator validate -p ro-crate-1.1 -l required crate
python -c "from prov.model import ProvDocument as D; print(D.deserialize('prov.json', format='json').serialize(format='provn'))"
```

## Chunked dataset export

Install the development build used for the example in a separate virtual environment:

```sh
python -m pip install "git+https://github.com/itsuzef/vst-bench-ml-public.git@64331d857b98238edcd2cbf48cfe32c720330512"
```

The development CLI can write a verified core dataset as a single uncompressed POSIX tar stream split into numbered files. Select a part size to fit your transfer or storage limit. The default is 64 MiB (67,108,864 bytes). An individual audio file can span several parts.

```sh
vst-bench-ml export --manifest run/manifest.json --chunks parts --chunk-bytes 16777216
```

The destination must be new and outside the source dataset. The export preserves the original manifest bytes, ledgers, NPZ audio, and any detached manifest signature. Core v1 and v2 datasets use their respective ledger inventories. Each part has a SHA-256 entry in the ordered `SHA256SUMS` file. The writer streams audio and tar data to disk. The initial core verification still reads the manifest and ledger metadata into memory.

To reconstruct the dataset on macOS or Linux, use Bash or Zsh and an empty destination. Download all parts and the checksum file from the same export. Stop if any check fails.

```sh
(
  set -e -o pipefail
  cd parts
  shasum -a 256 -c SHA256SUMS
  mkdir ../restored
  # Some tar readers finish before consuming the final padding.
  while read -r digest part; do cat "$part" || exit 1; done < SHA256SUMS |
    (tar -xf - -C ../restored && cat >/dev/null)
  vst-bench-ml verify --manifest ../restored/manifest.json
)
```

The zero-padded names sort in stream order. To list members as a stream, use `cat parts/part-*.tarpart | tar -tf -`. Each part holds a byte range of the same archive. For a signed dataset, use the usual `verify --allowed-signers` option with an independently obtained signers file after reconstruction. The transport checksums detect damaged parts; the sealed manifest binds the dataset contents.
