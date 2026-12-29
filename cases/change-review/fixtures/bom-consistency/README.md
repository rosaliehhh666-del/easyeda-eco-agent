# Desensitized Schematic–BOM Consistency Fixture Pack

All files in this directory are **100% synthetic** and contain no real board data, project files, or proprietary part designs.

It demonstrates 5 deterministic cases in a single offline run (zero API Key, zero EasyEDA Pro):

1. **Value vs MPN mismatch (negative)**: `R_LOAD` shows `10kΩ` in the schematic snapshot while BOM / `MPN-SYN-R1K` specifies `1kΩ` → flagged as `needs_review`.
2. **Footprint mapping error (negative)**: `U_REG` shows `SOT-223` in the schematic snapshot while BOM lists `SOIC-8` → flagged as `needs_review`.
3. **Unit & footprint normalization (positive)**:
   - `C_DEC`: `100nF` ↔ `0.1uF` (`value_normalized`), `0603` ↔ `C0603` (`normalized`)
   - `R_PU`: `4.7K` ↔ `4.7kΩ` (`value_normalized`), `0603` ↔ `R0603` (`normalized`)
4. **Approved intentional exception**: `R_OPT` (`DNP~120R` vs `120Ω`) carries an explicit `exceptions` entry with `reason`, `confirmed_by`, and `source` → recorded as `approved_exception` instead of blocking.
5. **Clean control**: `R_CTRL` matches on value, MPN, supplier part, and normalized footprint (`pass`).

Run offline:

```powershell
python cases/change-review/run.py `
  --before cases/change-review/fixtures/bom-consistency/snapshot.json `
  --after cases/change-review/fixtures/bom-consistency/snapshot.json `
  --expected cases/change-review/fixtures/bom-consistency/expected.yaml `
  --bom cases/change-review/fixtures/bom-consistency/bom.csv `
  --out .eir_tmp/bom-consistency-pack
```

Expected exit code is `1` (because the two unconfirmed negative cases `R_LOAD` and `U_REG` remain flagged `needs_review`).
