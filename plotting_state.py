from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math
import os
import re
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 3
FREQUENCY_UNITS = {"Hz": 1.0, "kHz": 1e3, "MHz": 1e6, "GHz": 1e9}
CHART_TYPES = {"Magnitude", "Phase", "Smith Chart", "Group Delay"}
X_AXIS_MODES = {"start_stop", "center_span"}
Y_AXIS_MODES = {"min_max", "center_span"}


class PlotStateError(ValueError):
    pass


def trace_identity(path: Path | str) -> str:
    """Stable local identity; aliases are deliberately excluded."""
    return os.path.normcase(str(Path(path).expanduser().resolve(strict=False)))


def finite_number(value: str | float | int, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise PlotStateError(f"{label} must be numeric.") from exc
    if not math.isfinite(number):
        raise PlotStateError(f"{label} must be finite.")
    return number


def frequency_to_hz(value: str | float, unit: str, label: str = "Frequency") -> float:
    if unit not in FREQUENCY_UNITS:
        raise PlotStateError(f"Unsupported frequency unit: {unit}")
    return finite_number(value, label) * FREQUENCY_UNITS[unit]


@dataclass
class LayoutState:
    left: float = 0.125
    right: float = 0.9
    bottom: float = 0.11
    top: float = 0.88
    wspace: float = 0.2
    hspace: float = 0.2

    def validate(self) -> None:
        values = {
            name: finite_number(getattr(self, name), f"Plot layout {name}")
            for name in self.__dataclass_fields__
        }
        if not 0 <= values["left"] < values["right"] <= 1:
            raise PlotStateError("Plot layout requires 0 <= left < right <= 1.")
        if not 0 <= values["bottom"] < values["top"] <= 1:
            raise PlotStateError("Plot layout requires 0 <= bottom < top <= 1.")
        if not 0 <= values["wspace"] <= 1 or not 0 <= values["hspace"] <= 1:
            raise PlotStateError("Plot layout spacing must stay within 0 and 1.")

    def as_adjust_kwargs(self) -> dict[str, float]:
        self.validate()
        return {name: float(getattr(self, name)) for name in self.__dataclass_fields__}


@dataclass
class AxisState:
    x_auto: bool = True
    x_start_hz: float | None = None
    x_stop_hz: float | None = None
    x_unit: str = "GHz"
    x_mode: str = "start_stop"
    y_auto: bool = True
    y_locked: bool = False
    y_min: float | None = None
    y_max: float | None = None
    y_mode: str = "min_max"

    def validate(self) -> None:
        if self.x_unit not in FREQUENCY_UNITS:
            raise PlotStateError(f"Unsupported frequency unit: {self.x_unit}")
        if self.x_mode not in X_AXIS_MODES:
            raise PlotStateError(f"Unsupported X-axis mode: {self.x_mode}")
        if self.y_mode not in Y_AXIS_MODES:
            raise PlotStateError(f"Unsupported Y-axis mode: {self.y_mode}")
        if (self.x_start_hz is None) != (self.x_stop_hz is None):
            raise PlotStateError("Stored X range requires both Start and Stop.")
        if self.x_start_hz is not None and self.x_stop_hz is not None:
            start = finite_number(self.x_start_hz, "Stored X Start")
            stop = finite_number(self.x_stop_hz, "Stored X Stop")
            if start >= stop:
                raise PlotStateError("Stored X Start must be less than X Stop.")
        if (self.y_min is None) != (self.y_max is None):
            raise PlotStateError("Stored Y range requires both Min and Max.")
        if self.y_min is not None and self.y_max is not None:
            low = finite_number(self.y_min, "Stored Y Min")
            high = finite_number(self.y_max, "Stored Y Max")
            if low >= high:
                raise PlotStateError("Stored Y Min must be less than Y Max.")

    def set_x(self, start: str | float, stop: str | float, unit: str, domain: tuple[float, float]) -> None:
        start_hz = frequency_to_hz(start, unit, "X Start")
        stop_hz = frequency_to_hz(stop, unit, "X Stop")
        if start_hz >= stop_hz:
            raise PlotStateError("X Start must be less than X Stop.")
        low, high = domain
        if start_hz < low or stop_hz > high:
            raise PlotStateError(
                f"X range must stay within the trace domain {low:g} Hz to {high:g} Hz."
            )
        self.x_auto = False
        self.x_start_hz, self.x_stop_hz, self.x_unit = start_hz, stop_hz, unit

    def set_center_span(self, center: str | float, span: str | float, unit: str, domain: tuple[float, float]) -> None:
        center_hz = frequency_to_hz(center, unit, "X Center")
        span_hz = frequency_to_hz(span, unit, "X Span")
        if span_hz <= 0:
            raise PlotStateError("X Span must be greater than zero.")
        self.set_x((center_hz - span_hz / 2) / FREQUENCY_UNITS[unit], (center_hz + span_hz / 2) / FREQUENCY_UNITS[unit], unit, domain)

    def set_y(self, minimum: str | float, maximum: str | float, *, locked: bool = True) -> None:
        low = finite_number(minimum, "Y Min")
        high = finite_number(maximum, "Y Max")
        if low >= high:
            raise PlotStateError("Y Min must be less than Y Max.")
        self.y_auto = False
        self.y_locked = locked
        self.y_min, self.y_max = low, high

    def set_y_center_span(self, center: str | float, span: str | float, *, locked: bool = True) -> None:
        center_value = finite_number(center, "Y Center")
        span_value = finite_number(span, "Y Span")
        if span_value <= 0:
            raise PlotStateError("Y Span must be greater than zero.")
        self.set_y(center_value - span_value / 2, center_value + span_value / 2, locked=locked)

    def reset_x(self) -> None:
        self.x_auto, self.x_start_hz, self.x_stop_hz = True, None, None

    def reset_y(self) -> None:
        self.y_auto, self.y_locked, self.y_min, self.y_max = True, False, None, None


@dataclass
class MarkerState:
    marker_id: str
    frequency_hz: float
    target_role: str = "Active"
    reference_marker_id: str | None = None

    def validate(self) -> None:
        if self.target_role not in {"Latest", "Reference", "Active"}:
            raise PlotStateError(f"Unsupported marker target role: {self.target_role}")
        if not math.isfinite(self.frequency_hz):
            raise PlotStateError("Marker frequency must be finite.")


@dataclass
class PanelState:
    panel_id: int
    parameters: list[str] = field(default_factory=list)
    chart_type: str = "Magnitude"
    axes: AxisState = field(default_factory=AxisState)
    layout: LayoutState = field(default_factory=LayoutState)
    markers: list[MarkerState] = field(default_factory=list)
    selected_marker_id: str | None = None

    def validate(self) -> None:
        if self.panel_id < 1:
            raise PlotStateError("Subplot target must be a positive number.")
        if self.chart_type not in CHART_TYPES:
            raise PlotStateError(f"Unsupported chart type: {self.chart_type}")
        if len(set(self.parameters)) != len(self.parameters):
            raise PlotStateError("Duplicate subplot parameters are not allowed.")
        if any(re.fullmatch(r"S[1-9][1-9]", parameter) is None for parameter in self.parameters):
            raise PlotStateError("Subplot parameters must use Snn notation.")
        self.axes.validate()
        self.layout.validate()
        ids = [marker.marker_id for marker in self.markers]
        if len(ids) != len(set(ids)):
            raise PlotStateError("Duplicate marker IDs are not allowed.")
        for marker in self.markers:
            marker.validate()
            if marker.reference_marker_id == marker.marker_id:
                raise PlotStateError("A marker cannot use itself as its delta reference.")
            if marker.reference_marker_id is not None and marker.reference_marker_id not in ids:
                raise PlotStateError(f"Marker delta reference is missing: {marker.reference_marker_id}")

    def add_marker(self, frequency_hz: float, target_role: str = "Active") -> MarkerState:
        number = 1
        used = {marker.marker_id for marker in self.markers}
        while f"M{number}" in used:
            number += 1
        marker = MarkerState(f"M{number}", finite_number(frequency_hz, "Marker frequency"), target_role)
        marker.validate()
        self.markers.append(marker)
        self.selected_marker_id = marker.marker_id
        return marker

    def delete_marker(self, marker_id: str) -> None:
        before = len(self.markers)
        self.markers = [marker for marker in self.markers if marker.marker_id != marker_id]
        if len(self.markers) == before:
            raise PlotStateError(f"Marker not found: {marker_id}")
        for marker in self.markers:
            if marker.reference_marker_id == marker_id:
                marker.reference_marker_id = None
        self.selected_marker_id = self.markers[0].marker_id if self.markers else None


@dataclass
class PlottingState:
    schema_version: int = SCHEMA_VERSION
    split_count: int = 2
    auto_latest: bool = True
    reference_path: str | None = None
    active_path: str | None = None
    aliases: dict[str, str] = field(default_factory=dict)
    panels: dict[int, PanelState] = field(default_factory=dict)

    @classmethod
    def from_settings(cls, settings: dict[str, Any]) -> "PlottingState":
        raw = settings.get("plotting_state")
        if not isinstance(raw, dict):
            return cls()
        try:
            split_count = max(1, min(6, int(raw.get("split_count", 2))))
        except (TypeError, ValueError):
            split_count = 2
        raw_aliases = raw.get("aliases", {})
        if not isinstance(raw_aliases, dict):
            raw_aliases = {}
        state = cls(
            schema_version=SCHEMA_VERSION,
            split_count=split_count,
            auto_latest=bool(raw.get("auto_latest", True)),
            reference_path=_optional_identity(raw.get("reference_path")),
            active_path=_optional_identity(raw.get("active_path")),
            aliases={trace_identity(key): str(value).strip() for key, value in raw_aliases.items() if str(value).strip()},
        )
        raw_panels = raw.get("panels", {})
        if isinstance(raw_panels, list):
            raw_panels = {str(item.get("panel_id")): item for item in raw_panels if isinstance(item, dict)}
        if isinstance(raw_panels, dict):
            for key, value in raw_panels.items():
                if not isinstance(value, dict):
                    continue
                try:
                    panel_id = int(key)
                    axes_raw = value.get("axes", {}) if isinstance(value.get("axes", {}), dict) else {}
                    axes = AxisState(**{name: axes_raw[name] for name in AxisState.__dataclass_fields__ if name in axes_raw})
                    # Schema v1 persisted an unlocked manual range as if it were
                    # fixed. In v2, unlocked manual Y is deliberately one-shot.
                    if not axes.y_auto and not axes.y_locked:
                        axes.reset_y()
                    layout_raw = value.get("layout", {}) if isinstance(value.get("layout", {}), dict) else {}
                    try:
                        layout = LayoutState(
                            **{name: layout_raw[name] for name in LayoutState.__dataclass_fields__ if name in layout_raw}
                        )
                        layout.validate()
                    except (TypeError, ValueError, PlotStateError):
                        layout = LayoutState()
                    markers = []
                    for marker_raw in value.get("markers", []):
                        if isinstance(marker_raw, dict):
                            markers.append(MarkerState(**{name: marker_raw[name] for name in MarkerState.__dataclass_fields__ if name in marker_raw}))
                    panel = PanelState(
                        panel_id=panel_id,
                        parameters=[str(item) for item in value.get("parameters", [])],
                        chart_type=str(value.get("chart_type", "Magnitude")),
                        axes=axes,
                        layout=layout,
                        markers=markers,
                        selected_marker_id=value.get("selected_marker_id"),
                    )
                    panel.validate()
                    state.panels[panel_id] = panel
                except (TypeError, ValueError, PlotStateError):
                    continue
        return state

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return {
            "schema_version": SCHEMA_VERSION,
            "split_count": self.split_count,
            "auto_latest": self.auto_latest,
            "reference_path": self.reference_path,
            "active_path": self.active_path,
            "aliases": dict(self.aliases),
            "panels": {str(key): asdict(value) for key, value in sorted(self.panels.items())},
        }

    def validate(self) -> None:
        if self.split_count < 1 or self.split_count > 6:
            raise PlotStateError("Split view count must be from 1 to 6.")
        targets = [panel.panel_id for panel in self.panels.values()]
        if len(targets) != len(set(targets)):
            raise PlotStateError("Duplicate subplot targets are not allowed.")
        for key, panel in self.panels.items():
            if key != panel.panel_id:
                raise PlotStateError(f"Subplot state key {key} does not match target {panel.panel_id}.")
            panel.validate()

    def panel(self, panel_id: int, default_parameter: str = "S11") -> PanelState:
        if panel_id < 1 or panel_id > 6:
            raise PlotStateError("Subplot target must be from 1 to 6.")
        if panel_id not in self.panels:
            self.panels[panel_id] = PanelState(panel_id, [default_parameter])
        return self.panels[panel_id]

    def set_alias(self, path: Path | str, alias: str) -> bool:
        identity = trace_identity(path)
        cleaned = alias.strip()
        if not cleaned:
            self.aliases.pop(identity, None)
            return False
        duplicate = any(value.casefold() == cleaned.casefold() and key != identity for key, value in self.aliases.items())
        self.aliases[identity] = cleaned
        return duplicate

    def alias_for(self, path: Path | str) -> str | None:
        return self.aliases.get(trace_identity(path))

    def display_name(self, path: Path | str) -> str:
        source = Path(path).expanduser().resolve(strict=False)
        alias = self.alias_for(source)
        source_detail = f"{source.name} — {source.parent}"
        return f"{alias} ({source_detail})" if alias else source_detail

    def primary_name(self, path: Path | str) -> str:
        source = Path(path).expanduser().resolve(strict=False)
        return self.alias_for(source) or source.name

    def source_name(self, path: Path | str) -> str:
        return Path(path).expanduser().resolve(strict=False).name

    def source_path(self, path: Path | str) -> str:
        return trace_identity(path)

    def legend_name(self, path: Path | str) -> str:
        source = Path(path).expanduser().resolve(strict=False)
        alias = self.alias_for(source)
        return f"{alias} ({source.name})" if alias else source.name

    def alias_conflicts(self, path: Path | str, alias: str) -> list[str]:
        identity = trace_identity(path)
        cleaned = alias.strip().casefold()
        if not cleaned:
            return []
        conflicts = [
            key for key, value in self.aliases.items()
            if value.casefold() == cleaned and key != identity
        ]
        return sorted(conflicts)

    def pin_reference(self, path: Path | str) -> None:
        self.reference_path = trace_identity(path)

    def set_active(self, path: Path | str | None) -> None:
        self.active_path = None if path is None else trace_identity(path)


def _optional_identity(value: object) -> str | None:
    if value is None or not str(value).strip():
        return None
    return trace_identity(str(value))
