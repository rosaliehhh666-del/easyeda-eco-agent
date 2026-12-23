# AD131M04 · add TP1 to 3.3V_A

Structural real-board case: add one test point (library device `5010`,
footprint `TESTPOINT-TH_BD3.2`) to the analog supply rail. Existing components
and nets must remain unchanged. The case uses the shared AD131M04 intent and
regression definitions from `cases/real-ad131m04/`.

The original `.eprj3` is not included. Supply a local, authorized copy; every
run edits a disposable temporary copy and stores results only under `--out`.

## Offline spec replay

```powershell
python cases\real-ad131m04-tp1\run.py `
  --planner spec `
  --project .eir_tmp\real-boards\AD131M04 `
  --out .eir_tmp\real-ad131m04-tp1-spec
```

## Real-model end-to-end

Set the provider key in the process environment (`EIR_DEEPSEEK_API_KEY` for
DeepSeek or `EIR_GLM_API_KEY` for GLM), then run:

```powershell
python cases\real-ad131m04-tp1\run.py `
  --planner llm --provider deepseek --model deepseek-v4-pro `
  --project .eir_tmp\real-boards\AD131M04 `
  --out .eir_tmp\real-ad131m04-tp1-llm
```

The model plan is checked against `expected_changes.yaml` before `apply`.
Invalid plans receive bounded diagnostic feedback (three attempts maximum).
The executor then runs `apply` and `verify --trace` on the temporary project.

## Evidence and scope

The initial offline probe recorded `tx=COMMITTED`, `verify=PASS`, intent
11/11, regression 5/5, global 4/4, protected PASS, diff PASS, and trace 3/3.
The component uses one pad on `3.3V_A`; the existing 50 schematic components
are preserved. This case covers schematic ECO only. Do **not** run
`PCB_Document.importChanges` as part of this case: the separate time-boxed PCB
probe found that it clears 32 PCB-only GND pad assignments on mounting holes
J1-J4. See [docs/16](../../docs/16-PCB-ECO探测报告.md).

Recorded live run: DeepSeek `deepseek-chat`, no `spec.json`, first-round plan
accepted, `tx=COMMITTED`, all six verify sections PASS, intent 11/11,
regression 5/5, and protected 8/8. The independent after-snapshot confirmed
manufacturer part `5010`, supplier part `C9900013362`, and `TP1.1` on
`3.3V_A`. Local evidence is under
`.eir_tmp/real-ad131m04-tp1-llm-final-v3/`.
