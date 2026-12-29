# Read-only ECO review prototype

This experimental runner compares a baseline and candidate `snapshot/v1` (or live local `.eprj3` project folders) against an explicit component-field change list, optional BOM, and optional cross-instance consistency rules.

**Workflow limitation:** callers must still explicitly supply the baseline (`--before` snapshot or `--before-project` copy) and candidate (`--after` or `--after-project`). The live `.eprj3` + `--auto-bom` mode removes the separate manual BOM export step, but this prototype does not hook into a mandatory EDA release/production gate, is not a formal `eir review` command, and is not a market-validated product.

All fixture data in `fixtures/` is synthetic. It illustrates a cross-page LDO/soft-start-parameter omission and a stale BOM part number; it does not reproduce or independently verify P1's original project.

## Run the synthetic cases

Successful review:

```powershell
python cases/change-review/run.py `
  --before cases/change-review/fixtures/before.json `
  --after cases/change-review/fixtures/complete.json `
  --expected cases/change-review/fixtures/expected_changes.yaml `
  --bom cases/change-review/fixtures/complete-bom.csv `
  --out .eir_tmp/change-review/complete
```

With explicit cross-instance consistency rules (`same_field_across_refs` and `part_match_requires_fields`):

```powershell
python cases/change-review/run.py `
  --before cases/change-review/fixtures/before.json `
  --after cases/change-review/fixtures/complete.json `
  --expected cases/change-review/fixtures/expected_changes_with_consistency.yaml `
  --bom cases/change-review/fixtures/complete-bom.csv `
  --out .eir_tmp/change-review/complete-consistency
```

The omitted cross-page parameter should return exit code `1` and identify `C_SENSOR` both as a missing expected change and as a consistency-rule violation:

```powershell
python cases/change-review/run.py `
  --before cases/change-review/fixtures/before.json `
  --after cases/change-review/fixtures/missed-cross-page.json `
  --expected cases/change-review/fixtures/expected_changes_with_consistency.yaml `
  --bom cases/change-review/fixtures/missed-cross-page-bom.csv `
  --out .eir_tmp/change-review/missed-cross-page
```

To isolate a stale BOM part-number mismatch, use `complete.json` with `stale-bom.csv` and `expected_changes.yaml`; the expected result is `FAIL` on `U_SENSOR.manufacturerPart`.

## Live `.eprj3` project + automatic in-project BOM mode

When running with 嘉立创 EDA 专业版 available locally, callers can pass local `.eprj3` project folders (or `.eprj3` index files) directly and let the runner pull the BOM via `sch_ManufactureData.getBomFile('csv')`:

```powershell
python cases/change-review/run.py `
  --before-project <baseline-copy> `
  --after-project <candidate-copy> `
  --auto-bom `
  --expected <expected.yaml> `
  --out .eir_tmp/change-review/live
```

- `--before` and `--before-project` are mutually exclusive (exactly one required).
- `--after` and `--after-project` are mutually exclusive (exactly one required).
- `--bom` and `--auto-bom` are mutually exclusive; `--auto-bom` requires `--after-project`.
- `--exe <path>` optionally forwards a custom `lceda-pro` executable path.
- Before and after every live snapshot/BOM read, the runner computes the project directory `raw_hash` and fails with exit code `2` if any file changed during the read (`zero_write_verified: true` on success).
- Live captures are saved to `--out` as `before.snapshot.json`, `after.snapshot.json`, and `bom.csv`, and their SHA-256 digests are recorded in the report.
- **Observed EasyEDA live BOM quirk (`footprint`):** in real EasyEDA Pro snapshots, `component.footprintName` holds a short display label (e.g. `0603`, `SMD`, `插件`, `-`, `SOT-223`) while `sch_ManufactureData.getBomFile('csv')` exports the full library package name (e.g. `R0603`, `BUZ-SMD_4P-L8.5-W8.5-TL`, `USB-SMD_KH-TYPE-C-2P`, `CONN-SMD_5019`, `SOT-223-3_L6.5-W3.4-P2.30-LS7.0-BR`). Because `src/eir/snapshot.py` is frozen, live `--auto-bom` checks reliably compare `bom_fields: [value, manufacturerPart, supplierPart]` (16/16 matched on `cases/_baseline/board`), while checking `footprint` in exact mode reports format mismatches.
- **Optional conservative footprint normalization:** pass `--normalize-footprint` (or set `bom_footprint_mode: normalized` in `expected_changes.yaml`) to allow deterministic EasyEDA short-label matching (`0603` → `R0603`/`C0603`, `SOT-223` → `SOT-223-3_...`) while transparently logging every normalized match in `bom_review.normalized_matches`. Generic placeholders (`-`, `SMD`, `插件`) never auto-match unless explicitly mapped via `--footprint-aliases <file>` or `bom_footprint_aliases` in YAML.

