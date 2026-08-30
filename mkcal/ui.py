from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import messagebox, ttk

from .adapter import FakeNetworkAnalyzerAdapter
from .models import (
    CalibrationConfig,
    CalibrationKitDefinition,
    CalibrationMethod,
    CorrectionMode,
    SweepSettings,
)
from .storage import CalSetLibrary
from .workflow import CalibrationWorkflow, STANDARD_SEQUENCE, WorkflowError


class MKCalPanel(ttk.Frame):
    """Simulator-only MKCal UI embedded beside the existing MKTrace surface."""

    METHOD_HELP = {
        CalibrationMethod.ECAL: "Capability-gated E-Cal acquisition through the simulator-specific protocol.",
        CalibrationMethod.SOLT_UNKNOWN_THRU: "Open, short, load, and unknown-thru raw standard acquisition.",
        CalibrationMethod.TRL: "Thru, reflect, and line raw standard acquisition.",
        CalibrationMethod.LRM: "Line, reflect, and match raw standard acquisition.",
    }

    def __init__(self, parent, library_path: Path, adapter=None) -> None:
        super().__init__(parent, padding=12)
        self.adapter = adapter or FakeNetworkAnalyzerAdapter()
        self.library = CalSetLibrary(library_path)
        self.workflow = CalibrationWorkflow(self.adapter, self.library)
        self.calset_name = tk.StringVar(value="A007_SIM_CAL")
        self.correction_mode = tk.StringVar(value=CorrectionMode.ANALYZER_RESIDENT.value)
        self.ports = tk.StringVar(value="1,2")
        self.start_ghz = tk.StringVar(value="1.0")
        self.stop_ghz = tk.StringVar(value="3.0")
        self.points = tk.StringVar(value="5")
        self.power_dbm = tk.StringVar(value="-10")
        self.ifbw_hz = tk.StringVar(value="1000")
        self.averaging = tk.StringVar(value="4")
        self.kit_name = tk.StringVar(value="SIM-KIT")
        self.kit_version = tk.StringVar(value="1.0")
        self.connector_type = tk.StringVar(value="SIM-2PORT")
        self.status = tk.StringVar(value="Ready - simulator only; no hardware transport is loaded.")
        self.workflow_buttons: dict[CalibrationMethod, ttk.Button] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        banner = ttk.Frame(self, padding=(10, 8))
        banner.pack(fill="x", pady=(0, 8))
        ttk.Label(banner, text="MKCal", style="AppTitle.TLabel").pack(side="left")
        ttk.Label(
            banner,
            text="SIMULATOR ONLY  |  No VISA / SCPI / physical analyzer access",
            style="Muted.TLabel",
        ).pack(side="right")

        self.subtabs = ttk.Notebook(self)
        self.subtabs.pack(fill="both", expand=True)
        self.pages: dict[str, ttk.Frame] = {}
        for label in (
            "Setup / Cal Kit",
            "E-Cal",
            "SOLT / Unknown Thru",
            "TRL",
            "LRM",
            "Verification",
            "CalSet Library",
        ):
            page = ttk.Frame(self.subtabs, padding=14)
            self.pages[label] = page
            self.subtabs.add(page, text=label)

        self._build_setup_page(self.pages["Setup / Cal Kit"])
        self._build_method_page(self.pages["E-Cal"], CalibrationMethod.ECAL)
        self._build_method_page(self.pages["SOLT / Unknown Thru"], CalibrationMethod.SOLT_UNKNOWN_THRU)
        self._build_method_page(self.pages["TRL"], CalibrationMethod.TRL)
        self._build_method_page(self.pages["LRM"], CalibrationMethod.LRM)
        self._build_verification_page(self.pages["Verification"])
        self._build_library_page(self.pages["CalSet Library"])

        footer = ttk.Frame(self, padding=(4, 8, 4, 0))
        footer.pack(fill="x")
        ttk.Label(footer, textvariable=self.status, style="Status.TLabel").pack(side="left", fill="x", expand=True)
        ttk.Label(footer, text="Extension points reserved: LRRM | multiline TRL", style="Muted.TLabel").pack(side="right")

    def _build_setup_page(self, page: ttk.Frame) -> None:
        ttk.Label(page, text="Calibration setup and evidence definition", style="SectionTitle.TLabel").grid(
            row=0, column=0, columnspan=4, sticky="w", pady=(0, 12)
        )
        fields = (
            ("CALSET NAME", self.calset_name),
            ("PORTS", self.ports),
            ("START (GHz)", self.start_ghz),
            ("STOP (GHz)", self.stop_ghz),
            ("POINTS", self.points),
            ("POWER (dBm)", self.power_dbm),
            ("IFBW (Hz)", self.ifbw_hz),
            ("AVERAGING", self.averaging),
            ("CAL KIT", self.kit_name),
            ("KIT VERSION", self.kit_version),
            ("CONNECTOR", self.connector_type),
        )
        for index, (label, variable) in enumerate(fields):
            row = 1 + (index // 2) * 2
            column = (index % 2) * 2
            ttk.Label(page, text=label, style="ControlLabel.TLabel").grid(row=row, column=column, sticky="w", padx=(0, 8))
            ttk.Entry(page, textvariable=variable, width=28).grid(
                row=row + 1, column=column, columnspan=2, sticky="ew", padx=(0, 18), pady=(2, 8)
            )
        mode_row = 1 + ((len(fields) + 1) // 2) * 2
        ttk.Label(page, text="CORRECTION MODE", style="ControlLabel.TLabel").grid(row=mode_row, column=0, sticky="w")
        ttk.Combobox(
            page,
            textvariable=self.correction_mode,
            values=[item.value for item in CorrectionMode],
            state="readonly",
        ).grid(row=mode_row + 1, column=0, columnspan=2, sticky="ew", padx=(0, 18), pady=(2, 8))
        ttk.Label(
            page,
            text=(
                "Analyzer-resident and host-side modes are separate. Host-side apply remains locked until "
                "independently validated solver error terms are supplied."
            ),
            style="Muted.TLabel",
            wraplength=680,
        ).grid(row=mode_row + 2, column=0, columnspan=4, sticky="w", pady=(10, 0))
        for column in range(4):
            page.columnconfigure(column, weight=1)

    def _build_method_page(self, page: ttk.Frame, method: CalibrationMethod) -> None:
        ttk.Label(page, text=method.value, style="SectionTitle.TLabel").pack(anchor="w")
        ttk.Label(page, text=self.METHOD_HELP[method], style="Muted.TLabel", wraplength=780).pack(anchor="w", pady=(5, 14))
        sequence = "  ->  ".join(STANDARD_SEQUENCE[method])
        ttk.Label(page, text="SIMULATED RAW EVIDENCE SEQUENCE", style="ControlLabel.TLabel").pack(anchor="w")
        ttk.Label(page, text=sequence, wraplength=900).pack(anchor="w", pady=(4, 16))
        capability = self.adapter.capabilities()
        if method is CalibrationMethod.ECAL:
            protocol = capability.ecal_protocol_name or "none"
            enabled = self.workflow.ecal_enabled
            ttk.Label(
                page,
                text=f"Capability: {'enabled' if enabled else 'unavailable'} | protocol: {protocol}",
                style="Muted.TLabel",
            ).pack(anchor="w", pady=(0, 10))
        else:
            enabled = method in capability.supported_methods
        actions = ttk.Frame(page)
        actions.pack(anchor="w")
        button = ttk.Button(
            actions,
            text=f"Run simulated {method.value}",
            command=lambda selected=method: self.run_method(selected),
            state="normal" if enabled else "disabled",
            style="Primary.TButton",
        )
        button.pack(side="left")
        ttk.Button(actions, text="Abort / restore", command=self.abort, style="Danger.TButton").pack(side="left", padx=(8, 0))
        self.workflow_buttons[method] = button

    def _build_verification_page(self, page: ttk.Frame) -> None:
        ttk.Label(page, text="Verification gate", style="SectionTitle.TLabel").pack(anchor="w")
        ttk.Label(
            page,
            text="A CalSet cannot be saved or applied until verification passes. Simulator results are not hardware evidence.",
            style="Muted.TLabel",
            wraplength=800,
        ).pack(anchor="w", pady=(5, 16))
        actions = ttk.Frame(page)
        actions.pack(anchor="w")
        ttk.Button(actions, text="Verify simulated evidence", command=self.verify).pack(side="left")
        ttk.Button(actions, text="Save new version", command=self.save, style="Primary.TButton").pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="Apply", command=self.apply).pack(side="left", padx=(8, 0))

    def _build_library_page(self, page: ttk.Frame) -> None:
        ttk.Label(page, text="Immutable CalSet versions", style="SectionTitle.TLabel").pack(anchor="w", pady=(0, 8))
        self.library_tree = ttk.Treeview(
            page,
            columns=("version", "method", "mode", "analyzer", "verified"),
            show="tree headings",
        )
        self.library_tree.heading("#0", text="CalSet")
        self.library_tree.heading("version", text="Version")
        self.library_tree.heading("method", text="Method")
        self.library_tree.heading("mode", text="Correction")
        self.library_tree.heading("analyzer", text="Analyzer / Firmware")
        self.library_tree.heading("verified", text="Verified")
        self.library_tree.column("#0", width=180)
        self.library_tree.column("version", width=70, anchor="center")
        self.library_tree.column("method", width=150)
        self.library_tree.column("mode", width=140)
        self.library_tree.column("analyzer", width=220)
        self.library_tree.column("verified", width=80, anchor="center")
        self.library_tree.pack(fill="both", expand=True)
        ttk.Button(page, text="Refresh library", command=self.refresh_library, style="Subtle.TButton").pack(anchor="e", pady=(8, 0))
        self.refresh_library()

    def _build_config(self, method: CalibrationMethod) -> CalibrationConfig:
        ports = tuple(int(item.strip()) for item in self.ports.get().split(",") if item.strip())
        start_hz = float(self.start_ghz.get()) * 1.0e9
        stop_hz = float(self.stop_ghz.get()) * 1.0e9
        points = int(self.points.get())
        if points < 2:
            grid = (start_hz,)
        else:
            step = (stop_hz - start_hz) / (points - 1)
            grid = tuple(start_hz + step * index for index in range(points))
        standards = {item: "simulated-definition" for item in STANDARD_SEQUENCE[method]}
        return CalibrationConfig(
            name=self.calset_name.get(),
            method=method,
            correction_mode=CorrectionMode(self.correction_mode.get()),
            sweep=SweepSettings(
                ports=ports,
                frequency_grid_hz=grid,
                power_dbm=float(self.power_dbm.get()),
                ifbw_hz=float(self.ifbw_hz.get()),
                averaging=int(self.averaging.get()),
            ),
            cal_kit=CalibrationKitDefinition(
                name=self.kit_name.get(),
                version=self.kit_version.get(),
                connector_type=self.connector_type.get(),
                standards=standards,
            ),
        )

    def run_method(self, method: CalibrationMethod) -> None:
        try:
            calset = self.workflow.run(self._build_config(method), progress=self._show_progress)
        except (ValueError, WorkflowError) as exc:
            self.status.set(f"Calibration did not complete: {exc}")
            messagebox.showerror("MKCal simulator", str(exc))
            return
        self.status.set(f"{calset.method.value} evidence acquired; verification required before apply.")
        self.subtabs.select(self.pages["Verification"])

    def _show_progress(self, standard_id: str) -> None:
        self.status.set(f"Acquiring simulated standard: {standard_id}")
        self.update_idletasks()

    def abort(self) -> None:
        self.workflow.abort()
        self.status.set("Abort requested; the workflow restores the captured analyzer state.")

    def verify(self) -> None:
        try:
            passed = self.workflow.verify()
        except WorkflowError as exc:
            self.status.set(str(exc))
            return
        self.status.set("Verification passed; save is now available." if passed else "Verification failed; apply remains locked.")

    def save(self) -> None:
        try:
            calset = self.workflow.save_verified()
        except WorkflowError as exc:
            self.status.set(str(exc))
            return
        self.status.set(f"Saved {calset.name} v{calset.version:03d} without overwriting prior versions.")
        self.refresh_library()

    def apply(self) -> None:
        try:
            self.workflow.apply()
        except WorkflowError as exc:
            self.status.set(f"Apply blocked: {exc}")
            return
        self.status.set("Applied to the fake analyzer only. No hardware state was changed.")

    def refresh_library(self) -> None:
        for item in self.library_tree.get_children():
            self.library_tree.delete(item)
        for calset in self.library.list_calsets():
            analyzer = f"{calset.analyzer.model} / {calset.analyzer.firmware}"
            self.library_tree.insert(
                "",
                "end",
                text=calset.name,
                values=(
                    f"v{calset.version:03d}",
                    calset.method.value,
                    calset.correction_mode.value,
                    analyzer,
                    "PASS" if calset.verification_passed else "NO",
                ),
            )
