# Headless UI module testing

The Atlas UI package supports importing and testing its non-rendering logic without installing Streamlit. Four modules use `atlas.ui._streamlit_compat.st` as an optional presentation boundary:

- `paper_trading_panel`: safety gate and paper-entry eligibility logic.
- `neural_scene`: specialist scene payload generation; rendering still requires Streamlit.
- `theme`: CSS generation; injection still requires Streamlit.
- `validation_panel`: cache-key and validation logic; report rendering still requires Streamlit.

The compatibility boundary does not emulate widgets. If a real render/injection function is called without Streamlit, it raises a clear `RuntimeError`. Tests of render functions must explicitly mock the Streamlit methods they exercise.

## Verification without Streamlit

Run from the AtlasTrading module root:

```powershell
$env:PYTHONPATH = (Get-Location).Path
python -c "import importlib.util; assert importlib.util.find_spec('streamlit') is None; from atlas.ui.paper_trading_panel import paper_entry_gate; from atlas.ui.neural_scene import build_neural_scene_payload; from atlas.ui.theme import build_theme_css; from atlas.ui.validation_panel import validation_cache_key; print('headless imports PASS')"
python -m pytest -q
```

Latest environment verification: Streamlit absent; all six formerly blocked UI test modules collected and passed; AtlasTrading full suite: **937 passed**.