## Consistency rules (`consistency_rules`)

Optional top-level list in `expected_changes.yaml` (omitting it yields `consistency_review.state: "SKIP"`):

- `same_field_across_refs`: asserts `refs` (≥2 unique refs) all exist in `after` and share the same value for each field in `fields`.
- `part_match_requires_fields`: when any ref in `when_ref` / `when_any_ref` matches `when_field == when_value`, asserts each `require` entry (`ref`, `field`, and either `equals` or non-empty `allowed`) holds in `after`; otherwise the rule evaluates to `SKIP`.

## Review saved TP1 snapshots

When the previously generated local TP1 artifacts exist, review them without rerunning the write-capable case:

```powershell
python cases/change-review/run.py `
  --before .eir_tmp/real-ad131m04-tp1-llm-final-v3/before.json `
  --after .eir_tmp/real-ad131m04-tp1-llm-final-v3/after.json `
  --expected cases/change-review/fixtures/tp1-expected.yaml `
  --out .eir_tmp/change-review/tp1
```

This checks the recorded TP1 addition and the exact endpoint sets of the replaced `3.3V_A` net. It reviews the saved snapshots, not a freshly reopened board; the existing `verify/report.json` remains the source for intent, regression, protected-object, readback, and transaction evidence.

## Output artifacts

The runner only reads its inputs and writes archivable reports beneath `--out` (and rejects `--out` inside or overlapping any input or project directory):

- `report.json` — full structured report including `input_sha256`, `input_sources`, `zero_write_verified`, `project_raw_hashes` (live mode), `timings_ms`, and `consistency_review`.
- `report.md` — concise Markdown summary.
- `report.html` — self-contained printable HTML5 summary (inline CSS, no external assets).
- `diff.csv` — UTF-8-SIG (Excel-friendly) tabular diff covering component changes, additions/removals, net issues, BOM mismatches, and failed consistency rules.
- `before.snapshot.json`, `after.snapshot.json`, `bom.csv` — persisted only when captured from live projects.

The current prototype checks `diff_snapshots`' component signature fields (`device`, `symbol`, `footprint`, `value`, manufacturer/supplier part, and `pinNumbers`), declared component additions/removals, exact expected net endpoint changes (and labels when provided), optional snapshot-to-BOM consistency, and optional explicit consistency rules. It does not compare placement coordinates/rotation, judge electrical equivalence, validate manufacturer suitability, or approve an ECO. A matching BOM only means the BOM agrees with the candidate snapshot on the selected fields.

`tests/test_change_review.py` covers the original 6 snapshot/BOM/net tests plus consistency-rule evaluation (`same_field_across_refs`, `part_match_requires_fields`, invalid rules), mocked live-project + `--auto-bom` CLI artifact generation, flag validation / `--out` guards, and zero-write drift detection. Existing AD131M04, POWER, and TP1 case reports remain separate evidence; the prototype does not treat their previous verification result as an independent user study.
