# Read-only ECO review prototype

This experimental runner compares a baseline and candidate `snapshot/v1` against an explicit component-field change list. It can also compare the candidate snapshot's value, manufacturer part, supplier part, and footprint fields with an external BOM.

**Workflow limitation:** callers must explicitly supply both snapshots, and BOM checking requires a separately supplied BOM file. The prototype does not capture a baseline at a mandatory release/production gate or read BOM data directly from the live project. It tests comparison logic only; it does not satisfy the proposed zero-manual-input or baseline-discipline product gates.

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

The omitted cross-page parameter should return exit code `1` and identify `C_SENSOR` as an expected change that is missing:

```powershell
python cases/change-review/run.py `
  --before cases/change-review/fixtures/before.json `
  --after cases/change-review/fixtures/missed-cross-page.json `
  --expected cases/change-review/fixtures/expected_changes.yaml `
  --bom cases/change-review/fixtures/missed-cross-page-bom.csv `
  --out .eir_tmp/change-review/missed-cross-page
```

To isolate a stale BOM part-number mismatch, use `complete.json` with `stale-bom.csv`; the expected result is `FAIL` on `U_SENSOR.manufacturerPart`.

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

The runner only reads its inputs and writes `report.json` and `report.md` beneath `--out`. It rejects an output directory inside an input directory. Input SHA-256 digests are recorded in the JSON report.

The current prototype checks `diff_snapshots`' component signature fields (`device`, `symbol`, `footprint`, `value`, manufacturer/supplier part, and `pinNumbers`), declared component additions/removals, exact expected net endpoint changes (and labels when provided), and optional snapshot-to-BOM consistency. It does not compare placement coordinates/rotation, judge electrical equivalence, validate manufacturer suitability, or approve an ECO. A matching BOM only means the supplied BOM agrees with the candidate snapshot on the selected fields.

`tests/test_change_review.py` exercises a matching case, the cross-page omission, a stale BOM part number, and an undeclared component-property change. Existing AD131M04, POWER, and TP1 case reports remain separate evidence; the prototype does not treat their previous verification result as an independent user study.
