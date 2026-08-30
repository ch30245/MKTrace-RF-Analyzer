from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from datetime import datetime
import json
import os
from pathlib import Path
import math
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from pna import (
    AnalyzerStateRestorationError,
    AnalyzerInfo,
    CaptureResult,
    MeasurementSetupResult,
    NaClient,
    analyzer_vendor,
    capture_file_name,
    discover_analyzers,
    is_supported_analyzer,
)
from theme import Theme, apply_theme, style_axes
from touchstone import TouchstoneData, group_delay_seconds, load_measurement
from ui_components import ConnectionIndicator, MKTraceToolbar, SectionFrame, compact_idn
from mkcal.ui import MKCalPanel
from plotting_state import (
    FREQUENCY_UNITS,
    LayoutState,
    PlotStateError,
    PlottingState,
    finite_number,
    frequency_to_hz,
    trace_identity,
)


SUPPORTED = {".s1p", ".s2p", ".s4p", ".csv"}


class SettingsWriteError(RuntimeError):
    pass


def ui_role_label(role: str) -> str:
    return "Golden Sample" if role == "Reference" else role


def internal_role_label(label: str) -> str:
    return "Reference" if label == "Golden Sample" else label


@dataclass
class Trace:
    data: TouchstoneData
    visible: bool = True
    validation_error: str | None = None


class MeasurementNameDialog(tk.Toplevel):
    def __init__(self, parent: "MKTraceApp", folder: Path, ports: int, initial_name: str = "") -> None:
        super().__init__(parent)
        self.parent = parent
        self.folder = folder
        self.ports = ports
        self.result: str | None = None
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        self.initial_name = initial_name.strip()
        self.name_var = tk.StringVar(value=self.initial_name or f"MKTrace_{timestamp}")
        self.preview_var = tk.StringVar()
        self.validation_var = tk.StringVar()

        self.title("Save Measurement")
        self.configure(background=Theme.SHELL)
        self.resizable(False, False)
        self.transient(parent)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        shell = ttk.Frame(self, style="Shell.TFrame", padding=16)
        shell.pack(fill="both", expand=True)
        ttk.Label(shell, text="MEASUREMENT FILE NAME", style="AppTitle.TLabel").pack(anchor="w")
        ttk.Label(
            shell,
            text="Type a name or paste one. The Touchstone extension is added automatically.",
            style="AppSubTitle.TLabel",
        ).pack(anchor="w", pady=(2, 14))

        body = ttk.Frame(shell, style="Panel.TFrame", padding=12)
        body.pack(fill="x")
        ttk.Label(body, text="FILE NAME", style="ControlLabel.TLabel").pack(anchor="w")
        self.entry = ttk.Entry(body, textvariable=self.name_var, width=58)
        self.entry.pack(fill="x", pady=(4, 5))
        self.entry.bind("<Return>", lambda _event: self._save())
        self.entry.bind("<Escape>", lambda _event: self._cancel())
        self.entry.bind("<Control-a>", self._select_all)
        self.entry.bind("<Control-A>", self._select_all)
        self.entry.bind("<Button-3>", self._show_edit_menu)

        self.edit_menu = tk.Menu(self, tearoff=False)
        self.edit_menu.add_command(label="Cut", command=lambda: self.entry.event_generate("<<Cut>>"))
        self.edit_menu.add_command(label="Copy", command=lambda: self.entry.event_generate("<<Copy>>"))
        self.edit_menu.add_command(label="Paste", command=lambda: self.entry.event_generate("<<Paste>>"))
        self.edit_menu.add_separator()
        self.edit_menu.add_command(label="Select All", command=lambda: self._select_all(None))

        ttk.Label(body, textvariable=self.preview_var, style="Muted.TLabel", wraplength=560).pack(anchor="w", pady=(2, 0))
        self.validation_label = ttk.Label(body, textvariable=self.validation_var, style="Muted.TLabel")
        self.validation_label.pack(anchor="w", pady=(3, 0))

        ttk.Label(shell, text=f"Save folder: {folder}", style="AppSubTitle.TLabel", wraplength=590).pack(
            anchor="w", pady=(10, 12)
        )
        buttons = ttk.Frame(shell, style="Shell.TFrame")
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Cancel", command=self._cancel, style="Subtle.TButton").pack(side="right")
        self.save_button = ttk.Button(buttons, text="SAVE & MEASURE", command=self._save, style="Primary.TButton")
        self.save_button.pack(side="right", padx=(0, 7))

        self.name_var.trace_add("write", lambda *_args: self._update_preview())
        self._update_preview()
        self.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_reqwidth()) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_reqheight()) // 3)
        self.geometry(f"+{x}+{y}")
        self.grab_set()
        self.entry.focus_set()
        version = re.search(r"(?i)(?<=_v)\d+$", self.initial_name)
        if version:
            self.entry.selection_range(version.start(), version.end())
            self.entry.icursor(version.end())
        elif self.initial_name:
            self.entry.icursor("end")
        else:
            self.entry.selection_range(0, "end")

    def _select_all(self, _event):
        self.entry.selection_range(0, "end")
        self.entry.icursor("end")
        return "break"

    def _show_edit_menu(self, event) -> None:
        try:
            self.edit_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.edit_menu.grab_release()

    def _update_preview(self) -> None:
        try:
            name = capture_file_name(self.name_var.get(), self.ports)
            self.preview_var.set(f"Will save as: {name}")
            self.validation_var.set(
                "This name is remembered for the next measurement. Ctrl+C / Ctrl+V / Ctrl+X are available."
            )
            self.validation_label.configure(foreground=Theme.MUTED)
            self.save_button.configure(state="normal")
        except ValueError as exc:
            self.preview_var.set("")
            self.validation_var.set(str(exc))
            self.validation_label.configure(foreground=Theme.RED)
            self.save_button.configure(state="disabled")

    def _save(self) -> None:
        try:
            final_name = capture_file_name(self.name_var.get(), self.ports)
        except ValueError as exc:
            messagebox.showerror("Invalid file name", str(exc), parent=self)
            return
        target = self.folder / final_name
        if target.exists() and not messagebox.askyesno(
            "Replace existing file?",
            f"{final_name} already exists.\n\nReplace it with the new measurement?",
            parent=self,
        ):
            return
        self.result = self.name_var.get().strip()
        self.grab_release()
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


