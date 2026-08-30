# MKTrace plotting-state contract

## Persistence and schema

`settings.json` contains schema-v3 `plotting_state`. Each numbered View owns its
S-parameters, chart type, X/Y mode and canonical endpoints, marker state, and
subplot layout (`left`, `right`, `bottom`, `top`, `wspace`, `hspace`). Redraw,
reload, split rebuild, and restart reapply that state to the actual Figure.

Every persistent UI action follows one transaction: copy the live state, mutate
and validate the candidate, write a temporary sibling, atomically replace the
settings file, then commit and redraw. A write or replace failure keeps the old
settings, widgets, axes, layout, roles, and Figure. Invalid legacy layout data
falls back only that layout; valid axes and markers in the same View survive.

## Work folder and trace roles

- **Latest** is always the newest valid direct child of the active work folder
  by `st_mtime_ns`; it cannot be assigned manually.
- **Golden Sample** is the one operator-pinned valid direct child of that folder.
  A new pin replaces it. Internally, compatibility remains `reference_path` and
  marker role `Reference`.
- **Active** is the manipulation target. `Active follows Latest` controls whether
  it tracks Latest.

Before a work folder is selected, a stored Golden Sample is identity-only: it is
not loaded, rendered, badged, or marker-eligible. Selecting its exact folder
restores it. Selecting another folder atomically clears it; MKTrace deliberately
keeps no folder-to-Golden registry. Folder changes clear loaded rows, and only
direct children of the current folder may render, supply parameters or markers,
or compete for Latest.

Resolved path remains identity. The Tree presents an alias first and the source
filename in a separate column; legends show `Alias (filename)` when aliased.
Diagnostics retain the full path, duplicate-alias warnings identify every
conflicting path, and source files are never renamed or rewritten.

## Layout, axes, markers, and export

The native Subplot configuration tool persists each View's margins and spacing.
`Reset Plot Layout` restores application defaults; `Reset Axes` is independent.
X supports Start/Stop or Center/Span with Hz, kHz, MHz, and GHz. Y supports
Min/Max or Center/Span. Auto Scale clears canonical endpoints but preserves the
selected numeric mode. Locked Y survives redraw, reload, role changes, split
rebuild, and restart; unlocked manual Y remains a one-shot range.

`Plot Settings / Markers` exposes explicit New Marker, Move Selected, Delete Selected,
drag, Peak, Min,
Next Peak, and delta behavior. Marker UI target `Golden Sample` serializes as the
internal role `Reference`. Markers use the first selected S-parameter and remain
unavailable on Smith Chart; missing or invalid targets report stale state.

The native Save tool writes the current Figure. Supported PNG, SVG, and PDF
outputs are verified by their real file signatures. Cancel is a no-op; a save
error reports the destination without changing plotting state or trace data.
