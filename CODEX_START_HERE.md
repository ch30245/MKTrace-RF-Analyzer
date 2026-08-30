# Start Here in Codex

This is the sanitized MKTrace/MKCal portfolio snapshot prepared on 2026-08-30.
It intentionally contains no Git history, real measurement captures, hardware
session evidence, user settings, credentials, or customer/company data.

## Important entry points

- `app.py`: MKTrace desktop UI, plotting, trace roles, axes, and markers.
- `pna.py`: network-analyzer transport, capture, restoration, and Keysight
  measurement setup.
- `touchstone.py`: strict Touchstone/CSV parsing.
- `plotting_state.py`: versioned plotting, axes, aliases, roles, and marker state.
- `mkcal/`: simulator-only calibration workflow and versioned CalSet library.
- `tests/`: safe fake/synthetic regression suite.

## Current verified behavior

- Keysight `NA TRACE SETUP` adds only missing S-parameter measurements and
  preserves the existing measurement selection and unrelated analyzer settings.
- Two-port capture fails closed unless S11/S21/S12/S22 are all defined.
- `New Marker` creates M1, M2, M3, and later markers independently.
- `Move Selected` and `Delete Selected` affect only the selected marker.
- Peak, Min, Next Peak, delta, drag, persistence, and stale-reference handling
  remain part of the plotting model.
- The complete safe suite passed 149 tests before this snapshot was published.

## Run

```powershell
python app.py
```

## Test

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s tests
```