class PlotPanel(ttk.Frame):
    CHART_TYPES = ["Magnitude", "Phase", "Smith Chart", "Group Delay"]

    def __init__(self, app: "MKTraceApp", number: int, default_parameter: str) -> None:
        super().__init__(app.plot_container, style="Panel.TFrame", padding=1)
        self.pack_propagate(False)
        self.app = app
        self.number = number
        self.default_parameter = default_parameter
        self._default_applied = False
        self.state = app.plotting_state.panel(number, default_parameter)
        self.chart_type = tk.StringVar(value=self.state.chart_type)
        self.marker_summary = tk.StringVar(value="Markers: none")
        self._syncing_limits = False
        self._dragging_marker = False
        self._transient_y_range: tuple[float, float] | None = None
        self.configuration_dialog = None
        self._initializing = True

        controls = ttk.Frame(self, style="Panel.TFrame", padding=(8, 6))
        controls.pack(fill="x")
        ttk.Label(controls, text=f"VIEW {number}", style="SectionTitle.TLabel").pack(side="left", padx=(0, 14))
        parameter_group = ttk.Frame(controls, style="Panel.TFrame")
        parameter_group.pack(side="left")
        ttk.Label(parameter_group, text="PARAMETER", style="ControlLabel.TLabel").pack(anchor="w")
        self.parameters = tk.Listbox(
            parameter_group,
            selectmode="extended",
            exportselection=False,
            height=2,
            width=18,
            background=Theme.FIELD,
            foreground=Theme.TEXT,
            selectbackground=Theme.BLUE,
            selectforeground="#FFFFFF",
            highlightbackground=Theme.BORDER,
            highlightcolor=Theme.BLUE,
            borderwidth=0,
            relief="flat",
            font=(Theme.FONT, 9),
        )
        self.parameters.pack(side="left")
        self.parameters.bind("<<ListboxSelect>>", lambda _event: self.apply_configuration())
        format_group = ttk.Frame(controls, style="Panel.TFrame")
        format_group.pack(side="left", padx=(12, 0))
        ttk.Label(format_group, text="FORMAT", style="ControlLabel.TLabel").pack(anchor="w")
        chart = ttk.Combobox(format_group, textvariable=self.chart_type, values=self.CHART_TYPES, state="readonly", width=16)
        chart.pack(side="left")
        chart.bind("<<ComboboxSelected>>", lambda _event: self.apply_configuration())
        ttk.Button(controls, text="Plot Settings / Markers", command=self.open_configuration, style="Subtle.TButton").pack(side="left", padx=(10, 0))
        ttk.Button(controls, text="Reset", command=self.reset_configuration, style="Subtle.TButton").pack(side="left", padx=(4, 0))
        ttk.Button(controls, text="Default", command=self.default_configuration, style="Subtle.TButton").pack(side="left", padx=(4, 0))
        ttk.Label(controls, textvariable=self.marker_summary, style="Muted.TLabel").pack(side="right")
        self.figure = Figure(figsize=(4.4, 3.6), dpi=90, facecolor=Theme.PLOT_BG)
        self._apply_layout_state()
        self.canvas = FigureCanvasTkAgg(self.figure, master=self)
        self.canvas.mpl_connect("button_press_event", self._marker_press)
        self.canvas.mpl_connect("motion_notify_event", self._marker_drag)
        self.canvas.mpl_connect("button_release_event", self._marker_release)
        self.toolbar = MKTraceToolbar(self.canvas, self, on_layout_changed=self._subplot_layout_changed)
        self.toolbar.pack(fill="x")
        canvas_widget = self.canvas.get_tk_widget()
        canvas_widget.pack(fill="both", expand=True)
        canvas_widget.bind("<Double-Button-1>", lambda _event: self.app.toggle_panel_maximize(self), add="+")
        controls.bind("<Double-Button-1>", lambda _event: self.app.toggle_panel_maximize(self), add="+")
        self.update_parameter_values(self.app.parameter_values(), default_parameter, persist=False)
        self._initializing = False

    def update_parameter_values(self, values: list[str], default: str | None = None, *, persist: bool = True) -> None:
        # Persisted selections remain visible even when the current trace set
        # cannot render them; a later compatible reload restores immediately.
        values = sorted(set(values) | set(self.state.parameters))
        selected = set(self.state.parameters) or {self.parameters.get(index) for index in self.parameters.curselection()}
        if default is not None:
            self.default_parameter = default
        self.parameters.delete(0, "end")
        for value in values:
            self.parameters.insert("end", value)
        if not self._default_applied and self.state.parameters:
            wanted = set(self.state.parameters)
            self._default_applied = True
        elif not self._default_applied and self.default_parameter in values:
            wanted = {self.default_parameter}
            self._default_applied = True
        else:
            wanted = selected
        for index, value in enumerate(values):
            if value in wanted:
                self.parameters.selection_set(index)
        if not self.parameters.curselection() and values:
            self.parameters.selection_set(0)
        if persist and not self._initializing:
            self.apply_configuration()
        else:
            self.state.parameters = self.selected_parameters()
            self.state.chart_type = self.chart_type.get()
            self.redraw()

    def selected_parameters(self) -> list[str]:
        return [self.parameters.get(index) for index in self.parameters.curselection()]

    def _restore_configuration_widgets(self) -> None:
        self.chart_type.set(self.state.chart_type)
        wanted = set(self.state.parameters)
        self.parameters.selection_clear(0, "end")
        for index, value in enumerate(self.parameters.get(0, "end")):
            if value in wanted:
                self.parameters.selection_set(index)

    def apply_configuration(self) -> None:
        parameters = self.selected_parameters()
        if len(parameters) != len(set(parameters)):
            messagebox.showerror("Subplot configuration", "Duplicate subplot parameters are not allowed.")
            return
        try:
            candidate = deepcopy(self.app.plotting_state)
            target = candidate.panel(self.number, self.default_parameter)
            target.parameters = parameters
            target.chart_type = self.chart_type.get()
            target.validate()
        except PlotStateError as exc:
            self._restore_configuration_widgets()
            messagebox.showerror("Subplot configuration", str(exc))
            return
        if not self.app._persist_plotting_candidate(candidate, parent=self, title="Subplot configuration"):
            self._restore_configuration_widgets()
            return
        self.redraw()

    def reset_configuration(self) -> bool:
        candidate = deepcopy(self.app.plotting_state)
        target = candidate.panel(self.number, self.default_parameter)
        target.axes.reset_x()
        target.axes.reset_y()
        if not self.app._persist_plotting_candidate(candidate, parent=self):
            return False
        self.redraw()
        return True

    def default_configuration(self) -> bool:
        candidate = deepcopy(self.app.plotting_state)
        target = candidate.panel(self.number, self.default_parameter)
        target.parameters = [self.default_parameter]
        target.chart_type = "Magnitude"
        target.axes = type(target.axes)()
        target.layout = LayoutState()
        target.markers.clear()
        target.selected_marker_id = None
        if not self.app._persist_plotting_candidate(candidate, parent=self):
            return False
        self.chart_type.set("Magnitude")
        self._default_applied = False
        self.update_parameter_values(self.app.parameter_values(), self.default_parameter, persist=False)
        return True

    def _apply_layout_state(self) -> None:
        self.figure.set_layout_engine(None)
        self.figure.subplots_adjust(**self.state.layout.as_adjust_kwargs())

    def persist_layout(self, layout: LayoutState) -> bool:
        try:
            layout.validate()
            candidate = deepcopy(self.app.plotting_state)
            candidate.panel(self.number, self.default_parameter).layout = deepcopy(layout)
        except PlotStateError as exc:
            messagebox.showerror("Plot layout", str(exc), parent=self)
            self._apply_layout_state()
            return False
        if not self.app._persist_plotting_candidate(candidate, parent=self, title="Plot layout"):
            self._apply_layout_state()
            if hasattr(self, "toolbar"):
                self.toolbar.sync_subplot_controls(self.state.layout.as_adjust_kwargs())
            return False
        self._apply_layout_state()
        self.redraw()
        return True

    def _subplot_layout_changed(self, values: dict[str, float]) -> bool:
        return self.persist_layout(LayoutState(**values))

    def open_configuration(self):
        if self.configuration_dialog is not None and self.configuration_dialog.winfo_exists():
            self.configuration_dialog.focus_set()
            return self.configuration_dialog
        return PlotConfigurationDialog(self)

    @staticmethod
    def draw_smith_grid(axis) -> None:
        angle = np.linspace(0, 2 * np.pi, 721)
        axis.plot(np.cos(angle), np.sin(angle), color="0.25", linewidth=1.1)
        reactance = np.linspace(-50, 50, 1200)
        resistance = np.linspace(0, 50, 900)
        for value in [0, 0.2, 0.5, 1, 2, 5]:
            gamma = (value + 1j * reactance - 1) / (value + 1j * reactance + 1)
            axis.plot(gamma.real, gamma.imag, color="0.84", linewidth=0.55, zorder=0)
        for value in [0.2, 0.5, 1, 2, 5]:
            for sign in (-1, 1):
                z = resistance + 1j * sign * value
                gamma = (z - 1) / (z + 1)
                axis.plot(gamma.real, gamma.imag, color="0.84", linewidth=0.55, zorder=0)
        axis.axhline(0, color="0.75", linewidth=0.55, zorder=0)
        axis.set_aspect("equal", adjustable="box")
        axis.set_xlim(-1.08, 1.08)
        axis.set_ylim(-1.08, 1.08)
        axis.set_xlabel("Real(Γ)")
        axis.set_ylabel("Imag(Γ)")
        axis.grid(False)

    def _traces(self) -> tuple[list[tuple[Path, Trace]], Path | None]:
        traces = [
            (path, trace)
            for path, trace in self.app.traces.items()
            if trace.visible and self.app.trace_render_issue(path) is None
        ]
        latest = self.app.latest_trace_path()
        return traces, latest

    def _trace_label(self, path: Path, parameter: str) -> str:
        roles = [ui_role_label(role).upper() for role in ("Latest", "Reference", "Active") if self.app.role_trace_path(role) == path]
        role_text = f" [{' / '.join(roles)}]" if roles else ""
        return f"{parameter} | {self.app.plotting_state.legend_name(path)}{role_text}"

    def redraw(self) -> None:
        if not self.winfo_exists():
            return
        self.app._refresh_trace_states()
        self._syncing_limits = True
        self.figure.clear()
        self._apply_layout_state()
        parameters = self.selected_parameters()
        traces, latest_path = self._traces()
        chart_type = self.chart_type.get()
        if chart_type == "Smith Chart":
            axis = self.figure.subplots(1, 1)
            self.draw_smith_grid(axis)
            for parameter in parameters:
                row, col = int(parameter[1]) - 1, int(parameter[2]) - 1
                for path, trace in traces:
                    if row >= trace.data.ports or col >= trace.data.ports:
                        continue
                    values = trace.data.s[:, row, col]
                    latest = path == latest_path
                    axis.plot(
                        values.real,
                        values.imag,
                        label=self._trace_label(path, parameter),
                        linewidth=2.6 if latest else 1.1,
                        alpha=1.0 if latest else 0.58,
                    )
            axis.set_title(" / ".join(parameters) + " Smith Chart")
            handles, labels = axis.get_legend_handles_labels()
            if labels:
                axis.legend(handles, labels, fontsize=7, loc="best")
        elif chart_type == "Group Delay":
            axis = self.figure.subplots(1, 1)
            for parameter in parameters:
                row, col = int(parameter[1]) - 1, int(parameter[2]) - 1
                for path, trace in traces:
                    if row >= trace.data.ports or col >= trace.data.ports:
                        continue
                    latest = path == latest_path
                    delay_ns = group_delay_seconds(trace.data.s[:, row, col], trace.data.frequency_hz) * 1e9
                    axis.plot(
                        trace.data.frequency_hz / 1e9,
                        delay_ns,
                        label=self._trace_label(path, parameter),
                        linewidth=2.6 if latest else 1.1,
                        alpha=1.0 if latest else 0.58,
                    )
            axis.set_title(" / ".join(parameters) + " Group Delay")
            axis.set_xlabel("Frequency (GHz)")
            axis.set_ylabel("Group Delay (ns)")
            axis.grid(True, alpha=0.25)
            if axis.lines:
                axis.legend(fontsize=7, loc="best")
        else:
            axis = self.figure.subplots(1, 1)
            for parameter in parameters:
                row, col = int(parameter[1]) - 1, int(parameter[2]) - 1
                for path, trace in traces:
                    if row >= trace.data.ports or col >= trace.data.ports:
                        continue
                    frequency_ghz = trace.data.frequency_hz / 1e9
                    values = trace.data.s[:, row, col]
                    latest = path == latest_path
                    style = {"linewidth": 2.6 if latest else 1.1, "alpha": 1.0 if latest else 0.58}
                    label = self._trace_label(path, parameter)
                    y_values = (
                        np.angle(values, deg=True)
                        if chart_type == "Phase"
                        else 20 * np.log10(np.maximum(np.abs(values), 1e-15))
                    )
                    axis.plot(frequency_ghz, y_values, label=label, **style)
            axis.set_title(" / ".join(parameters) + f" {chart_type}")
            axis.set_ylabel("Phase (deg)" if chart_type == "Phase" else "Magnitude (dB)")
            axis.set_xlabel("Frequency (GHz)")
            axis.grid(True, alpha=0.25)
            if axis.lines:
                axis.legend(fontsize=7, loc="best")
        for axis in self.figure.axes:
            style_axes(axis)
            if chart_type != "Smith Chart":
                axis.grid(True, color=Theme.PLOT_GRID, linewidth=0.7, alpha=0.75)
            legend = axis.get_legend()
            if legend:
                legend.get_frame().set_facecolor("#FFFFFF")
                legend.get_frame().set_edgecolor("#B8C0C9")
                legend.get_frame().set_alpha(0.92)
        if self.figure.axes and chart_type != "Smith Chart":
            axis = self.figure.axes[0]
            self._apply_axis_state(axis, traces)
            self._draw_markers(axis)
            axis.callbacks.connect("xlim_changed", lambda changed: self._axis_limits_changed(changed, "x"))
            axis.callbacks.connect("ylim_changed", lambda changed: self._axis_limits_changed(changed, "y"))
            dialog = self.configuration_dialog
            if dialog is not None and dialog.winfo_exists():
                dialog.sync_axis_fields()
        self.canvas.draw()
        self._syncing_limits = False

    def frequency_domain(self) -> tuple[float, float]:
        traces, _latest = self._traces()
        frequencies = [trace.data.frequency_hz for _path, trace in traces if len(trace.data.frequency_hz)]
        if not frequencies:
            raise PlotStateError("No visible trace is available for numeric X-axis validation.")
        low = max(float(values[0]) for values in frequencies)
        high = min(float(values[-1]) for values in frequencies)
        if low >= high:
            raise PlotStateError("Visible traces do not share a usable frequency domain.")
        return low, high

    def _apply_axis_state(self, axis, traces: list[tuple[Path, Trace]]) -> None:
        state = self.state.axes
        was_syncing = self._syncing_limits
        self._syncing_limits = True
        try:
            if not state.x_auto and state.x_start_hz is not None and state.x_stop_hz is not None:
                axis.set_xlim(state.x_start_hz / 1e9, state.x_stop_hz / 1e9)
            if not state.y_auto and state.y_min is not None and state.y_max is not None:
                axis.set_ylim(state.y_min, state.y_max)
            elif self._transient_y_range is not None:
                axis.set_ylim(*self._transient_y_range)
                self._transient_y_range = None
        finally:
            self._syncing_limits = was_syncing

    def _axis_limits_changed(self, axis, dimension: str) -> None:
        if self._syncing_limits or self.state.chart_type == "Smith Chart":
            return
        x_start, x_stop = axis.get_xlim()
        y_min, y_max = axis.get_ylim()
        candidate_state = deepcopy(self.app.plotting_state)
        target = candidate_state.panel(self.number, self.default_parameter)
        if dimension == "x" and all(math.isfinite(item) for item in (x_start, x_stop)) and x_start < x_stop:
            target.axes.x_auto = False
            target.axes.x_start_hz, target.axes.x_stop_hz = x_start * 1e9, x_stop * 1e9
        if dimension == "y" and all(math.isfinite(item) for item in (y_min, y_max)) and y_min < y_max:
            target.axes.y_auto = False
            target.axes.y_locked = True
            target.axes.y_min, target.axes.y_max = y_min, y_max
        if not self.app._persist_plotting_candidate(candidate_state, parent=self, title="Plot axes"):
            self.redraw()
            return
        dialog = self.configuration_dialog
        if dialog is not None and dialog.winfo_exists():
            dialog.sync_axis_fields()

    def _marker_trace_values(self, marker) -> tuple[Path, np.ndarray, np.ndarray, str]:
        if self.state.chart_type == "Smith Chart":
            raise PlotStateError("Markers are unavailable for complex Smith Chart display.")
        path = self.app.role_trace_path(marker.target_role)
        if path is None:
            raise PlotStateError(self.app.role_trace_diagnostic(marker.target_role))
        parameters = self.state.parameters
        if not parameters:
            raise PlotStateError("Marker requires a selected S-parameter.")
        parameter = parameters[0]
        row, col = int(parameter[1]) - 1, int(parameter[2]) - 1
        trace = self.app.traces[path]
        if row >= trace.data.ports or col >= trace.data.ports:
            raise PlotStateError(f"{parameter} is unavailable in {path.name}.")
        complex_values = trace.data.s[:, row, col]
        if self.state.chart_type == "Phase":
            y_values = np.angle(complex_values, deg=True)
        elif self.state.chart_type == "Group Delay":
            y_values = group_delay_seconds(complex_values, trace.data.frequency_hz) * 1e9
        else:
            y_values = 20 * np.log10(np.maximum(np.abs(complex_values), 1e-15))
        return path, trace.data.frequency_hz, y_values, parameter

    def marker_value(self, marker) -> tuple[float, float, str]:
        path, frequencies, values, parameter = self._marker_trace_values(marker)
        marker.frequency_hz = finite_number(marker.frequency_hz, "Marker frequency")
        if marker.frequency_hz < frequencies[0] or marker.frequency_hz > frequencies[-1]:
            raise PlotStateError(f"{marker.marker_id} is outside the target trace frequency range.")
        value = float(np.interp(marker.frequency_hz, frequencies, values))
        return marker.frequency_hz, value, f"{ui_role_label(marker.target_role)}:{self.app.plotting_state.legend_name(path)}:{parameter}"

    def _draw_markers(self, axis) -> None:
        summaries = []
        values_by_id = {}
        # Resolve all markers first so delta references do not depend on list order.
        for candidate in self.state.markers:
            try:
                candidate_frequency, candidate_value, _target = self.marker_value(candidate)
                values_by_id[candidate.marker_id] = (candidate_frequency, candidate_value)
            except PlotStateError:
                pass
        for marker in self.state.markers:
            try:
                frequency, value, target = self.marker_value(marker)
                values_by_id[marker.marker_id] = (frequency, value)
                axis.plot([frequency / 1e9], [value], marker="v", markersize=7, linestyle="none", label=marker.marker_id)
                summary = f"{marker.marker_id} {frequency / 1e9:.6g} GHz, {value:.5g} [{target}]"
                if marker.reference_marker_id and marker.reference_marker_id in values_by_id:
                    ref_frequency, ref_value = values_by_id[marker.reference_marker_id]
                    summary += f" ΔX={(frequency-ref_frequency)/1e6:.6g} MHz ΔY={value-ref_value:.5g}"
                summaries.append(summary)
            except PlotStateError as exc:
                summaries.append(f"{marker.marker_id} stale: {exc}")
        self.marker_summary.set(" | ".join(summaries) if summaries else "Markers: none")

    def move_selected_marker(self, frequency_hz: float) -> None:
        marker = next((item for item in self.state.markers if item.marker_id == self.state.selected_marker_id), None)
        if marker is None:
            raise PlotStateError("Select a marker before moving it.")
        candidate_state = deepcopy(self.app.plotting_state)
        target = candidate_state.panel(self.number, self.default_parameter)
        candidate_marker = next(item for item in target.markers if item.marker_id == marker.marker_id)
        candidate_marker.frequency_hz = finite_number(frequency_hz, "Marker frequency")
        self.marker_value(candidate_marker)
        if not self.app._persist_plotting_candidate(candidate_state, title="Marker"):
            return
        self.redraw()

    def move_marker_to_extreme(self, mode: str) -> None:
        marker = next((item for item in self.state.markers if item.marker_id == self.state.selected_marker_id), None)
        if marker is None:
            raise PlotStateError("Select a marker first.")
        _path, frequencies, values, _parameter = self._marker_trace_values(marker)
        finite = np.isfinite(values)
        if not finite.any():
            raise PlotStateError("Marker target contains no finite display values.")
        if mode == "Peak":
            index = int(np.nanargmax(values))
        elif mode == "Min":
            index = int(np.nanargmin(values))
        elif mode == "Next Peak":
            candidates = np.where((values[1:-1] > values[:-2]) & (values[1:-1] >= values[2:]))[0] + 1
            candidates = candidates[frequencies[candidates] > marker.frequency_hz]
            if not len(candidates):
                raise PlotStateError("No next peak exists above the current marker frequency.")
            index = int(candidates[0])
        else:
            raise PlotStateError(f"Unsupported marker search: {mode}")
        candidate_state = deepcopy(self.app.plotting_state)
        target = candidate_state.panel(self.number, self.default_parameter)
        candidate_marker = next(item for item in target.markers if item.marker_id == marker.marker_id)
        candidate_marker.frequency_hz = float(frequencies[index])
        if not self.app._persist_plotting_candidate(candidate_state, title="Marker"):
            return
        self.redraw()

    def _marker_press(self, event) -> None:
        if event.button == 1 and event.inaxes and event.xdata is not None and self.state.selected_marker_id:
            try:
                marker = next(
                    item for item in self.state.markers
                    if item.marker_id == self.state.selected_marker_id
                )
                frequency, value, _target = self.marker_value(marker)
                marker_x, marker_y = event.inaxes.transData.transform((frequency / 1e9, value))
                if math.hypot(event.x - marker_x, event.y - marker_y) <= 12:
                    self._dragging_marker = True
            except PlotStateError as exc:
                self.marker_summary.set(f"Marker error: {exc}")

    def _marker_drag(self, event) -> None:
        if self._dragging_marker and event.inaxes and event.xdata is not None:
            try:
                self.move_selected_marker(event.xdata * 1e9)
            except PlotStateError as exc:
                self.marker_summary.set(f"Marker error: {exc}")

    def _marker_release(self, _event) -> None:
        self._dragging_marker = False


