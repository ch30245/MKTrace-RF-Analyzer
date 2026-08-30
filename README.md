# MKTrace RF Analyzer Workspace

MKTrace is a Windows desktop application for acquiring, validating, comparing,
and annotating network-analyzer traces without relying on the instrument's
front-panel workflow. The repository also contains a simulator-only MKCal
calibration workflow that demonstrates safety gates, audit history, verification,
and versioned CalSet storage.

This public portfolio snapshot contains source code, automated tests, and
synthetic fixtures only. Hardware session records, real measurement captures,
local settings, credentials, and company/customer data are intentionally absent.

## Engineering highlights

- Strict Touchstone 1.x parsing for RI, MA, and DB data with 1-, 2-, and 4-port
  ordering validation.
- Atomic same-path trace reload that preserves the last valid capture when a new
  payload is malformed or truncated.
- Vendor-aware analyzer transport with bounded cancellation, query-back state
  restoration, and persistent failure reporting.
- Keysight measurement setup that adds only missing S-parameters and rejects
  incomplete `.s2p` or `.s4p` captures before sweeping or saving.
- Split plotting views with magnitude, phase, Smith chart, and group delay.
- Persistent Latest, Golden Sample, and Active trace roles with stable path-based
  identity and display aliases.
- Numeric X/Y ranges, locked per-view Y limits, subplot layout persistence, and
  synchronized pan/zoom state.
- Multiple independent markers: New Marker, Move Selected, Delete Selected,
  Peak, Min, Next Peak, delta, and drag behavior.
- Simulator-only MKCal workflows for E-Cal, SOLT/Unknown Thru, TRL, LRM,
  verification gating, rollback, and versioned CalSets.

## Architecture

| Area | Main module |
| --- | --- |
| Desktop UI and plotting | `app.py` |
| Analyzer transport and restoration | `pna.py` |
| Touchstone and CSV parsing | `touchstone.py` |
| Persistent plot/marker state | `plotting_state.py` |
| Calibration models and workflow | `mkcal/` |
| Fake/synthetic regression coverage | `tests/` |

## Quick start

Requirements: Python 3.11+ with `numpy` and `matplotlib`; Tk must be available.

```powershell
python -m pip install -r requirements.txt
python app.py
```

## Tests

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s tests
```

The complete safe suite passed **149 tests** before publication. It covers
Touchstone ordering and validation, analyzer fakes, shutdown/restoration races,
trace roles, aliases, numeric axes, persistent subplot state, multi-marker UI,
and the MKCal simulator workflow.

## Hardware and calibration scope

The analyzer integration was developed with fail-closed state handling and was
validated on a Keysight PNA-family analyzer without publishing its endpoint,
serial number, or captured data. Automated tests do not contact real hardware.

MKCal intentionally does not invent an unverified correction solver. Hardware
E-Cal control and production calibration require separate vendor-specific
validation and review.

## Codex

Open this repository as a folder in Codex and start with
[`CODEX_START_HERE.md`](CODEX_START_HERE.md). Repository-specific safety and
verification rules are in [`AGENTS.md`](AGENTS.md).