class PlotConfigurationDialog(tk.Toplevel):
    def __init__(self, panel: PlotPanel) -> None:
        super().__init__(panel)
        self.panel = panel
        panel.configuration_dialog = self
        self.state = panel.state
        self.title(f"View {panel.number} Plot Configuration")
        self.transient(panel.winfo_toplevel())
        self.resizable(False, False)
        self.configure(background=Theme.SHELL)
        axes = self.state.axes
        unit_scale = FREQUENCY_UNITS.get(axes.x_unit, 1e9)
        self.x_start = tk.StringVar(value="" if axes.x_start_hz is None else f"{axes.x_start_hz / unit_scale:g}")
        self.x_stop = tk.StringVar(value="" if axes.x_stop_hz is None else f"{axes.x_stop_hz / unit_scale:g}")
        self.x_center = tk.StringVar()
        self.x_span = tk.StringVar()
        if axes.x_start_hz is not None and axes.x_stop_hz is not None:
            self.x_center.set(f"{(axes.x_start_hz + axes.x_stop_hz) / 2 / unit_scale:g}")
            self.x_span.set(f"{(axes.x_stop_hz - axes.x_start_hz) / unit_scale:g}")
        self.x_unit = tk.StringVar(value=axes.x_unit)
        self.x_mode = tk.StringVar(value=axes.x_mode)
        self.x_auto = tk.BooleanVar(value=axes.x_auto)
        self.y_min = tk.StringVar(value="" if axes.y_min is None else f"{axes.y_min:g}")
        self.y_max = tk.StringVar(value="" if axes.y_max is None else f"{axes.y_max:g}")
        self.y_center = tk.StringVar()
        self.y_span = tk.StringVar()
        if axes.y_min is not None and axes.y_max is not None:
            self.y_center.set(f"{(axes.y_min + axes.y_max) / 2:g}")
            self.y_span.set(f"{axes.y_max - axes.y_min:g}")
        self.y_mode = tk.StringVar(value=axes.y_mode)
        self.y_auto = tk.BooleanVar(value=axes.y_auto)
        self.y_lock = tk.BooleanVar(value=axes.y_locked)
        self.marker_frequency = tk.StringVar()
        self.marker_unit = tk.StringVar(value=axes.x_unit)
        self.marker_role = tk.StringVar(value="Active")
        self.marker_reference = tk.StringVar()
        self.validation = tk.StringVar()

        body = ttk.Frame(self, style="Shell.TFrame", padding=12)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=f"SUBPLOT TARGET: VIEW {panel.number}", style="SectionTitle.TLabel").grid(row=0, column=0, columnspan=6, sticky="w")
        ttk.Label(body, text="Each View owns an independent persisted configuration.", style="Muted.TLabel").grid(row=1, column=0, columnspan=6, sticky="w", pady=(0, 8))
        ttk.Label(body, text="X MODE", style="ControlLabel.TLabel").grid(row=2, column=0, sticky="w")
        ttk.Radiobutton(body, text="Start / Stop", variable=self.x_mode, value="start_stop", command=self._update_axis_mode_widgets).grid(row=2, column=1, sticky="w")
        ttk.Radiobutton(body, text="Center / Span", variable=self.x_mode, value="center_span", command=self._update_axis_mode_widgets).grid(row=2, column=2, sticky="w")
        ttk.Combobox(body, textvariable=self.x_unit, values=list(FREQUENCY_UNITS), state="readonly", width=7).grid(row=2, column=3)
        ttk.Checkbutton(body, text="Auto Scale X", variable=self.x_auto, command=self._update_axis_mode_widgets).grid(row=2, column=4, columnspan=2, sticky="w")
        for column, label in enumerate(("X START", "X STOP", "X CENTER", "X SPAN")):
            ttk.Label(body, text=label, style="ControlLabel.TLabel").grid(row=3, column=column, sticky="w")
        self.x_start_entry = ttk.Entry(body, textvariable=self.x_start, width=12)
        self.x_stop_entry = ttk.Entry(body, textvariable=self.x_stop, width=12)
        self.x_center_entry = ttk.Entry(body, textvariable=self.x_center, width=12)
        self.x_span_entry = ttk.Entry(body, textvariable=self.x_span, width=12)
        for column, entry in enumerate((self.x_start_entry, self.x_stop_entry, self.x_center_entry, self.x_span_entry)):
            entry.grid(row=4, column=column, padx=(0, 5))

        ttk.Label(body, text="Y MODE", style="ControlLabel.TLabel").grid(row=5, column=0, sticky="w", pady=(9, 0))
        ttk.Radiobutton(body, text="Min / Max", variable=self.y_mode, value="min_max", command=self._update_axis_mode_widgets).grid(row=5, column=1, sticky="w", pady=(9, 0))
        ttk.Radiobutton(body, text="Center / Span", variable=self.y_mode, value="center_span", command=self._update_axis_mode_widgets).grid(row=5, column=2, sticky="w", pady=(9, 0))
        ttk.Checkbutton(body, text="Auto Scale Y", variable=self.y_auto, command=self._update_axis_mode_widgets).grid(row=5, column=3, sticky="w", pady=(9, 0))
        ttk.Checkbutton(body, text="Lock Y Range", variable=self.y_lock).grid(row=5, column=4, columnspan=2, sticky="w", pady=(9, 0))
        for column, label in enumerate(("Y MIN", "Y MAX", "Y CENTER", "Y SPAN")):
            ttk.Label(body, text=label, style="ControlLabel.TLabel").grid(row=6, column=column, sticky="w")
        self.y_min_entry = ttk.Entry(body, textvariable=self.y_min, width=12)
        self.y_max_entry = ttk.Entry(body, textvariable=self.y_max, width=12)
        self.y_center_entry = ttk.Entry(body, textvariable=self.y_center, width=12)
        self.y_span_entry = ttk.Entry(body, textvariable=self.y_span, width=12)
        for column, entry in enumerate((self.y_min_entry, self.y_max_entry, self.y_center_entry, self.y_span_entry)):
            entry.grid(row=7, column=column, padx=(0, 5))

        ttk.Separator(body).grid(row=8, column=0, columnspan=6, sticky="ew", pady=10)
        ttk.Label(body, text="MARKERS", style="SectionTitle.TLabel").grid(row=9, column=0, sticky="w")
        self.marker_list = tk.Listbox(body, exportselection=False, height=5, width=28, background=Theme.FIELD, foreground=Theme.TEXT)
        self.marker_list.grid(row=10, column=0, columnspan=2, rowspan=3, sticky="nsew", padx=(0, 8))
        self.marker_list.bind("<<ListboxSelect>>", lambda _event: self._select_marker())
        ttk.Entry(body, textvariable=self.marker_frequency, width=12).grid(row=10, column=2, sticky="ew")
        ttk.Combobox(body, textvariable=self.marker_unit, values=list(FREQUENCY_UNITS), state="readonly", width=7).grid(row=10, column=3)
        self.marker_role_box = ttk.Combobox(
            body,
            textvariable=self.marker_role,
            values=["Latest", "Golden Sample", "Active"],
            state="readonly",
            width=14,
        )
        self.marker_role_box.grid(row=10, column=4)
        self.marker_reference_box = ttk.Combobox(
            body, textvariable=self.marker_reference, values=[], state="readonly", width=8
        )
        self.marker_reference_box.grid(row=10, column=5)
        ttk.Button(body, text="New Marker", command=self._new_marker).grid(row=11, column=2, sticky="ew")
        ttk.Button(body, text="Move Selected", command=self._move_selected_marker).grid(row=11, column=3, sticky="ew")
        ttk.Button(body, text="Peak", command=lambda: self._extreme("Peak")).grid(row=11, column=4, sticky="ew")
        ttk.Button(body, text="Min", command=lambda: self._extreme("Min")).grid(row=11, column=5, sticky="ew")
        ttk.Button(body, text="Delete Selected", command=self._delete_marker).grid(
            row=12, column=2, columnspan=2, sticky="ew"
        )
        ttk.Button(body, text="Next Peak", command=lambda: self._extreme("Next Peak")).grid(row=12, column=4, columnspan=2, sticky="ew")
        ttk.Label(body, textvariable=self.validation, style="Muted.TLabel", wraplength=680).grid(row=13, column=0, columnspan=6, sticky="w", pady=(8, 0))
        buttons = ttk.Frame(body, style="Shell.TFrame")
        buttons.grid(row=14, column=0, columnspan=6, sticky="ew", pady=(12, 0))
        ttk.Button(buttons, text="Default", command=self._default, style="Subtle.TButton").pack(side="left")
        ttk.Button(buttons, text="Reset Axes", command=self._reset, style="Subtle.TButton").pack(side="left", padx=5)
        ttk.Button(buttons, text="Reset Plot Layout", command=self._reset_layout, style="Subtle.TButton").pack(side="left")
        ttk.Button(buttons, text="Close", command=self._close, style="Subtle.TButton").pack(side="right")
        ttk.Button(buttons, text="Apply", command=self._apply, style="Primary.TButton").pack(side="right", padx=5)
        self._refresh_markers()
        self._update_axis_mode_widgets()
        self.protocol("WM_DELETE_WINDOW", self._close)

    def sync_axis_fields(self) -> None:
        axes = self.state.axes
        scale = FREQUENCY_UNITS.get(axes.x_unit, 1e9)
        self.x_mode.set(axes.x_mode)
        self.x_auto.set(axes.x_auto)
        plot_axis = self.panel.figure.axes[0] if self.panel.figure.axes and axes is not None else None
        if axes.x_auto and plot_axis is not None and self.state.chart_type != "Smith Chart":
            x_start_hz, x_stop_hz = (value * 1e9 for value in plot_axis.get_xlim())
        else:
            x_start_hz, x_stop_hz = axes.x_start_hz, axes.x_stop_hz
        self.x_start.set("" if x_start_hz is None else f"{x_start_hz / scale:g}")
        self.x_stop.set("" if x_stop_hz is None else f"{x_stop_hz / scale:g}")
        if x_start_hz is None or x_stop_hz is None:
            self.x_center.set("")
            self.x_span.set("")
        else:
            self.x_center.set(f"{(x_start_hz + x_stop_hz) / 2 / scale:g}")
            self.x_span.set(f"{(x_stop_hz - x_start_hz) / scale:g}")
        self.y_auto.set(axes.y_auto)
        self.y_lock.set(axes.y_locked)
        self.y_mode.set(axes.y_mode)
        if axes.y_auto and plot_axis is not None and self.state.chart_type != "Smith Chart":
            y_min, y_max = plot_axis.get_ylim()
        else:
            y_min, y_max = axes.y_min, axes.y_max
        self.y_min.set("" if y_min is None else f"{y_min:g}")
        self.y_max.set("" if y_max is None else f"{y_max:g}")
        if y_min is None or y_max is None:
            self.y_center.set("")
            self.y_span.set("")
        else:
            self.y_center.set(f"{(y_min + y_max) / 2:g}")
            self.y_span.set(f"{y_max - y_min:g}")
        self._update_axis_mode_widgets()

    def _update_axis_mode_widgets(self) -> None:
        x_mode = self.x_mode.get()
        y_mode = self.y_mode.get()
        x_auto = self.x_auto.get()
        y_auto = self.y_auto.get()
        for entry in (self.x_start_entry, self.x_stop_entry):
            entry.configure(state="normal" if not x_auto and x_mode == "start_stop" else "disabled")
        for entry in (self.x_center_entry, self.x_span_entry):
            entry.configure(state="normal" if not x_auto and x_mode == "center_span" else "disabled")
        for entry in (self.y_min_entry, self.y_max_entry):
            entry.configure(state="normal" if not y_auto and y_mode == "min_max" else "disabled")
        for entry in (self.y_center_entry, self.y_span_entry):
            entry.configure(state="normal" if not y_auto and y_mode == "center_span" else "disabled")

    def _close(self) -> None:
        if self.panel.configuration_dialog is self:
            self.panel.configuration_dialog = None
        self.destroy()

    def _apply(self) -> None:
        try:
            candidate_state = deepcopy(self.panel.app.plotting_state)
            target = candidate_state.panel(self.panel.number, self.panel.default_parameter)
            candidate = target.axes
            transient_y_range = None
            if self.state.chart_type == "Smith Chart" and (not self.x_auto.get() or not self.y_auto.get()):
                raise PlotStateError("Numeric frequency/Y axes are unavailable for Smith Chart.")
            candidate.x_mode = self.x_mode.get()
            candidate.y_mode = self.y_mode.get()
            if self.x_auto.get():
                candidate.reset_x()
            else:
                domain = self.panel.frequency_domain()
                if candidate.x_mode == "start_stop":
                    candidate.set_x(self.x_start.get(), self.x_stop.get(), self.x_unit.get(), domain)
                else:
                    candidate.set_center_span(self.x_center.get(), self.x_span.get(), self.x_unit.get(), domain)
            if self.y_auto.get():
                candidate.reset_y()
            else:
                if candidate.y_mode == "min_max":
                    candidate.set_y(self.y_min.get(), self.y_max.get(), locked=self.y_lock.get())
                else:
                    candidate.set_y_center_span(self.y_center.get(), self.y_span.get(), locked=self.y_lock.get())
                if not candidate.y_locked:
                    transient_y_range = (candidate.y_min, candidate.y_max)
                    candidate.reset_y()
            candidate.validate()
            if not self.panel.app._persist_plotting_candidate(candidate_state, parent=self):
                self.validation.set("Settings were not changed.")
                self.sync_axis_fields()
                return
            self.panel._transient_y_range = transient_y_range
            self.panel.redraw()
            self.sync_axis_fields()
            self.validation.set("Applied and persisted.")
        except PlotStateError as exc:
            self.validation.set(str(exc))
            messagebox.showerror("Plot configuration", str(exc), parent=self)

    def _reset(self) -> bool:
        if not self.panel.reset_configuration():
            return False
        self._close()
        return True

    def _reset_layout(self) -> None:
        if self.panel.persist_layout(LayoutState()):
            self.validation.set("Plot layout reset and persisted.")

    def _default(self) -> bool:
        if not self.panel.default_configuration():
            return False
        self._close()
        return True

    def _refresh_markers(self) -> None:
        self.marker_list.delete(0, "end")
        for marker in self.state.markers:
            self.marker_list.insert("end", f"{marker.marker_id} | {ui_role_label(marker.target_role)} | {marker.frequency_hz:g} Hz")
        ids = [marker.marker_id for marker in self.state.markers]
        self.marker_reference_box.configure(values=[""] + ids)
        if self.state.selected_marker_id in ids:
            index = ids.index(self.state.selected_marker_id)
            self.marker_list.selection_set(index)
            self.marker_list.see(index)

    def _sync_selected_marker_inputs(self) -> bool:
        self._refresh_markers()
        marker = next(
            (item for item in self.state.markers if item.marker_id == self.state.selected_marker_id),
            None,
        )
        if marker is None:
            self.marker_frequency.set("")
            self.marker_role.set("Active")
            self.marker_reference.set("")
            return False
        scale = FREQUENCY_UNITS.get(self.marker_unit.get(), 1e9)
        self.marker_frequency.set(f"{marker.frequency_hz / scale:g}")
        self.marker_role.set(ui_role_label(marker.target_role))
        self.marker_reference.set(marker.reference_marker_id or "")
        return True

    def _selected(self):
        selection = self.marker_list.curselection()
        return None if not selection else self.state.markers[selection[0]]

    def _select_marker(self) -> bool:
        marker = self._selected()
        if marker is None:
            return False
        if self.state.selected_marker_id != marker.marker_id:
            candidate_state = deepcopy(self.panel.app.plotting_state)
            target = candidate_state.panel(self.panel.number, self.panel.default_parameter)
            target.selected_marker_id = marker.marker_id
            if not self.panel.app._persist_plotting_candidate(candidate_state, parent=self, title="Marker"):
                self._sync_selected_marker_inputs()
                return False
        return self._sync_selected_marker_inputs()

    def _new_marker(self) -> None:
        self._commit_marker(create_new=True)

    def _move_selected_marker(self) -> None:
        self._commit_marker(create_new=False)

    def _add_or_move_marker(self) -> None:
        """Compatibility wrapper for callers predating the explicit marker actions."""
        self._commit_marker(create_new=self._selected() is None)

    def _commit_marker(self, *, create_new: bool) -> None:
        try:
            frequency = frequency_to_hz(
                self.marker_frequency.get(), self.marker_unit.get(), "Marker frequency"
            )
            selected = self._selected()
            if not create_new and selected is None:
                raise PlotStateError("Select a marker before moving it.")
            candidate_state = deepcopy(self.panel.app.plotting_state)
            target = candidate_state.panel(self.panel.number, self.panel.default_parameter)
            target_role = internal_role_label(self.marker_role.get())
            if create_new:
                marker = target.add_marker(frequency, target_role)
            else:
                marker = next(
                    (item for item in target.markers if item.marker_id == selected.marker_id),
                    None,
                )
                if marker is None:
                    raise PlotStateError("Selected marker no longer exists.")
                marker.frequency_hz = frequency
                marker.target_role = target_role
            marker.reference_marker_id = self.marker_reference.get() or None
            if marker.reference_marker_id == marker.marker_id:
                raise PlotStateError("A marker cannot use itself as its delta reference.")
            self.panel.marker_value(marker)
            target.selected_marker_id = marker.marker_id
            if not self.panel.app._persist_plotting_candidate(candidate_state, parent=self, title="Marker"):
                self.validation.set("Marker was not changed.")
                self._sync_selected_marker_inputs()
                return
            self.panel.redraw()
            self._refresh_markers()
            self.validation.set(self.panel.marker_summary.get())
        except (ValueError, PlotStateError) as exc:
            message = str(exc) if isinstance(exc, PlotStateError) else "Marker frequency must be numeric and finite."
            self.validation.set(message)
            messagebox.showerror("Marker", message, parent=self)

    def _delete_marker(self) -> None:
        marker = self._selected()
        if marker is None:
            messagebox.showerror("Marker", "Select a marker to delete.", parent=self)
            return
        candidate_state = deepcopy(self.panel.app.plotting_state)
        target = candidate_state.panel(self.panel.number, self.panel.default_parameter)
        target.delete_marker(marker.marker_id)
        if not self.panel.app._persist_plotting_candidate(candidate_state, parent=self, title="Marker"):
            return
        self.panel.redraw()
        self._refresh_markers()

    def _extreme(self, mode: str) -> None:
        marker = self._selected()
        if marker is not None and not self._select_marker():
            return
        try:
            self.panel.move_marker_to_extreme(mode)
            self._refresh_markers()
            self._select_marker()
            self.validation.set(self.panel.marker_summary.get())
        except PlotStateError as exc:
            self.validation.set(str(exc))
            messagebox.showerror("Marker", str(exc), parent=self)


class MKTraceApp(tk.Tk):
    POLL_MS = 700
    STABLE_POLLS = 2
    STOP_RESTORE_GRACE_MS = 2000
    STOP_ABORT_JOIN_SECONDS = 2.0
    SHUTDOWN_RESTORE_GRACE_SECONDS = 2.0
    SHUTDOWN_ABORT_JOIN_SECONDS = 2.0
    FAILED_WORKER_MONITOR_MS = 1000
    WORKER_COMPLETION_MONITOR_MS = 25
    OP_IDLE = "IDLE"
    OP_DISCOVERING = "DISCOVERING"
    OP_CONNECTING = "CONNECTING"
    OP_CONFIGURING = "CONFIGURING"
    OP_CAPTURING = "CAPTURING"
    OP_CONTINUOUS = "CONTINUOUS"
    OP_STOPPING = "STOPPING"
    OP_FAILED = "FAILED"

    def __init__(self, settings_path: Path | None = None) -> None:
        super().__init__()
        self.title("A007 RF Overlay - MKTrace V0.2.4")
        self.geometry("1440x900")
        self.minsize(1050, 700)
        apply_theme(self)
        self.watch_folder: Path | None = None
        self.traces: dict[Path, Trace] = {}
        self.file_state: dict[Path, tuple[int, int]] = {}
        self.pending: dict[Path, int] = {}
        if settings_path is not None:
            self.settings_path = Path(settings_path)
        elif getattr(sys, "frozen", False):
            app_data = Path(os.environ.get("APPDATA", Path.home())) / "MKTrace"
            app_data.mkdir(parents=True, exist_ok=True)
            self.settings_path = app_data / "settings.json"
        else:
            self.settings_path = Path(__file__).with_name("settings.json")
        settings = self._load_settings()
        self.settings = settings
        self.plotting_state = PlottingState.from_settings(settings)
        self.last_capture_name = str(settings.get("last_capture_name", "")).strip()
        self.status = tk.StringVar(value="저장/감시 폴더를 선택하세요.")
        self.pna_ip = tk.StringVar(value=str(settings.get("na_ip", "")))
        self.na_port = int(settings.get("na_port", 5025))
        self.pna_ports = tk.StringVar(value="2")
        self.live_interval = tk.StringVar(value="1.0")
        self.live_keep = tk.StringVar(value="5")
        self.split_count = tk.StringVar(value=str(self.plotting_state.split_count))
        self.auto_latest = tk.BooleanVar(value=self.plotting_state.auto_latest)
        self.pna_status = tk.StringVar(value="NA: 자동 검색 대기")
        self.instrument_name = tk.StringVar(value="No instrument connected")
        self.instrument_address = tk.StringVar(value="—")
        self.watch_status = tk.StringVar(value="Watch inactive")
        self.live_status = tk.StringVar(value="Continuous idle")
        self.last_measurement = tk.StringVar(value="Last measurement: —")
        self.na_connected = False
        self.events: queue.Queue[tuple[str, object]] = queue.Queue()
        self.live_stop = threading.Event()
        self.operation_cancel = threading.Event()
        self.live_running = False
        self.instrument_operation = self.OP_IDLE
        self.instrument_lock = threading.Lock()
        self.instrument_thread: threading.Thread | None = None
        self.instrument_client_lock = threading.Lock()
        self.instrument_client: NaClient | None = None
        self.closing = False
        self._poll_after_id: str | None = None
        self._event_after_id: str | None = None
        self._stop_abort_after_id: str | None = None
        self._worker_monitor_after_id: str | None = None
        self._worker_completion_after_id: str | None = None
        self.live_terminal_error = ""
        self.instrument_terminal_failure = ""
        self.plot_panels: list[PlotPanel] = []
        self.maximized_panel: PlotPanel | None = None
        self._build_ui()
        self._restore_plotting_trace_roles()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._poll_after_id = self.after(self.POLL_MS, self._poll_folder)
        self._event_after_id = self.after(100, self._process_events)

    def _build_ui(self) -> None:
        self.primary_tabs = ttk.Notebook(self)
        self.primary_tabs.pack(fill="both", expand=True)
        self.mk_trace_tab = ttk.Frame(self.primary_tabs, style="Shell.TFrame")
        self.mk_cal_tab = ttk.Frame(self.primary_tabs, style="Shell.TFrame")
        self.primary_tabs.add(self.mk_trace_tab, text="MKTrace")
        self.primary_tabs.add(self.mk_cal_tab, text="MKCal")

        header = ttk.Frame(self.mk_trace_tab, style="Shell.TFrame", padding=(14, 10))
        header.pack(fill="x")
        title_group = ttk.Frame(header, style="Shell.TFrame")
        title_group.pack(side="left")
        ttk.Label(title_group, text="A007 RF OVERLAY", style="AppTitle.TLabel").pack(anchor="w")
        ttk.Label(title_group, text="MKTrace · Network Analyzer Measurement Viewer", style="AppSubTitle.TLabel").pack(anchor="w")
        self.connection_indicator = ConnectionIndicator(header)
        self.connection_indicator.pack(side="right", padx=(12, 0))

        workspace = ttk.Frame(self.mk_trace_tab, style="PanelAlt.TFrame", padding=(12, 7))
        workspace.pack(fill="x", padx=10, pady=(0, 8))
        ttk.Label(workspace, text="WATCH FOLDER", style="PanelAltTitle.TLabel").pack(side="left")
        self.folder_label = ttk.Label(workspace, text="Not selected", style="PanelAltValue.TLabel")
        self.folder_label.pack(side="left", fill="x", expand=True, padx=12)
        ttk.Button(workspace, text="Browse…", command=self.choose_folder, style="Subtle.TButton").pack(side="right")

        control_row = ttk.Frame(self.mk_trace_tab, style="Shell.TFrame")
        control_row.pack(fill="x", padx=10, pady=(0, 8))
        control_row.configure(height=226)
        control_row.grid_propagate(False)
        control_row.rowconfigure(0, weight=1)
        control_row.columnconfigure(0, weight=4)
        control_row.columnconfigure(1, weight=5)
        control_row.columnconfigure(2, weight=3)

        connection = SectionFrame(control_row, "Instrument Session")
        connection.grid(row=0, column=0, sticky="nsew", padx=(0, 4))
        cb = connection.body
        ttk.Label(cb, text="NA IP / VISA ADDRESS", style="ControlLabel.TLabel").grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Entry(cb, textvariable=self.pna_ip).grid(row=1, column=0, columnspan=3, sticky="ew", pady=(2, 6))
        self.find_button = ttk.Button(cb, text="Auto Search", command=self.auto_find_na, style="Subtle.TButton")
        self.find_button.grid(row=2, column=0, sticky="ew", padx=(0, 4))
        self.connect_button = ttk.Button(cb, text="Connect", command=self.connect_pna)
        self.connect_button.grid(row=2, column=1, sticky="ew", padx=(0, 4))
        self.disconnect_button = ttk.Button(cb, text="Disconnect", command=self.disconnect_na, style="Subtle.TButton", state="disabled")
        self.disconnect_button.grid(row=2, column=2, sticky="ew")
        ttk.Separator(cb).grid(row=3, column=0, columnspan=3, sticky="ew", pady=7)
        ttk.Label(cb, textvariable=self.instrument_name, style="Value.TLabel").grid(row=4, column=0, columnspan=3, sticky="w")
        ttk.Label(cb, textvariable=self.instrument_address, style="Muted.TLabel").grid(row=5, column=0, columnspan=3, sticky="w")
        for column in range(3):
            cb.columnconfigure(column, weight=1)

        measurement = SectionFrame(control_row, "Sweep / Acquisition / Live")
        measurement.grid(row=0, column=1, sticky="nsew", padx=4)
        mb = measurement.body
        ttk.Label(mb, text="SWEEP PORTS", style="ControlLabel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Label(mb, text="INTERVAL (S)", style="ControlLabel.TLabel").grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(mb, text="KEEP", style="ControlLabel.TLabel").grid(row=0, column=2, sticky="w", padx=(8, 0))
        ttk.Combobox(mb, textvariable=self.pna_ports, values=["1", "2", "4"], width=7, state="readonly").grid(row=1, column=0, sticky="ew")
        ttk.Entry(mb, textvariable=self.live_interval, width=8).grid(row=1, column=1, sticky="ew", padx=(8, 0))
        ttk.Entry(mb, textvariable=self.live_keep, width=8).grid(row=1, column=2, sticky="ew", padx=(8, 0))
        self.capture_button = ttk.Button(mb, text="MEASURE", command=self.capture_pna, style="Primary.TButton")
        self.capture_button.grid(row=2, column=0, sticky="ew", pady=(9, 0))
        self.live_button = ttk.Button(mb, text="LIVE TRACE", command=self.start_live)
        self.live_button.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=(9, 0))
        self.stop_button = ttk.Button(mb, text="STOP", command=self.stop_live, style="Danger.TButton", state="disabled")
        self.stop_button.grid(row=2, column=2, sticky="ew", padx=(8, 0), pady=(9, 0))
        self.trace_setup_button = ttk.Button(
            mb,
            text="NA TRACE SETUP",
            command=self.configure_na_traces,
            style="Subtle.TButton",
        )
        self.trace_setup_button.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(7, 0))
        for column in range(3):
            mb.columnconfigure(column, weight=1)

        display = SectionFrame(control_row, "Display")
        display.grid(row=0, column=2, sticky="nsew", padx=(4, 0))
        db = display.body
        ttk.Label(db, text="SPLIT VIEW", style="ControlLabel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(db, from_=1, to=6, textvariable=self.split_count, width=7).grid(row=1, column=0, sticky="ew", pady=(2, 6))
        ttk.Button(db, text="Apply Layout", command=self.apply_split_view).grid(row=2, column=0, sticky="ew")
        ttk.Label(db, text="Double-click a plot to maximize or restore.", style="Muted.TLabel", wraplength=220).grid(row=3, column=0, sticky="w", pady=(8, 0))
        db.columnconfigure(0, weight=1)

        pane = ttk.Panedwindow(self.mk_trace_tab, orient="horizontal")
        pane.pack(fill="both", expand=True, padx=10)
        side = ttk.Frame(pane, style="Panel.TFrame", width=300, padding=8)
        self.plot_container = ttk.Frame(pane, style="Shell.TFrame")
        side.pack_propagate(False)
        self.plot_container.grid_propagate(False)
        pane.add(side, weight=0)
        pane.add(self.plot_container, weight=1)

        ttk.Label(side, text="TRACES", style="SectionTitle.TLabel").pack(anchor="w", pady=(0, 7))
        self.tree = ttk.Treeview(side, columns=("source", "visible", "ports"), show="tree headings", selectmode="extended")
        self.tree.heading("#0", text="Trace Alias")
        self.tree.heading("source", text="Source")
        self.tree.heading("visible", text="State")
        self.tree.heading("ports", text="Port")
        self.tree.column("#0", width=105, minwidth=80)
        self.tree.column("source", width=105, minwidth=80)
        self.tree.column("visible", width=95, anchor="center", stretch=False)
        self.tree.column("ports", width=40, anchor="center", stretch=False)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", lambda _event: self.toggle_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._set_active_from_selection())
        actions = ttk.Frame(side, style="Panel.TFrame", padding=(0, 8, 0, 0))
        actions.pack(fill="x")
        ttk.Button(actions, text="◉  Hide / Show", command=self.toggle_selected, style="Subtle.TButton").grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Button(actions, text="Delete", command=self.delete_selected, style="Subtle.TButton").grid(row=1, column=0, sticky="ew", pady=(5, 0), padx=(0, 3))
        ttk.Button(actions, text="Clear All", command=self.clear_all, style="Subtle.TButton").grid(row=1, column=1, sticky="ew", pady=(5, 0), padx=(3, 0))
        actions.columnconfigure(0, weight=1)
        actions.columnconfigure(1, weight=1)
        roles = ttk.Frame(side, style="Panel.TFrame", padding=(0, 4, 0, 0))
        roles.pack(fill="x")
        ttk.Checkbutton(roles, text="Active follows Latest", variable=self.auto_latest, command=self._toggle_auto_latest).grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Button(roles, text="Pin Golden Sample", command=self.pin_selected_reference, style="Subtle.TButton").grid(row=1, column=0, sticky="ew", padx=(0, 3))
        ttk.Button(roles, text="Load Golden Sample", command=self.choose_reference, style="Subtle.TButton").grid(row=1, column=1, sticky="ew", padx=(3, 0))
        ttk.Button(roles, text="Clear Golden Sample", command=self.unpin_reference, style="Subtle.TButton").grid(row=2, column=0, sticky="ew", pady=(5, 0), padx=(0, 3))
        ttk.Button(roles, text="Set Alias", command=self.rename_selected_display, style="Subtle.TButton").grid(row=2, column=1, sticky="ew", pady=(5, 0), padx=(3, 0))
        roles.columnconfigure(0, weight=1)
        roles.columnconfigure(1, weight=1)

        status_bar = ttk.Frame(self.mk_trace_tab, style="StatusBar.TFrame")
        status_bar.pack(fill="x", padx=10, pady=(5, 8))
        ttk.Label(status_bar, textvariable=self.status, style="Status.TLabel", anchor="w").pack(side="left", fill="x", expand=True)
        for variable in (self.watch_status, self.live_status, self.last_measurement):
            ttk.Separator(status_bar, orient="vertical").pack(side="left", fill="y", pady=4)
            ttk.Label(status_bar, textvariable=variable, style="Status.TLabel").pack(side="left")
        self.apply_split_view(persist=False)
        self.mkcal_panel = MKCalPanel(self.mk_cal_tab, self.settings_path.parent / "calsets")
        self.mkcal_panel.pack(fill="both", expand=True)

    def _load_settings(self) -> dict[str, object]:
        try:
            return json.loads(self.settings_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}

    def _save_na_settings(self, info: AnalyzerInfo) -> None:
        candidate_settings = deepcopy(self.settings)
        candidate_settings.update({"na_ip": info.host, "na_port": info.port, "idn": info.idn})
        candidate_settings["plotting_state"] = self.plotting_state.to_dict()
        try:
            self._write_settings(candidate_settings)
        except SettingsWriteError as exc:
            messagebox.showerror("Settings", str(exc), parent=self)
            return
        self.settings = candidate_settings

    def _remember_capture_name(self, value: str, ports: int) -> None:
        final_name = capture_file_name(value, ports)
        candidate_name = final_name[: -len(f".s{ports}p")]
        candidate_settings = deepcopy(self.settings)
        candidate_settings["last_capture_name"] = candidate_name
        candidate_settings["plotting_state"] = self.plotting_state.to_dict()
        try:
            self._write_settings(candidate_settings)
        except SettingsWriteError as exc:
            messagebox.showerror("Settings", str(exc), parent=self)
            return
        self.settings = candidate_settings
        self.last_capture_name = candidate_name

    def _write_settings(self, candidate_settings: dict[str, object]) -> None:
        temporary = self.settings_path.with_suffix(self.settings_path.suffix + ".tmp")
        stage = "settings validation"
        try:
            serialized = json.dumps(candidate_settings, indent=2, ensure_ascii=False)
            stage = "settings directory"
            self.settings_path.parent.mkdir(parents=True, exist_ok=True)
            stage = "temporary write"
            temporary.write_text(serialized, encoding="utf-8")
            stage = "atomic replace"
            temporary.replace(self.settings_path)
        except (OSError, TypeError, ValueError) as exc:
            if temporary.exists():
                try:
                    temporary.unlink()
                except OSError:
                    pass
            raise SettingsWriteError(f"{stage} failed: {exc}") from exc

    def _persist_plotting_candidate(
        self,
        candidate: PlottingState,
        *,
        parent=None,
        title: str = "Plot settings",
    ) -> bool:
        try:
            candidate.validate()
            candidate_settings = deepcopy(self.settings)
            candidate_settings["plotting_state"] = candidate.to_dict()
            self._write_settings(candidate_settings)
        except (PlotStateError, SettingsWriteError) as exc:
            messagebox.showerror(title, str(exc), parent=parent)
            return False
        self.settings = candidate_settings
        self.plotting_state = candidate
        self.auto_latest.set(candidate.auto_latest)
        self.split_count.set(str(candidate.split_count))
        for panel in self.plot_panels:
            panel.state = candidate.panel(panel.number, panel.default_parameter)
            dialog = panel.configuration_dialog
            if dialog is not None and dialog.winfo_exists():
                dialog.state = panel.state
        return True

    def _show_connected(self, info: AnalyzerInfo) -> None:
        name, serial = compact_idn(info.idn)
        self.na_connected = True
        self.instrument_name.set(name)
        detail = f"{info.host}:{info.port}"
        if serial:
            detail += f"  ·  S/N {serial}"
        self.instrument_address.set(detail)
        self.connection_indicator.set_state("connected")
        self._sync_instrument_buttons()

    def _sync_instrument_buttons(self) -> None:
        idle = self.instrument_operation == self.OP_IDLE
        continuous = self.instrument_operation == self.OP_CONTINUOUS
        self.find_button.configure(state="normal" if idle else "disabled")
        self.connect_button.configure(state="normal" if idle and not self.na_connected else "disabled")
        self.disconnect_button.configure(state="normal" if idle and self.na_connected else "disabled")
        self.capture_button.configure(state="normal" if idle else "disabled")
        self.live_button.configure(state="normal" if idle else "disabled")
        self.trace_setup_button.configure(state="normal" if idle else "disabled")
        self.stop_button.configure(state="normal" if continuous else "disabled")

    def _begin_instrument_operation(self, operation: str) -> bool:
        with self.instrument_lock:
            if self.instrument_operation != self.OP_IDLE:
                self.status.set(f"NA operation already active: {self.instrument_operation}")
                return False
            self.instrument_operation = operation
            self.operation_cancel.clear()
            self.instrument_terminal_failure = ""
        self._sync_instrument_buttons()
        return True

    def _set_instrument_operation(self, operation: str) -> None:
        with self.instrument_lock:
            self.instrument_operation = operation
        self._sync_instrument_buttons()

    def _finish_instrument_operation(self) -> None:
        with self.instrument_lock:
            if self.instrument_operation == self.OP_FAILED:
                return
            worker = self.instrument_thread
            if worker is not None and worker.is_alive():
                if not self.closing and self._worker_completion_after_id is None:
                    self._worker_completion_after_id = self.after(
                        self.WORKER_COMPLETION_MONITOR_MS,
                        self._monitor_instrument_worker_completion,
                    )
                return
            self.instrument_operation = self.OP_IDLE
        self.instrument_thread = None
        self._sync_instrument_buttons()

    def _monitor_instrument_worker_completion(self) -> None:
        self._worker_completion_after_id = None
        self._finish_instrument_operation()

    def _start_instrument_worker(self, target, args: tuple[object, ...]) -> None:
        try:
            worker = threading.Thread(target=target, args=args, daemon=False)
            self.instrument_thread = worker
            worker.start()
        except Exception:
            self._finish_instrument_operation()
            raise

    def _set_instrument_client(self, client: NaClient | None) -> None:
        with self.instrument_client_lock:
            self.instrument_client = client

    def disconnect_na(self) -> None:
        if self.instrument_operation != self.OP_IDLE:
            self.status.set(f"Cannot disconnect while {self.instrument_operation.lower()} is active.")
            return
        self.na_connected = False
        self.connection_indicator.set_state("disconnected")
        self.instrument_name.set("No instrument connected")
        self.instrument_address.set("—")
        self.pna_status.set("NA: 연결 해제")
        self._sync_instrument_buttons()
        self.status.set("NA connection released. Address is retained for quick reconnect.")

    def parameter_values(self) -> list[str]:
        available: set[str] = set()
        for path, trace in self.traces.items():
            if not self.trace_is_renderable(path):
                continue
            for row in range(trace.data.ports):
                for column in range(trace.data.ports):
                    values = trace.data.s[:, row, column]
                    if np.isfinite(values.real).any() and np.isfinite(values.imag).any():
                        available.add(f"S{row + 1}{column + 1}")
        return sorted(available) if available else ["S11"]

    def apply_split_view(self, *, persist: bool = True) -> None:
        try:
            count = int(self.split_count.get())
            if count < 1 or count > 6:
                raise ValueError
        except ValueError:
            messagebox.showerror("분할 화면 오류", "분할 개수는 1~6으로 입력하세요.")
            return
        if persist:
            candidate = deepcopy(self.plotting_state)
            candidate.split_count = count
            if not self._persist_plotting_candidate(candidate, parent=self, title="Split view"):
                self.split_count.set(str(self.plotting_state.split_count))
                return
        else:
            self.plotting_state.split_count = count
        for panel in self.plot_panels:
            panel.destroy()
        self.plot_panels.clear()
        self.maximized_panel = None
        defaults = ["S11", "S21", "S12", "S22", "S33", "S44"]
        for index in range(count):
            self.plot_panels.append(PlotPanel(self, index + 1, defaults[index]))
        self._layout_panels()

    def _layout_panels(self) -> None:
        count = len(self.plot_panels)
        columns = 1 if count == 1 else (2 if count <= 4 else 3)
        rows = math.ceil(count / columns)
        for row in range(3):
            self.plot_container.rowconfigure(row, weight=1 if row < rows else 0)
        for column in range(3):
            self.plot_container.columnconfigure(column, weight=1 if column < columns else 0)
        for index, panel in enumerate(self.plot_panels):
            panel.grid(
                row=index // columns,
                column=index % columns,
                rowspan=1,
                columnspan=1,
                sticky="nsew",
                padx=2,
                pady=2,
            )

    def toggle_panel_maximize(self, panel: PlotPanel) -> None:
        if self.maximized_panel is panel:
            self.maximized_panel = None
            self._layout_panels()
            self.status.set(f"View {panel.number}: 분할 화면 복원")
            return
        self.maximized_panel = panel
        for item in self.plot_panels:
            item.grid_remove()
        for row in range(3):
            self.plot_container.rowconfigure(row, weight=1 if row == 0 else 0)
        for column in range(3):
            self.plot_container.columnconfigure(column, weight=1 if column == 0 else 0)
        panel.grid(row=0, column=0, rowspan=3, columnspan=3, sticky="nsew", padx=2, pady=2)
        self.status.set(f"View {panel.number}: 최대화 (다시 더블클릭하면 복원)")

    def redraw_all(self) -> None:
        self._refresh_trace_states()
        for panel in self.plot_panels:
            panel.redraw()

    def update_parameters(self) -> None:
        values = self.parameter_values()
        for panel in self.plot_panels:
            panel.update_parameter_values(values, persist=False)

    def choose_folder(self) -> None:
        selected = filedialog.askdirectory(title="MKTrace 저장/감시 폴더 선택")
        if not selected:
            return
        folder = Path(selected).expanduser().resolve(strict=False)
        candidate = deepcopy(self.plotting_state)
        roles_changed = False
        for attribute in ("reference_path", "active_path"):
            identity = getattr(candidate, attribute)
            if identity and Path(identity).expanduser().resolve(strict=False).parent != folder:
                setattr(candidate, attribute, None)
                roles_changed = True
        if roles_changed and not self._persist_plotting_candidate(candidate, title="Work folder"):
            return

        self.watch_folder = folder
        self.folder_label.configure(text=str(self.watch_folder))
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.traces.clear()
        self.file_state.clear()
        self.pending.clear()
        self._refresh_trace_states()
        self.update_parameters()
        self.redraw_all()
        self.status.set(f"감시 중: {self.watch_folder}")
        self.watch_status.set("Watch active")
        self._scan_folder()
        self._restore_plotting_trace_roles()

    def _poll_folder(self) -> None:
        if self.closing:
            return
        if self.watch_folder:
            self._scan_folder()
        self._poll_after_id = self.after(self.POLL_MS, self._poll_folder)

    def connect_pna(self) -> None:
        if not self.pna_ip.get().strip():
            self.auto_find_na()
            return
        if not self._begin_instrument_operation(self.OP_CONNECTING):
            return
        self.pna_status.set("NA: 연결 확인 중...")
        self.connection_indicator.set_state("searching")
        self._start_instrument_worker(self._connect_worker, (self.pna_ip.get(), self.na_port))

    def _connect_worker(self, host: str, preferred_port: int) -> None:
        last_error: Exception | None = None
        for port in dict.fromkeys((preferred_port, 5025, 5125)):
            if self.operation_cancel.is_set():
                return
            client = NaClient(host, port)
            self._set_instrument_client(client)
            try:
                idn = client.identify(cancel_event=self.operation_cancel)
                if not is_supported_analyzer(idn):
                    raise ConnectionError(f"지원하지 않는 SCPI 장비입니다: {idn}")
                self.events.put(("connected", AnalyzerInfo(host, port, idn, analyzer_vendor(idn))))
                return
            except Exception as exc:
                last_error = exc
            finally:
                self._set_instrument_client(None)
            if self.operation_cancel.is_set():
                return
        if not self.operation_cancel.is_set():
            self.events.put(("error", f"NA 연결 실패: {last_error}"))

    def auto_find_na(self) -> None:
        if not self._begin_instrument_operation(self.OP_DISCOVERING):
            return
        self.pna_status.set("NA: 유선 LAN 자동 검색 중...")
        self.connection_indicator.set_state("searching")
        self.instrument_name.set("Searching wired LAN…")
        self.instrument_address.set("Keysight PNA / R&S ZVA")
        preferred = [self.pna_ip.get().strip()] if self.pna_ip.get().strip() else []
        self._start_instrument_worker(self._discover_worker, (preferred,))

    def _discover_worker(self, preferred: list[str]) -> None:
        try:
            found = discover_analyzers(preferred, cancel_event=self.operation_cancel)
            if not found:
                raise ConnectionError("유선 LAN에서 Keysight PNA 또는 R&S ZVA를 찾지 못했습니다.")
            self.events.put(("discovered", found[0]))
        except Exception as exc:
            if not self.operation_cancel.is_set():
                self.events.put(("discover_error", str(exc)))

    def configure_na_traces(self) -> None:
        host = self.pna_ip.get().strip()
        if not host:
            messagebox.showerror("NA Trace Setup", "Enter the analyzer address before configuring measurements.")
            return
        if not self._begin_instrument_operation(self.OP_CONFIGURING):
            return
        ports = int(self.pna_ports.get())
        required = ", ".join(
            f"S{output_port}{input_port}"
            for input_port in range(1, ports + 1)
            for output_port in range(1, ports + 1)
        )
        confirmed = messagebox.askyesno(
            "NA Trace Setup",
            f"Add any missing {ports}-port S-parameter measurements on the active Keysight channel?\n\n"
            f"Required: {required}\n\n"
            "Existing measurements are preserved. Frequency, power, IFBW, correction, calibration, "
            "and front-panel window layout are not changed. A partial failure rolls back only "
            "measurements created by this operation.",
            parent=self,
        )
        if not confirmed:
            self._finish_instrument_operation()
            self.status.set("NA trace setup cancelled before analyzer changes.")
            return
        self.pna_status.set("NA: reading measurement catalog")
        self._start_instrument_worker(
            self._configure_trace_worker,
            (host, self.na_port, ports),
        )

    def _configure_trace_worker(self, host: str, port: int, ports: int) -> None:
        client = NaClient(host, port)
        self._set_instrument_client(client)
        try:
            progress = lambda stage: self.events.put(("trace_setup_progress", stage))
            result = client.configure_measurements(
                ports,
                progress=progress,
                cancel_event=self.operation_cancel,
            )
            if not self.operation_cancel.is_set():
                self.events.put(("trace_setup_complete", result))
        except AnalyzerStateRestorationError as exc:
            message = f"NA trace setup failed and analyzer state restoration also failed: {exc}"
            self._record_restoration_failure(message)
            self.events.put(("trace_setup_restoration_error", message))
        except Exception as exc:
            if not self.operation_cancel.is_set():
                self.events.put(("trace_setup_error", str(exc)))
        finally:
            self._set_instrument_client(None)

    def capture_pna(self) -> None:
        if not self.pna_ip.get().strip():
            self.auto_find_na()
            return
        if not self.watch_folder:
            self.choose_folder()
        if not self.watch_folder:
            return
        ports = int(self.pna_ports.get())
        if not self._begin_instrument_operation(self.OP_CAPTURING):
            return
        try:
            dialog = MeasurementNameDialog(self, self.watch_folder, ports, self.last_capture_name)
            self.wait_window(dialog)
        except Exception:
            self._finish_instrument_operation()
            raise
        if dialog.result is None:
            self._finish_instrument_operation()
            self.status.set("Measurement cancelled before capture.")
            return
        self._remember_capture_name(dialog.result, ports)
        self.pna_status.set("NA: Sweep / Touchstone 수신 중...")
        args = (self.pna_ip.get(), self.na_port, self.watch_folder, ports, dialog.result)
        self._start_instrument_worker(self._capture_worker, args)

    def _capture_worker(self, host: str, port: int, folder: Path, ports: int, file_name: str | None = None) -> None:
        client = NaClient(host, port)
        self._set_instrument_client(client)
        try:
            progress = lambda stage: self.events.put(("capture_progress", stage))
            result = client.capture(
                folder,
                ports,
                file_name,
                progress,
                cancel_event=self.operation_cancel,
            )
            if not self.operation_cancel.is_set():
                self.events.put(("captured", result))
            if result.restoration_warnings:
                message = "NA state restoration failed after capture: " + "; ".join(result.restoration_warnings)
                self._record_restoration_failure(message)
                self.events.put(("restoration_error", message))
        except AnalyzerStateRestorationError as exc:
            message = f"NA state restoration failed after capture termination: {exc}"
            self._record_restoration_failure(message)
            self.events.put(("restoration_error", message))
        except Exception as exc:
            if not self.operation_cancel.is_set():
                self.events.put(("error", f"NA 측정 실패: {exc}"))
        finally:
            self._set_instrument_client(None)

    def start_live(self) -> None:
        if self.live_running:
            return
        if not self.pna_ip.get().strip():
            self.auto_find_na()
            return
        if not self.watch_folder:
            self.choose_folder()
        if not self.watch_folder:
            return
        try:
            interval = float(self.live_interval.get())
            keep = int(self.live_keep.get())
            if interval < 0.2 or keep < 1 or keep > 100:
                raise ValueError
        except ValueError:
            messagebox.showerror("연속 측정 설정 오류", "Interval은 0.2초 이상, Keep은 1~100으로 입력하세요.")
            return
        if not self._begin_instrument_operation(self.OP_CONTINUOUS):
            return
        self.live_running = True
        self.live_stop.clear()
        self.live_terminal_error = ""
        self.live_status.set("Continuous active")
        args = (self.pna_ip.get(), self.na_port, self.watch_folder, int(self.pna_ports.get()), interval, keep)
        self._start_instrument_worker(self._live_worker, args)

    def stop_live(self) -> None:
        if self.live_running and self.instrument_operation == self.OP_CONTINUOUS:
            self.live_stop.set()
            self.operation_cancel.set()
            self._set_instrument_operation(self.OP_STOPPING)
            self.pna_status.set("NA: 현재 측정 완료 후 정지...")
            self.live_status.set("Continuous stopping…")
            if self._stop_abort_after_id is None:
                self._stop_abort_after_id = self.after(
                    self.STOP_RESTORE_GRACE_MS,
                    self._abort_stopping_session,
                )

    def _abort_stopping_session(self) -> None:
        worker = self.instrument_thread
        if self.instrument_operation != self.OP_STOPPING or worker is None or not worker.is_alive():
            self._stop_abort_after_id = None
            return
        with self.instrument_client_lock:
            client = self.instrument_client
        if client is not None:
            try:
                client.abort_active_session()
            except Exception as exc:
                self._stop_abort_after_id = None
                self._set_worker_failure(f"STOP failed while aborting the active socket: {exc}")
                return
            self.pna_status.set("NA: STOP timeout - active socket closed")
        worker.join(timeout=self.STOP_ABORT_JOIN_SECONDS)
        if worker.is_alive():
            self._stop_abort_after_id = None
            self._set_worker_failure(
                "STOP failed: analyzer worker did not terminate after socket abort. "
                "Do not start another instrument operation."
            )
            return
        self._stop_abort_after_id = None

    def _record_restoration_failure(self, message: str) -> None:
        with self.instrument_lock:
            self.instrument_terminal_failure = message

    def _set_persistent_instrument_failure(self, message: str, *, title: str, pna_status: str) -> None:
        with self.instrument_lock:
            duplicate = self.instrument_operation == self.OP_FAILED and self.live_terminal_error == message
            self.instrument_operation = self.OP_FAILED
            self.instrument_terminal_failure = message
        self.live_terminal_error = message
        self.status.set(message)
        self.pna_status.set(pna_status)
        self.live_status.set("Continuous failed")
        self.connection_indicator.set_state("error")
        self._sync_instrument_buttons()
        if not duplicate:
            messagebox.showerror(title, message)
        worker = self.instrument_thread
        if worker is not None and worker.is_alive() and self._worker_monitor_after_id is None:
            self._worker_monitor_after_id = self.after(
                self.FAILED_WORKER_MONITOR_MS,
                self._monitor_failed_worker,
            )
        elif worker is not None and not worker.is_alive():
            self.instrument_thread = None

    def _set_worker_failure(self, message: str) -> None:
        self._set_persistent_instrument_failure(
            message,
            title="NA worker termination failure",
            pna_status="NA: worker termination failure",
        )

    def _set_restoration_failure(self, message: str) -> None:
        self._set_persistent_instrument_failure(
            message,
            title="NA state restoration failure",
            pna_status="NA: state restoration failure",
        )

    def _monitor_failed_worker(self) -> None:
        self._worker_monitor_after_id = None
        worker = self.instrument_thread
        if worker is not None and worker.is_alive():
            self._worker_monitor_after_id = self.after(
                self.FAILED_WORKER_MONITOR_MS,
                self._monitor_failed_worker,
            )
            return
        if worker is not None:
            self.instrument_thread = None
        self.status.set(
            self.live_terminal_error + " Worker has now terminated; restart the application before reconnecting."
        )

    def _live_worker(self, host: str, port: int, folder: Path, ports: int, interval: float, keep: int) -> None:
        count = 0
        client = NaClient(host, port)
        self._set_instrument_client(client)
        try:
            while not self.live_stop.is_set():
                capture_number = count + 1
                progress = lambda stage, number=capture_number: self.events.put(
                    ("live_progress", (number, stage))
                )
                result = client.capture(
                    folder,
                    ports,
                    progress=progress,
                    cancel_event=self.operation_cancel,
                )
                cancelled = self.operation_cancel.is_set()
                if not cancelled:
                    count += 1
                    self.events.put(("live_captured", (count, result, keep)))
                if result.restoration_warnings:
                    message = "Continuous capture stopped with NA state restoration failure: " + "; ".join(
                        result.restoration_warnings
                    )
                    self._record_restoration_failure(message)
                    self.events.put(("live_restoration_error", message))
                    break
                if cancelled:
                    break
                if self.live_stop.wait(interval):
                    break
        except AnalyzerStateRestorationError as exc:
            message = f"Continuous capture stopped with NA state restoration failure: {exc}"
            self._record_restoration_failure(message)
            self.events.put(("live_restoration_error", message))
        except Exception as exc:
            if not self.operation_cancel.is_set():
                self.events.put(("live_error", f"연속 측정 실패: {exc}"))
        finally:
            self._set_instrument_client(None)
            self.events.put(("live_stopped", count))

    def _finish_live_ui(self) -> None:
        if self._stop_abort_after_id is not None:
            try:
                self.after_cancel(self._stop_abort_after_id)
            except tk.TclError:
                pass
            self._stop_abort_after_id = None
        self.live_running = False
        failed = self.instrument_operation == self.OP_FAILED
        self.live_status.set("Continuous failed" if failed else "Continuous idle")
        self._finish_instrument_operation()

    def _trim_traces(self, keep: int) -> None:
        ordered = sorted(self.traces, key=lambda path: path.stat().st_mtime_ns if path.exists() else 0)
        protected = {
            path
            for path in (
                self._path_for_identity(self.plotting_state.reference_path),
                self._path_for_identity(self.plotting_state.active_path),
            )
            if path is not None
        }
        removable = [path for path in ordered if path not in protected]
        excess = max(0, len(self.traces) - max(keep, len(protected)))
        for path in removable[:excess]:
            self.traces.pop(path, None)
            if self.tree.exists(str(path)):
                self.tree.delete(str(path))
        self._refresh_trace_states()
        self.update_parameters()
        self.redraw_all()

    def _path_for_identity(self, identity: str | None) -> Path | None:
        if not identity:
            return None
        return next((path for path in self.traces if trace_identity(path) == identity), None)

    def _is_active_folder_trace(self, path: Path | str) -> bool:
        if self.watch_folder is None:
            return False
        resolved = Path(path).expanduser().resolve(strict=False)
        folder = self.watch_folder.expanduser().resolve(strict=False)
        return resolved.parent == folder

    def trace_render_issue(self, path: Path) -> str | None:
        if not self._is_active_folder_trace(path):
            return "outside active work folder"
        trace = self.traces.get(path)
        if trace is None:
            return "not loaded"
        if not path.exists():
            return "missing source file"
        return trace.validation_error

    def trace_is_renderable(self, path: Path) -> bool:
        return self.trace_render_issue(path) is None

    def latest_trace_path(self) -> Path | None:
        candidates = [path for path in self.traces if self.trace_is_renderable(path)]
        return max(
            candidates,
            key=lambda path: path.stat().st_mtime_ns,
            default=None,
        )

    def role_trace_path(self, role: str) -> Path | None:
        if role == "Latest":
            return self.latest_trace_path()
        if role == "Reference":
            path = self._path_for_identity(self.plotting_state.reference_path)
            return path if path is not None and self.trace_is_renderable(path) else None
        if role == "Active":
            path = self._path_for_identity(self.plotting_state.active_path)
            return path if path is not None and self.trace_is_renderable(path) else None
        return None

    def role_trace_diagnostic(self, role: str) -> str:
        identity = {
            "Reference": self.plotting_state.reference_path,
            "Active": self.plotting_state.active_path,
        }.get(role)
        label = ui_role_label(role)
        if role == "Latest":
            return "Marker target Latest trace is unavailable."
        if not identity:
            return f"Marker target {label} trace is not selected."
        path = self._path_for_identity(identity)
        if path is None:
            candidate = Path(identity)
            issue = "missing" if not candidate.exists() else "not loaded or invalid"
            return f"Marker target {label} is {issue}: {candidate}"
        issue = self.trace_render_issue(path) or "unavailable"
        return f"Marker target {label} is {issue}: {path}"

    def _restore_plotting_trace_roles(self) -> None:
        if self.watch_folder is None:
            return
        requested = [
            ("Reference", self.plotting_state.reference_path),
            ("Active", self.plotting_state.active_path),
        ]
        failures = []
        loaded = set()
        for role, identity in requested:
            if not identity or identity in loaded:
                continue
            path = Path(identity)
            label = ui_role_label(role)
            if not self._is_active_folder_trace(path):
                failures.append(f"{label} is outside the active work folder: {path}; no substitute was chosen")
                continue
            if not path.exists():
                failures.append(f"{label} missing: {path}; no substitute was chosen")
                continue
            if not self._load_path(path):
                failures.append(f"{label} corrupt or unsupported: {path}; no substitute was chosen")
                continue
            loaded.add(identity)
        if failures:
            self.status.set(" | ".join(failures))

    def _toggle_auto_latest(self) -> None:
        candidate = deepcopy(self.plotting_state)
        candidate.auto_latest = bool(self.auto_latest.get())
        if candidate.auto_latest:
            latest = self.latest_trace_path()
            if latest is not None:
                candidate.set_active(latest)
        if not self._persist_plotting_candidate(candidate, title="Active trace"):
            self.auto_latest.set(self.plotting_state.auto_latest)
            return
        self._refresh_trace_states()
        self.redraw_all()

    def _set_active_from_selection(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        path = Path(selection[-1])
        if path not in self.traces or not self.trace_is_renderable(path):
            return
        candidate = deepcopy(self.plotting_state)
        candidate.set_active(path)
        if candidate.auto_latest and path != self.latest_trace_path():
            candidate.auto_latest = False
        if not self._persist_plotting_candidate(candidate, title="Active trace"):
            return
        self._refresh_trace_states()
        self.redraw_all()

    def pin_selected_reference(self) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showerror("Golden Sample", "Select one loaded trace to pin as Golden Sample.")
            return
        if len(selection) != 1:
            messagebox.showerror("Golden Sample", "Golden Sample requires exactly one trace selection.")
            return
        path = Path(selection[0])
        if path not in self.traces or not self.trace_is_renderable(path):
            messagebox.showerror("Golden Sample", f"Trace is not an eligible loaded Golden Sample: {path}")
            return
        candidate = deepcopy(self.plotting_state)
        candidate.pin_reference(path)
        if not self._persist_plotting_candidate(candidate, title="Golden Sample"):
            return
        self._refresh_trace_states()
        self.redraw_all()
        self.status.set(f"Golden Sample pinned: {path.name} | {path}")

    def choose_reference(self) -> None:
        selected = filedialog.askopenfilename(
            title="Select Golden Sample trace",
            initialdir=str(self.watch_folder) if self.watch_folder else None,
            filetypes=[("Supported traces", "*.s1p *.s2p *.s4p *.csv")],
        )
        if not selected:
            return
        path = Path(selected).expanduser().resolve(strict=False)
        if not self._is_active_folder_trace(path):
            messagebox.showerror(
                "Golden Sample",
                f"Golden Sample must be a direct child of the active work folder:\n{path}",
            )
            return
        if path.suffix.lower() not in SUPPORTED:
            messagebox.showerror("Golden Sample", f"Unsupported Golden Sample type: {path.suffix}")
            return
        try:
            data = load_measurement(path)
        except Exception as exc:
            messagebox.showerror("Golden Sample", f"Golden Sample failed validation and was not pinned:\n{path}\n\n{exc}")
            return
        candidate = self._candidate_for_loaded_path(path)
        candidate.pin_reference(path)
        if not self._persist_plotting_candidate(candidate, title="Golden Sample"):
            return
        self._commit_loaded_trace(path, data)
        self.status.set(f"Golden Sample pinned: {path.name} | {path}")

    def unpin_reference(self) -> None:
        candidate = deepcopy(self.plotting_state)
        candidate.reference_path = None
        if not self._persist_plotting_candidate(candidate, title="Golden Sample"):
            return
        self._refresh_trace_states()
        self.redraw_all()
        self.status.set("Golden Sample cleared. Latest and Active roles are unchanged.")

    def rename_selected_display(self) -> None:
        selection = self.tree.selection()
        if len(selection) != 1:
            messagebox.showerror("Display name", "Select exactly one trace to rename in the app.")
            return
        path = Path(selection[0])
        current = self.plotting_state.alias_for(path) or ""
        alias = simpledialog.askstring(
            "Rename Display Name",
            "Enter an in-app alias. Leave blank to restore the source file name.\nThe source file is never renamed.",
            initialvalue=current,
            parent=self,
        )
        if alias is None:
            return
        conflicts = self.plotting_state.alias_conflicts(path, alias)
        candidate = deepcopy(self.plotting_state)
        duplicate = candidate.set_alias(path, alias)
        if not self._persist_plotting_candidate(candidate, title="Trace alias"):
            return
        self._refresh_trace_states()
        self.redraw_all()
        if duplicate:
            conflict_paths = [
                str(self._path_for_identity(identity) or Path(identity))
                for identity in conflicts
            ]
            messagebox.showwarning(
                "Duplicate display name",
                "That alias is already used by distinct trace identities:\n"
                + "\n".join(conflict_paths + [str(path)])
                + "\n\nEach trace remains bound to its resolved path; the source files are unchanged.",
            )

    def _refresh_trace_states(self) -> None:
        latest = self.latest_trace_path()
        loaded_reference = self._path_for_identity(self.plotting_state.reference_path)
        reference = self.role_trace_path("Reference")
        active = self.role_trace_path("Active")
        for path, trace in self.traces.items():
            item = str(path)
            if not self.tree.exists(item):
                continue
            roles = []
            if path == latest:
                roles.append("Latest")
            if path == reference:
                roles.append("Golden Sample")
            if path == active:
                roles.append("Active")
            issue = self.trace_render_issue(path)
            if issue is not None:
                category = "Missing" if issue == "missing source file" else "Corrupt"
                state = "/".join(roles + [category]) if roles else category
            else:
                state = "Hidden" if not trace.visible else ("/".join(roles) or "Visible")
            self.tree.set(item, "visible", state)
            self.tree.set(item, "source", self.plotting_state.source_name(path))
            self.tree.item(item, text=self.plotting_state.primary_name(path))
        if loaded_reference is not None:
            issue = self.trace_render_issue(loaded_reference)
            if issue is not None:
                self.status.set(
                    f"Golden Sample {issue}: {loaded_reference}. Pinned identity retained; rendering and markers are disabled."
                )

    def _process_events(self) -> None:
        if self.closing:
            return
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "trace_setup_progress":
                self.pna_status.set(f"NA: {payload}")
                self.status.set(str(payload))
            elif kind == "trace_setup_complete":
                self._finish_instrument_operation()
                result = payload
                assert isinstance(result, MeasurementSetupResult)
                if result.created_measurements:
                    created = ", ".join(parameter for _name, parameter in result.created_measurements)
                    message = (
                        f"NA channel {result.channel} measurements ready. Added: {created}. "
                        "Existing measurements and front-panel layout were preserved."
                    )
                else:
                    message = (
                        f"NA channel {result.channel} already contains the complete "
                        f"{len(result.required_parameters)}-measurement matrix."
                    )
                self.pna_status.set("NA: trace setup complete")
                self.status.set(message)
            elif kind == "trace_setup_error":
                self._finish_instrument_operation()
                self.pna_status.set("NA: trace setup failed")
                self.status.set(f"NA trace setup failed: {payload}")
                messagebox.showerror("NA Trace Setup", str(payload), parent=self)
            elif kind == "trace_setup_restoration_error":
                self._set_restoration_failure(str(payload))
            elif kind == "connected":
                self._finish_instrument_operation()
                info = payload
                assert isinstance(info, AnalyzerInfo)
                self.pna_ip.set(info.host)
                self.na_port = info.port
                self._save_na_settings(info)
                self._show_connected(info)
                self.pna_status.set(f"NA: {compact_idn(info.idn)[0]}")
                self.status.set(f"NA SCPI connection established ({info.host}:{info.port})")
            elif kind == "discovered":
                self._finish_instrument_operation()
                info = payload
                assert isinstance(info, AnalyzerInfo)
                self.pna_ip.set(info.host)
                self.na_port = info.port
                self._save_na_settings(info)
                self._show_connected(info)
                self.pna_status.set(f"NA: {compact_idn(info.idn)[0]}")
                self.status.set(f"NA auto-discovery complete ({info.host}:{info.port})")
            elif kind == "discover_error":
                self._finish_instrument_operation()
                self.na_connected = False
                self._sync_instrument_buttons()
                self.connection_indicator.set_state("error")
                self.instrument_name.set("No analyzer found")
                self.instrument_address.set("Check the wired LAN connection or enter an address")
                self.pna_status.set("NA: discovery failed")
                self.status.set(str(payload))
            elif kind == "capture_progress":
                self.pna_status.set(f"NA: {payload}")
                self.status.set(str(payload))
            elif kind == "live_progress":
                count, stage = payload
                self.pna_status.set(f"NA: Live #{count} - {stage}")
                self.status.set(f"Continuous measurement #{count}: {stage}")
            elif kind in {"captured", "live_captured"}:
                if kind == "captured":
                    result = payload
                    keep = None
                    self._finish_instrument_operation()
                else:
                    count, result, keep = payload
                assert isinstance(result, CaptureResult)
                self.file_state[result.path] = (result.path.stat().st_size, result.path.stat().st_mtime_ns)
                self.pending[result.path] = 1
                self._load_path(result.path)
                self.last_measurement.set(f"Last measurement: {datetime.now():%H:%M:%S}")
                if keep is not None:
                    self._trim_traces(int(keep))
                    warning = " | Correction OFF" if result.correction_warning else ""
                    if result.restoration_warnings:
                        warning += " | State restore warning"
                        self.live_terminal_error = "NA state restoration warning: " + "; ".join(
                            result.restoration_warnings
                        )
                        self.status.set(self.live_terminal_error)
                    self.pna_status.set(f"NA: Live #{count}{warning}")
                elif result.restoration_warnings:
                    detail = "\n".join(result.restoration_warnings)
                    self.pna_status.set("NA: Complete | State restore warning")
                    self.status.set(f"Measurement saved with NA state restoration warning: {result.path.name}")
                    messagebox.showwarning("NA 상태 복원 경고", detail)
                elif result.correction_warning:
                    self.pna_status.set("NA: Complete | Correction OFF")
                    self.status.set("측정 완료 - 주의: PNA Correction이 OFF입니다.")
                else:
                    self.pna_status.set("NA: Complete")
                    self.status.set(f"Measurement saved: {result.path.name}")
            elif kind == "live_error":
                self.live_terminal_error = str(payload)
                self.pna_status.set("NA: 연속 측정 오류")
                self.status.set(self.live_terminal_error)
                messagebox.showerror("NA 오류", str(payload))
            elif kind in {"restoration_error", "live_restoration_error"}:
                self._set_restoration_failure(str(payload))
            elif kind == "live_stopped":
                self._finish_live_ui()
                if self.instrument_operation == self.OP_FAILED:
                    self.status.set(self.live_terminal_error)
                elif self.live_terminal_error:
                    self.pna_status.set("NA: stopped with persistent error")
                    self.status.set(self.live_terminal_error)
                elif "오류" not in self.pna_status.get():
                    self.pna_status.set(f"NA: 연속 측정 정지 ({int(payload)} captures)")
            else:
                self._finish_instrument_operation()
                self.pna_status.set("NA: 오류")
                self.status.set(str(payload))
                if str(payload).startswith("NA 연결 실패"):
                    self.na_connected = False
                    self.connection_indicator.set_state("error")
                    self.instrument_name.set("Connection failed")
                    self.instrument_address.set(self.pna_ip.get().strip() or "—")
                    self.disconnect_button.configure(state="disabled")
                messagebox.showerror("NA 오류", str(payload))
        if not self.closing:
            self._event_after_id = self.after(100, self._process_events)

    def _scan_folder(self) -> None:
        try:
            candidates = [path for path in self.watch_folder.iterdir() if path.is_file() and path.suffix.lower() in SUPPORTED]
        except OSError as exc:
            self.status.set(f"폴더 읽기 실패: {exc}")
            return
        for path in sorted(candidates, key=lambda item: item.stat().st_mtime_ns):
            try:
                stat = path.stat()
            except OSError:
                continue
            state = (stat.st_size, stat.st_mtime_ns)
            if self.file_state.get(path) == state:
                self.pending[path] = self.pending.get(path, 0) + 1
            else:
                self.file_state[path] = state
                self.pending[path] = 0
            if self.pending[path] == self.STABLE_POLLS:
                self._load_path(path)

    def _load_path(self, path: Path) -> bool:
        path = path.expanduser().resolve(strict=False)
        if not self._is_active_folder_trace(path):
            self.status.set(f"Load blocked - trace is outside the active work folder: {path}")
            return False
        try:
            data = load_measurement(path)
        except Exception as exc:
            existing = self.traces.get(path)
            if existing is not None:
                existing.validation_error = f"corrupt or unsupported payload ({exc})"
                self._refresh_trace_states()
                self.update_parameters()
                self.redraw_all()
            self.status.set(
                f"Load failed - {path.name}: {exc}. Any pinned identity is retained but cannot render."
            )
            return False
        candidate = self._candidate_for_loaded_path(path)
        if candidate.to_dict() != self.plotting_state.to_dict():
            if not self._persist_plotting_candidate(candidate, title="Active trace"):
                return False
        self._commit_loaded_trace(path, data)
        return True

    def _candidate_for_loaded_path(self, path: Path) -> PlottingState:
        candidate = deepcopy(self.plotting_state)
        if candidate.auto_latest:
            candidates = [
                candidate_path
                for candidate_path in self.traces
                if self.trace_is_renderable(candidate_path) and candidate_path != path
            ]
            candidates.append(path)
            latest = max(candidates, key=lambda candidate_path: candidate_path.stat().st_mtime_ns)
            candidate.set_active(latest)
        return candidate

    def _commit_loaded_trace(self, path: Path, data: TouchstoneData) -> None:
        existing = self.traces.get(path)
        if existing is None:
            self.traces[path] = Trace(data)
            self.tree.insert(
                "",
                "end",
                iid=str(path),
                text=self.plotting_state.primary_name(path),
                values=(self.plotting_state.source_name(path), "Visible", data.ports),
            )
            self.tree.selection_set(str(path))
            action = "로드 완료"
        else:
            existing.data = data
            existing.validation_error = None
            if self.tree.exists(str(path)):
                self.tree.set(str(path), "ports", data.ports)
            action = "다시 로드 완료"
        self._refresh_trace_states()
        self.update_parameters()
        self.status.set(f"{action}: {path.name} ({len(data.frequency_hz)} points)")
        self.redraw_all()

    def toggle_selected(self) -> None:
        for item in self.tree.selection():
            trace = self.traces.get(Path(item))
            if trace:
                trace.visible = not trace.visible
        self._refresh_trace_states()
        self.redraw_all()

    def delete_selected(self) -> None:
        for item in list(self.tree.selection()):
            self.traces.pop(Path(item), None)
            self.tree.delete(item)
        self._refresh_trace_states()
        self.update_parameters()
        self.redraw_all()
        self.status.set("선택 Trace를 목록에서 삭제했습니다. 원본 파일은 유지됩니다.")

    def clear_all(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.traces.clear()
        self._refresh_trace_states()
        self.update_parameters()
        self.redraw_all()
        self.status.set("모든 Trace를 지웠습니다. 새 파일 감시는 계속됩니다.")

    def _on_close(self) -> None:
        if self.closing:
            return
        self.closing = True
        self.live_stop.set()
        self.operation_cancel.set()
        worker = self.instrument_thread
        worker_was_active = worker is not None and worker.is_alive() and worker is not threading.current_thread()
        if worker_was_active:
            # Give the capture worker a bounded chance to complete its finally
            # block and restore analyzer state before the transport is closed.
            worker.join(timeout=self.SHUTDOWN_RESTORE_GRACE_SECONDS)
            if worker.is_alive():
                with self.instrument_client_lock:
                    client = self.instrument_client
                abort_error: Exception | None = None
                if client is not None:
                    try:
                        client.abort_active_session()
                    except Exception as exc:
                        abort_error = exc
                worker.join(timeout=self.SHUTDOWN_ABORT_JOIN_SECONDS)
                if worker.is_alive():
                    self.closing = False
                    self._set_worker_failure(
                        "Shutdown blocked: analyzer worker did not terminate after cancellation and socket abort."
                    )
                    return
                if abort_error is not None:
                    self.closing = False
                    self._set_worker_failure(f"Shutdown socket abort failed: {abort_error}")
                    return
        terminal_failure = self.instrument_terminal_failure
        failure_already_surfaced = (
            bool(terminal_failure)
            and self.instrument_operation == self.OP_FAILED
            and self.live_terminal_error == terminal_failure
        )
        if terminal_failure and not failure_already_surfaced:
            # A worker can terminate and queue its restoration-error event before
            # the UI event loop handles it. The recorded production-path failure
            # must be surfaced before this close attempt is allowed to destroy UI.
            self.closing = False
            self._set_restoration_failure(terminal_failure)
            return
        # Once this exact failure is already visible/latching FAILED, a later
        # explicit close is permitted. The recorded failure is never cleared.
        if worker is not None and not worker.is_alive():
            self.instrument_thread = None
        for callback_id in (
            self._poll_after_id,
            self._event_after_id,
            self._stop_abort_after_id,
            self._worker_monitor_after_id,
            self._worker_completion_after_id,
        ):
            if callback_id is not None:
                try:
                    self.after_cancel(callback_id)
                except tk.TclError:
                    pass
        self._stop_abort_after_id = None
        self._worker_monitor_after_id = None
        self._worker_completion_after_id = None
        self.destroy()


# Compatibility for earlier helper scripts.
WinCalViewer = MKTraceApp


if __name__ == "__main__":
    MKTraceApp().mainloop()
