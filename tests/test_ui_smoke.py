import tkinter as tk
from copy import deepcopy
from dataclasses import replace
import json
import os
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import MagicMock, patch
import sys

import numpy as np


ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT))

from app import MKTraceApp, MeasurementNameDialog, SettingsWriteError
from mkcal import CalibrationMethod
from pna import AnalyzerInfo, CaptureResult, MeasurementSetupResult
from plotting_state import LayoutState, trace_identity


class UiSmokeTests(unittest.TestCase):
    def setUp(self):
        try:
            self.settings_folder = tempfile.TemporaryDirectory()
            settings_path = Path(self.settings_folder.name) / "settings.json"
            with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
                self.app = MKTraceApp(settings_path=settings_path)
            self.app.withdraw()
            self.app.update_idletasks()
        except tk.TclError as exc:
            self.skipTest(f"Tk is unavailable: {exc}")

    def tearDown(self):
        app = getattr(self, "app", None)
        if app is not None:
            try:
                if app.winfo_exists():
                    app.update_idletasks()
                    app._on_close()
                    if app.winfo_exists():
                        # A newly recorded terminal restoration failure blocks
                        # the first close so it is visible; teardown explicitly
                        # acknowledges it with the documented second close.
                        app._on_close()
            except tk.TclError:
                pass
        settings_folder = getattr(self, "settings_folder", None)
        if settings_folder is not None:
            settings_folder.cleanup()

    def test_professional_shell_and_plot_workflow(self):
        self.assertIn("MKTrace V0.2.4", self.app.title())
        self.assertEqual(
            [self.app.primary_tabs.tab(item, "text") for item in self.app.primary_tabs.tabs()],
            ["MKTrace", "MKCal"],
        )
        self.assertEqual(self.app.capture_button.cget("style"), "Primary.TButton")
        self.assertEqual(self.app.trace_setup_button.cget("text"), "NA TRACE SETUP")
        self.assertEqual(len(self.app.plot_panels), 2)
        self.assertEqual(self.app.plot_panels[0].chart_type.get(), "Magnitude")

        source = ROOT / "validation_data" / "measurement_001.s2p"
        self.app.watch_folder = source.parent.resolve()
        self.app._load_path(source)
        self.assertEqual(self.app.tree.set(str(source), "visible"), "Latest/Active")
        self.assertIn("S21", self.app.parameter_values())
        self.assertEqual(self.app.plot_panels[1].selected_parameters(), ["S21"])

        panel = self.app.plot_panels[0]
        panel.chart_type.set("Smith Chart")
        panel.redraw()
        self.assertTrue(panel.figure.axes)
        self.assertFalse(any(line.get_visible() for line in panel.figure.axes[0].get_xgridlines()))

        self.app.toggle_panel_maximize(panel)
        self.assertIs(self.app.maximized_panel, panel)
        self.assertEqual(panel.grid_info()["rowspan"], 3)
        self.assertEqual(panel.grid_info()["columnspan"], 3)
        self.app.toggle_panel_maximize(panel)
        self.assertIsNone(self.app.maximized_panel)
        for restored_panel in self.app.plot_panels:
            self.assertEqual(restored_panel.grid_info()["rowspan"], 1)
            self.assertEqual(restored_panel.grid_info()["columnspan"], 1)

    def test_mkcal_contains_required_simulator_workflow_tabs(self):
        panel = self.app.mkcal_panel
        labels = [panel.subtabs.tab(item, "text") for item in panel.subtabs.tabs()]

        self.assertEqual(
            labels,
            [
                "Setup / Cal Kit",
                "E-Cal",
                "SOLT / Unknown Thru",
                "TRL",
                "LRM",
                "Verification",
                "CalSet Library",
            ],
        )
        self.assertTrue(panel.workflow.ecal_enabled)
        self.assertEqual(str(panel.workflow_buttons[CalibrationMethod.ECAL].cget("state")), "normal")

    def test_connection_summary(self):
        info = AnalyzerInfo("192.0.2.50", 5025, "KEYSIGHT TECHNOLOGIES,N5247B,SYNTHETIC,A.15", "keysight")
        self.app._show_connected(info)
        self.assertTrue(self.app.na_connected)
        self.assertIn("N5247B", self.app.instrument_name.get())
        self.assertIn("192.0.2.50:5025", self.app.instrument_address.get())
        self.assertEqual(str(self.app.disconnect_button.cget("state")), "normal")

    def test_s4p_rowwise_file_loads_through_ui_trace_path(self):
        source = ROOT / "validation_data" / "touchstone_s4p_rowwise_asymmetric.s4p"
        self.app.watch_folder = source.parent.resolve()

        self.app._load_path(source)

        trace = self.app.traces[source]
        self.assertEqual(trace.data.s.shape, (2, 4, 4))
        self.assertEqual(trace.data.s[0, 0, 1], 12 + 0.12j)
        self.assertEqual(trace.data.s[0, 1, 0], 21 + 0.21j)
        self.assertEqual(trace.data.s[0, 3, 3], 44 + 0.44j)
        self.assertIn("S12", self.app.parameter_values())
        self.assertIn("S21", self.app.parameter_values())
        self.assertIn("S44", self.app.parameter_values())

    def test_same_path_overwrite_reloads_existing_trace(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "DUT01.s2p").resolve()
        self.app.watch_folder = folder.resolve()
        source.write_text("# MHz S RI R 50\n100 1 0 2 0 3 0 4 0\n", encoding="utf-8")
        self.app._load_path(source)
        original_trace = self.app.traces[source]
        original_trace.visible = False
        self.app.tree.selection_set(str(source))

        source.write_text("# MHz S RI R 50\n100 11 0 21 0 12 0 22 0\n", encoding="utf-8")
        with (
            patch.object(self.app, "redraw_all") as redraw,
            patch.object(self.app, "update_parameters") as update,
        ):
            self.app._load_path(source)

        self.assertEqual(len(self.app.traces), 1)
        self.assertIs(self.app.traces[source], original_trace)
        self.assertFalse(original_trace.visible)
        np.testing.assert_allclose(original_trace.data.s[0], [[11, 12], [21, 22]])
        self.assertEqual(self.app.tree.selection(), (str(source),))
        redraw.assert_called_once_with()
        update.assert_called_once_with()

    def test_slow_partial_file_is_loaded_only_after_complete_stable_write(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "slow.s2p").resolve()
        self.app.watch_folder = folder
        source.write_text("# MHz S RI R 50\n100 1 0", encoding="utf-8")

        for _ in range(self.app.STABLE_POLLS + 1):
            self.app._scan_folder()
        self.assertNotIn(source, self.app.traces)

        source.write_text("# MHz S RI R 50\n100 1 0 2 0 3 0 4 0\n", encoding="utf-8")
        for _ in range(self.app.STABLE_POLLS):
            self.app._scan_folder()
        self.assertNotIn(source, self.app.traces)
        self.app._scan_folder()
        self.assertIn(source, self.app.traces)

    def test_csv_missing_parameters_are_excluded_from_ui(self):
        folder = Path(tempfile.mkdtemp())
        source = folder / "partial.csv"
        self.app.watch_folder = folder.resolve()
        source.write_text(
            "Freq MHz,S11 Real,S11 Imag,S21 Real,S21 Imag\n100,0.5,0,0.8,0\n",
            encoding="utf-8",
        )
        self.app._load_path(source)

        self.assertEqual(self.app.parameter_values(), ["S11", "S21"])

    def test_manual_capture_and_continuous_are_mutually_exclusive(self):
        self.app.pna_ip.set("127.0.0.1")
        self.app.watch_folder = Path(tempfile.mkdtemp())
        with patch("app.threading.Thread") as thread_class:
            worker = thread_class.return_value
            worker.is_alive.return_value = False
            self.app.start_live()

            self.assertEqual(self.app.instrument_operation, self.app.OP_CONTINUOUS)
            self.assertEqual(str(self.app.capture_button.cget("state")), "disabled")
            self.assertEqual(str(self.app.stop_button.cget("state")), "normal")
            with patch("app.MeasurementNameDialog") as dialog_class:
                self.app.capture_pna()
            dialog_class.assert_not_called()
            worker.start.assert_called_once_with()

        self.app.events.put(("live_stopped", 0))
        self.app._process_events()
        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)

        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CAPTURING))
        with patch("app.threading.Thread") as thread_class:
            self.app.start_live()
        thread_class.assert_not_called()
        self.assertEqual(self.app.instrument_operation, self.app.OP_CAPTURING)
        self.app._finish_instrument_operation()

    def test_trace_setup_requires_confirmation_and_uses_selected_port_matrix(self):
        self.app.pna_ip.set("192.0.2.10")
        self.app.pna_ports.set("2")

        with (
            patch("app.messagebox.askyesno", return_value=True) as confirm,
            patch("app.threading.Thread") as thread_class,
        ):
            worker = thread_class.return_value
            worker.is_alive.return_value = False
            self.app.configure_na_traces()

        self.assertEqual(self.app.instrument_operation, self.app.OP_CONFIGURING)
        self.assertEqual(str(self.app.trace_setup_button.cget("state")), "disabled")
        prompt = confirm.call_args.args[1]
        self.assertIn("S11, S21, S12, S22", prompt)
        self.assertIn("Existing measurements are preserved", prompt)
        thread_class.assert_called_once_with(
            target=self.app._configure_trace_worker,
            args=("192.0.2.10", 5025, 2),
            daemon=False,
        )
        worker.start.assert_called_once_with()
        self.app.instrument_thread = None
        self.app._finish_instrument_operation()

    def test_trace_setup_cancel_changes_no_state_and_starts_no_worker(self):
        self.app.pna_ip.set("192.0.2.10")

        with (
            patch("app.messagebox.askyesno", return_value=False),
            patch("app.threading.Thread") as thread_class,
        ):
            self.app.configure_na_traces()

        thread_class.assert_not_called()
        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)
        self.assertIn("cancelled before analyzer changes", self.app.status.get())

    def test_trace_setup_is_mutually_exclusive_with_capture(self):
        self.app.pna_ip.set("192.0.2.10")
        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CAPTURING))

        with (
            patch("app.messagebox.askyesno") as confirm,
            patch("app.threading.Thread") as thread_class,
        ):
            self.app.configure_na_traces()

        confirm.assert_not_called()
        thread_class.assert_not_called()
        self.assertEqual(self.app.instrument_operation, self.app.OP_CAPTURING)
        self.app._finish_instrument_operation()

    def test_trace_setup_complete_event_reports_created_parameters(self):
        result = MeasurementSetupResult(
            idn="Keysight Technologies,N5247B,123,A.14",
            channel=1,
            required_parameters=("S11", "S21", "S12", "S22"),
            existing_parameters=("S11",),
            created_measurements=(
                ("MKTRACE_CH1_S21", "S21"),
                ("MKTRACE_CH1_S12", "S12"),
                ("MKTRACE_CH1_S22", "S22"),
            ),
            final_catalog=(
                ("ExistingS11", "S11"),
                ("MKTRACE_CH1_S21", "S21"),
                ("MKTRACE_CH1_S12", "S12"),
                ("MKTRACE_CH1_S22", "S22"),
            ),
        )
        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CONFIGURING))
        self.app.events.put(("trace_setup_complete", result))

        self.app._process_events()

        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)
        self.assertIn("Added: S21, S12, S22", self.app.status.get())
        self.assertEqual(self.app.pna_status.get(), "NA: trace setup complete")
        self.assertEqual(str(self.app.trace_setup_button.cget("state")), "normal")

    def test_trace_setup_error_event_returns_idle_and_is_visible(self):
        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CONFIGURING))
        self.app.events.put(("trace_setup_error", "synthetic setup failure"))

        with patch("app.messagebox.showerror") as showerror:
            self.app._process_events()

        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)
        self.assertIn("synthetic setup failure", self.app.status.get())
        showerror.assert_called_once()

    def test_discovery_is_mutually_exclusive_with_connect_capture_and_continuous(self):
        self.app.pna_ip.set("127.0.0.1")
        self.app.watch_folder = Path(tempfile.mkdtemp())
        with patch("app.threading.Thread") as thread_class:
            worker = thread_class.return_value
            worker.is_alive.return_value = False
            self.app.auto_find_na()

            self.assertEqual(self.app.instrument_operation, self.app.OP_DISCOVERING)
            worker.start.assert_called_once_with()

            self.app.connect_pna()
            with patch("app.MeasurementNameDialog") as dialog_class:
                self.app.capture_pna()
            self.app.start_live()

        dialog_class.assert_not_called()
        thread_class.assert_called_once()
        self.assertEqual(self.app.instrument_operation, self.app.OP_DISCOVERING)
        self.assertIn("DISCOVERING", self.app.status.get())
        self.app._finish_instrument_operation()

    def test_active_capture_blocks_discovery_worker_start(self):
        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CAPTURING))

        with patch("app.threading.Thread") as thread_class:
            self.app.auto_find_na()

        thread_class.assert_not_called()
        self.assertEqual(self.app.instrument_operation, self.app.OP_CAPTURING)
        self.assertIn("CAPTURING", self.app.status.get())
        self.app._finish_instrument_operation()

    def test_connect_cancellation_prevents_next_port_attempt(self):
        attempts = []

        class CancellingClient:
            def __init__(self, host, port):
                self.port = port

            def identify(self, cancel_event=None):
                attempts.append(self.port)
                cancel_event.set()
                raise OSError("synthetic cancelled connect")

        self.app.operation_cancel.clear()
        with patch("app.NaClient", CancellingClient):
            self.app._connect_worker("192.0.2.1", 5025)

        self.assertEqual(attempts, [5025])
        self.assertTrue(self.app.events.empty())

    def test_instrument_operation_returns_to_idle_after_error_event(self):
        self.assertTrue(self.app._begin_instrument_operation(self.app.OP_CAPTURING))
        self.app.events.put(("error", "NA 측정 실패: synthetic failure"))

        with patch("app.messagebox.showerror") as showerror:
            self.app._process_events()

        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)
        self.assertEqual(str(self.app.capture_button.cget("state")), "normal")
        showerror.assert_called_once()

    def test_instrument_workers_are_non_daemon_and_require_verified_termination(self):
        target = MagicMock()
        with patch("app.threading.Thread") as thread_class:
            worker = thread_class.return_value

            self.app._start_instrument_worker(target, ("fixture",))

        thread_class.assert_called_once_with(
            target=target,
            args=("fixture",),
            daemon=False,
        )
        worker.start.assert_called_once_with()
        self.assertIs(self.app.instrument_thread, worker)
        self.app.instrument_thread = None

    def test_completion_event_retains_live_worker_reference_until_positive_termination(self):
        release = threading.Event()
        queued = threading.Event()
        info = AnalyzerInfo(
            "192.0.2.10",
            5025,
            "Keysight Technologies,N5247B,123,A.14",
            "keysight",
        )

        def worker_body():
            self.app.events.put(("connected", info))
            queued.set()
            release.wait(timeout=2.0)

        self.app._set_instrument_operation(self.app.OP_CONNECTING)
        worker = threading.Thread(target=worker_body, daemon=False)
        self.app.instrument_thread = worker
        worker.start()
        self.assertTrue(queued.wait(timeout=1.0))

        with (
            patch.object(self.app, "_save_na_settings"),
            patch.object(self.app, "after", return_value="completion-monitor"),
        ):
            self.app._process_events()

        self.assertTrue(worker.is_alive())
        self.assertIs(self.app.instrument_thread, worker)
        self.assertEqual(self.app.instrument_operation, self.app.OP_CONNECTING)
        self.assertEqual(self.app._worker_completion_after_id, "completion-monitor")

        release.set()
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())
        self.app._monitor_instrument_worker_completion()
        self.assertIsNone(self.app.instrument_thread)
        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)

    def test_dead_worker_queued_restore_failure_blocks_first_close_then_allows_explicit_close(self):
        entered = threading.Event()
        released = threading.Event()
        lifecycle = []

        class BlockingKeysightSession:
            def __init__(self):
                self.commands = []
                self.closed = False
                self.close_calls = 0
                self.physical_close_count = 0
                self.current_mnum = 7
                self.current_mode = "CONT"
                self.current_format = "MA"

            def close(self):
                self.close_calls += 1
                if self.closed:
                    return
                self.closed = True
                self.physical_close_count += 1
                lifecycle.append("transport-close")
                released.set()

            def _require_open(self, command):
                if self.closed:
                    lifecycle.append(f"restore-after-close:{command}")
                    raise OSError("synthetic closed transport")

            def write(self, command):
                self.commands.append(command)
                self._require_open(command)
                if ":PAR:SEL " in command:
                    self.current_mnum = 99
                elif ":PAR:MNUM " in command:
                    self.current_mnum = int(command.split()[-1].split(",", 1)[0])
                elif ":SWE:MODE " in command:
                    self.current_mode = command.rsplit(" ", 1)[-1]
                elif command.startswith("MMEM:STOR:TRAC:FORM:SNP "):
                    self.current_format = command.rsplit(" ", 1)[-1]

            def query(self, command):
                self.commands.append(command)
                self._require_open(command)
                if command == "*IDN?":
                    return "Keysight Technologies,N5247B,123,A.14"
                if command == "SYST:ERR:COUN?":
                    return "0"
                if command == "SYST:ACT:CHAN?":
                    return "1"
                if command == "SYST:ACT:MEAS:NUMB?":
                    return "7"
                if command == "TRIG:SOUR?":
                    return "IMM"
                if command == "SENS1:SWE:MODE?":
                    return self.current_mode
                if command == "MMEM:STOR:TRAC:FORM:SNP?":
                    return self.current_format
                if command == "CALC1:PAR:CAT:EXT?":
                    return '"MeasureS11,S11,MeasureS21,S21,MeasureS12,S12,MeasureS22,S22"'
                if command == "CALC1:PAR:MNUM?":
                    return str(self.current_mnum)
                if command == "*OPC?":
                    self.current_mode = "HOLD"
                    return "+1"
                raise AssertionError(command)

            def query_block(self, command):
                self.commands.append(command)
                entered.set()
                released.wait(timeout=2.0)
                self._require_open(command)
                raise AssertionError("forced abort should close the transport")

        session = BlockingKeysightSession()
        folder = Path(tempfile.mkdtemp())
        self.app.live_running = True
        self.app.live_stop.clear()
        self.app.operation_cancel.clear()
        self.app._set_instrument_operation(self.app.OP_CONTINUOUS)
        self.app.STOP_ABORT_JOIN_SECONDS = 1.0

        with patch("pna._Session", return_value=session):
            worker = threading.Thread(
                target=self.app._live_worker,
                args=("192.0.2.1", 5025, folder, 2, 0.2, 5),
                daemon=False,
            )
            self.app.instrument_thread = worker
            worker.start()
            self.assertTrue(entered.wait(timeout=1.0))
            with patch.object(self.app, "after", return_value="stop-grace"):
                self.app.stop_live()

            started = time.monotonic()
            self.app._abort_stopping_session()
            self.app._abort_stopping_session()
            elapsed = time.monotonic() - started

        self.assertFalse(worker.is_alive())
        self.assertLess(elapsed, self.app.STOP_ABORT_JOIN_SECONDS)
        self.assertEqual(session.physical_close_count, 1)
        self.assertEqual(session.close_calls, 2)
        self.assertEqual(lifecycle[0], "transport-close")
        self.assertTrue(any(item.startswith("restore-after-close:") for item in lifecycle[1:]))
        with self.app.events.mutex:
            queued_kinds = [kind for kind, _ in self.app.events.queue]
        self.assertEqual(queued_kinds[-2:], ["live_restoration_error", "live_stopped"])
        self.assertTrue(self.app.instrument_terminal_failure)
        self.assertNotEqual(self.app.instrument_operation, self.app.OP_FAILED)

        with (
            patch("app.messagebox.showerror") as showerror,
            patch.object(self.app, "after", return_value="failure-monitor"),
        ):
            self.app._on_close()

            self.assertTrue(self.app.winfo_exists())
            self.assertFalse(self.app.closing)
            self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
            self.assertIsNone(self.app.instrument_thread)
            self.assertEqual(self.app.live_terminal_error, self.app.instrument_terminal_failure)
            self.assertEqual(self.app.live_status.get(), "Continuous failed")
            self.assertEqual(self.app.pna_status.get(), "NA: state restoration failure")
            self.assertIn("state restoration failed", self.app.status.get())

            # Queued failure/stopped events are idempotent after the close latch.
            self.app._process_events()

        self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
        self.assertIsNone(self.app.instrument_thread)
        self.assertEqual(self.app.live_status.get(), "Continuous failed")
        self.assertEqual(self.app.pna_status.get(), "NA: state restoration failure")
        self.assertIn("state restoration failed", self.app.status.get())
        showerror.assert_called_once()

        recorded_failure = self.app.instrument_terminal_failure
        self.app._on_close()
        self.app._on_close()
        self.assertEqual(self.app.instrument_terminal_failure, recorded_failure)
        with self.assertRaises(tk.TclError):
            self.app.winfo_exists()

    def test_stop_during_active_capture_is_cooperative(self):
        client = MagicMock()
        self.app.instrument_client = client
        self.app.live_running = True
        self.app.live_stop.clear()
        self.app._set_instrument_operation(self.app.OP_CONTINUOUS)

        with patch.object(self.app, "after", return_value="stop-abort-1") as after:
            self.app.stop_live()

        self.assertTrue(self.app.live_stop.is_set())
        self.assertEqual(self.app.instrument_operation, self.app.OP_STOPPING)
        client.abort_active_session.assert_not_called()
        after.assert_called_once_with(self.app.STOP_RESTORE_GRACE_MS, self.app._abort_stopping_session)

    def test_stop_timeout_aborts_only_after_restore_grace(self):
        client = MagicMock()
        worker = MagicMock()
        worker.is_alive.side_effect = [True, False]
        self.app.instrument_client = client
        self.app.instrument_thread = worker
        self.app.live_running = True
        self.app._set_instrument_operation(self.app.OP_CONTINUOUS)

        with patch.object(self.app, "after", return_value="stop-abort-2"):
            self.app.stop_live()
        client.abort_active_session.assert_not_called()

        self.app._abort_stopping_session()

        client.abort_active_session.assert_called_once_with()
        self.assertIsNone(self.app._stop_abort_after_id)
        self.assertIn("STOP timeout", self.app.pna_status.get())
        self.app.instrument_thread = None

    def test_stop_abort_releases_real_blocked_worker_and_verifies_termination(self):
        release = threading.Event()
        entered = threading.Event()
        events = []

        class BlockingClient:
            def capture(self, *args, **kwargs):
                entered.set()
                release.wait(timeout=2.0)
                events.append("worker-finally")
                raise OSError("closed by abort")

            def abort_active_session(self):
                events.append("abort")
                release.set()

        client = BlockingClient()
        self.app.live_running = True
        self.app.live_stop.clear()
        self.app.operation_cancel.set()
        self.app._set_instrument_operation(self.app.OP_STOPPING)
        with patch("app.NaClient", return_value=client):
            worker = threading.Thread(
                target=self.app._live_worker,
                args=("192.0.2.1", 5025, Path(tempfile.mkdtemp()), 2, 0.2, 5),
                daemon=False,
            )
            self.app.instrument_thread = worker
            worker.start()
            self.assertTrue(entered.wait(timeout=1.0))

            started = time.monotonic()
            self.app._abort_stopping_session()
            elapsed = time.monotonic() - started

        self.assertFalse(worker.is_alive())
        self.assertLess(elapsed, self.app.STOP_ABORT_JOIN_SECONDS)
        self.assertEqual(events, ["abort", "worker-finally"])
        self.app._process_events()
        self.assertEqual(self.app.instrument_operation, self.app.OP_IDLE)

    def test_stop_nonterminating_worker_enters_persistent_failure_without_losing_reference(self):
        client = MagicMock()
        worker = MagicMock()
        worker.is_alive.return_value = True
        self.app.instrument_client = client
        self.app.instrument_thread = worker
        self.app.live_running = True
        self.app._stop_abort_after_id = "persistent-callback"
        self.app._set_instrument_operation(self.app.OP_STOPPING)

        with (
            patch("app.messagebox.showerror") as showerror,
            patch.object(self.app, "after", return_value="worker-monitor") as after,
        ):
            self.app._abort_stopping_session()

        self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
        self.assertIs(self.app.instrument_thread, worker)
        self.assertIsNone(self.app._stop_abort_after_id)
        self.assertEqual(self.app._worker_monitor_after_id, "worker-monitor")
        self.assertIn("did not terminate", self.app.status.get())
        showerror.assert_called_once()
        after.assert_called_once_with(
            self.app.FAILED_WORKER_MONITOR_MS,
            self.app._monitor_failed_worker,
        )
        self.app.instrument_thread = None
        self.app._worker_monitor_after_id = None

    def test_continuous_stop_after_current_capture_prevents_next_capture(self):
        folder = Path(tempfile.mkdtemp())
        output = folder / "continuous_once.s2p"
        output.write_text("# Hz S RI R 50\n1e9 0.1 0 0.8 0 0.01 0 0.2 0\n", encoding="utf-8")
        result = CaptureResult(output, "Keysight Technologies,N5247B,123,A.14", False)

        with patch("app.NaClient") as client_class:
            client = client_class.return_value

            def finish_current_capture(*args, **kwargs):
                self.app.live_stop.set()
                return result

            client.capture.side_effect = finish_current_capture
            self.app.live_stop.clear()
            self.app._live_worker("127.0.0.1", 5025, folder, 2, 0.2, 5)

        client.capture.assert_called_once()
        event_kinds = []
        while not self.app.events.empty():
            event_kinds.append(self.app.events.get_nowait()[0])
        self.assertIn("live_captured", event_kinds)
        self.assertIn("live_stopped", event_kinds)

    def test_cancelled_live_result_never_suppresses_restoration_warnings(self):
        folder = Path(tempfile.mkdtemp())
        output = folder / "cancelled_warning.s2p"
        output.write_text("# Hz S RI R 50\n1e9 0.1 0 0.8 0 0.01 0 0.2 0\n", encoding="utf-8")
        warning = "sweep mode: synthetic restore failure"
        result = CaptureResult(output, "Keysight Technologies,N5247B,123,A.14", False, (warning,))

        class CancelledResultClient:
            def capture(client_self, *args, **kwargs):
                self.app.operation_cancel.set()
                return result

        with patch("app.NaClient", return_value=CancelledResultClient()):
            self.app.live_stop.clear()
            self.app.operation_cancel.clear()
            self.app._live_worker("192.0.2.1", 5025, folder, 2, 0.2, 5)

        events = []
        while not self.app.events.empty():
            events.append(self.app.events.get_nowait())
        event_kinds = [kind for kind, _ in events]
        self.assertNotIn("live_captured", event_kinds)
        self.assertIn("live_restoration_error", event_kinds)
        self.assertIn("live_stopped", event_kinds)
        self.assertIn(warning, self.app.instrument_terminal_failure)
        with patch("app.messagebox.showerror") as showerror:
            self.app._on_close()
        self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
        self.assertTrue(self.app.winfo_exists())
        showerror.assert_called_once()

    def test_fresh_sweep_progress_is_applied_on_main_event_path(self):
        self.app.events.put(("capture_progress", "Sweeping"))
        self.app.events.put(("live_progress", (3, "Saving Touchstone")))

        self.app._process_events()

        self.assertEqual(self.app.pna_status.get(), "NA: Live #3 - Saving Touchstone")
        self.assertEqual(self.app.status.get(), "Continuous measurement #3: Saving Touchstone")

    def test_app_close_allows_restore_before_forced_abort_and_waits_bounded_time(self):
        client = MagicMock()
        events = []

        class StillRunningWorker:
            def is_alive(self):
                return True

            def join(self, timeout):
                events.append(("join", timeout))

        worker = StillRunningWorker()
        self.app.instrument_client = client
        self.app.instrument_thread = worker
        client.abort_active_session.side_effect = lambda: events.append(("abort", None))

        with (
            patch("app.messagebox.showerror") as showerror,
            patch.object(self.app, "after", return_value="shutdown-monitor"),
        ):
            self.app._on_close()

        client.abort_active_session.assert_called_once_with()
        self.assertEqual(
            events,
            [
                ("join", self.app.SHUTDOWN_RESTORE_GRACE_SECONDS),
                ("abort", None),
                ("join", self.app.SHUTDOWN_ABORT_JOIN_SECONDS),
            ],
        )
        self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
        self.assertIs(self.app.instrument_thread, worker)
        self.assertFalse(self.app.closing)
        showerror.assert_called_once()
        self.app.instrument_thread = None
        self.app._worker_monitor_after_id = None

    def test_app_close_does_not_abort_when_worker_restores_within_grace(self):
        client = MagicMock()

        class GracefulWorker:
            alive = True

            def is_alive(self):
                return self.alive

            def join(self, timeout):
                self.alive = False

        self.app.instrument_client = client
        self.app.instrument_thread = GracefulWorker()

        self.app._on_close()

        client.abort_active_session.assert_not_called()

    def test_app_close_abort_releases_real_blocked_worker_before_destroy(self):
        release = threading.Event()
        entered = threading.Event()
        events = []

        class BlockingClient:
            def capture(self, *args, **kwargs):
                entered.set()
                release.wait(timeout=2.0)
                events.append("restoration-finally")
                raise OSError("closed by shutdown")

            def abort_active_session(self):
                events.append("abort")
                release.set()

        client = BlockingClient()
        self.app.SHUTDOWN_RESTORE_GRACE_SECONDS = 0.05
        self.app.SHUTDOWN_ABORT_JOIN_SECONDS = 1.0
        with patch("app.NaClient", return_value=client):
            worker = threading.Thread(
                target=self.app._capture_worker,
                args=("192.0.2.1", 5025, Path(tempfile.mkdtemp()), 2, "fixture"),
                daemon=False,
            )
            self.app.instrument_thread = worker
            worker.start()
            self.assertTrue(entered.wait(timeout=1.0))

            started = time.monotonic()
            self.app._on_close()
            elapsed = time.monotonic() - started

        self.assertFalse(worker.is_alive())
        self.assertLess(elapsed, 1.0)
        self.assertEqual(events, ["abort", "restoration-finally"])
        with self.assertRaises(tk.TclError):
            self.app.winfo_exists()

    def test_live_restore_warning_persists_after_live_stopped(self):
        folder = Path(tempfile.mkdtemp())
        output = folder / "warning.s2p"
        output.write_text(
            "# Hz S RI R 50\n1e9 0.1 0 0.8 0 0.01 0 0.2 0\n",
            encoding="utf-8",
        )
        warning = "continuous sweep: query-back mismatch"
        result = CaptureResult(
            output,
            "Rohde&Schwarz,ZVA24,123,4.10",
            False,
            (warning,),
        )
        self.app.live_running = True
        self.app._set_instrument_operation(self.app.OP_CONTINUOUS)
        self.app.events.put(("live_captured", (1, result, 5)))
        self.app.events.put(
            ("live_restoration_error", f"Continuous capture stopped with NA state restoration failure: {warning}")
        )
        self.app.events.put(("live_stopped", 1))

        with patch("app.messagebox.showerror") as showerror:
            self.app._process_events()

        self.assertIn(warning, self.app.status.get())
        self.assertEqual(self.app.instrument_operation, self.app.OP_FAILED)
        self.assertEqual(self.app.live_status.get(), "Continuous failed")
        self.assertEqual(self.app.pna_status.get(), "NA: state restoration failure")
        showerror.assert_called_once()

    def test_measurement_name_dialog_supports_paste_and_extension_preview(self):
        folder = Path(tempfile.mkdtemp())
        dialog = MeasurementNameDialog(self.app, folder, 2)
        self.app.clipboard_clear()
        self.app.clipboard_append("DUT_07_Bias_3V")
        dialog.entry.delete(0, "end")
        dialog.entry.event_generate("<<Paste>>")
        self.app.update_idletasks()
        self.assertEqual(dialog.name_var.get(), "DUT_07_Bias_3V")
        self.assertIn("DUT_07_Bias_3V.s2p", dialog.preview_var.get())
        dialog._cancel()

    def test_last_measurement_name_is_restored_with_version_digits_selected(self):
        folder = Path(tempfile.mkdtemp())
        self.app.settings_path = folder / "settings.json"
        self.app.settings = {}
        self.app._remember_capture_name("xxxx_V0.s2p", 2)
        self.assertEqual(self.app.last_capture_name, "xxxx_V0")
        self.assertEqual(self.app.settings["last_capture_name"], "xxxx_V0")

        dialog = MeasurementNameDialog(self.app, folder, 2, self.app.last_capture_name)
        self.assertEqual(dialog.name_var.get(), "xxxx_V0")
        start = dialog.entry.index("sel.first")
        end = dialog.entry.index("sel.last")
        self.assertEqual(dialog.name_var.get()[start:end], "0")
        dialog._cancel()

    def test_plotting_roles_alias_axes_markers_and_layout_survive_restart(self):
        folder = Path(tempfile.mkdtemp())
        reference = (folder / "reference.s2p").resolve()
        latest = (folder / "latest.s2p").resolve()
        payload = (
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "1500000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2500000000 3 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n"
        )
        reference.write_text(payload, encoding="utf-8")
        latest.write_text(payload.replace("0.3 0", "0.4 0"), encoding="utf-8")
        os.utime(reference, (100, 100))
        os.utime(latest, (200, 200))
        reference_bytes = reference.read_bytes()
        latest_bytes = latest.read_bytes()

        self.app.watch_folder = folder.resolve()
        self.assertTrue(self.app._load_path(reference))
        self.app.tree.selection_set(str(reference))
        self.app.pin_selected_reference()
        self.assertTrue(self.app._load_path(latest))
        self.assertEqual(self.app.role_trace_path("Reference"), reference)
        self.assertEqual(self.app.role_trace_path("Latest"), latest)
        self.assertEqual(self.app.role_trace_path("Active"), latest)

        self.assertFalse(self.app.plotting_state.set_alias(reference, "Golden"))
        self.assertTrue(self.app.plotting_state.set_alias(latest, "Golden"))
        self.assertIn("reference.s2p", self.app.plotting_state.display_name(reference))
        panel = self.app.plot_panels[0]
        panel.state.axes.set_x(1100, 2900, "MHz", panel.frequency_domain())
        panel.state.axes.set_y(-20, 20)
        marker = panel.state.add_marker(1.5e9, "Reference")
        panel.state.add_marker(2.5e9, "Latest").reference_marker_id = marker.marker_id
        self.app.split_count.set("3")
        self.app.apply_split_view()
        self.assertEqual(len(self.app.plot_panels), 3)
        self.assertEqual(self.app.plot_panels[0].state.axes.x_start_hz, 1.1e9)

        settings_path = self.app.settings_path
        self.app.update_idletasks()
        self.app._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted

        self.assertEqual(len(restarted.plot_panels), 3)
        self.assertEqual(restarted.traces, {})
        self.assertIsNone(restarted.role_trace_path("Reference"))
        with patch("app.filedialog.askdirectory", return_value=str(folder)):
            restarted.choose_folder()
        self.assertEqual(restarted.role_trace_path("Reference"), reference)
        self.assertEqual(restarted.role_trace_path("Latest"), latest)
        self.assertEqual(restarted.role_trace_path("Active"), latest)
        self.assertEqual(restarted.plot_panels[0].state.axes.x_start_hz, 1.1e9)
        self.assertEqual(restarted.plot_panels[0].state.axes.y_min, -20)
        self.assertEqual(len(restarted.plot_panels[0].state.markers), 2)
        self.assertEqual(reference.read_bytes(), reference_bytes)
        self.assertEqual(latest.read_bytes(), latest_bytes)

    def test_golden_is_identity_only_until_matching_folder_and_restart_mismatch_clears(self):
        first_folder = Path(tempfile.mkdtemp()).resolve()
        second_folder = Path(tempfile.mkdtemp()).resolve()
        golden = first_folder / "stable.s2p"
        golden.write_text(
            "# Hz S RI R 50\n1000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = first_folder
        self.assertTrue(self.app._load_path(golden))
        self.app.tree.selection_set(str(golden))
        self.app.pin_selected_reference()
        settings_path = self.app.settings_path
        self.app._on_close()
        self.app = None

        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted
        self.assertEqual(restarted.plotting_state.reference_path, trace_identity(golden))
        self.assertEqual(restarted.traces, {})
        self.assertIsNone(restarted.role_trace_path("Reference"))

        with patch("app.filedialog.askdirectory", return_value=str(first_folder)):
            restarted.choose_folder()
        self.assertEqual(restarted.role_trace_path("Reference"), golden)

        replacement = first_folder / "replacement.s2p"
        replacement.write_text(golden.read_text(encoding="utf-8"), encoding="utf-8")
        self.assertTrue(restarted._load_path(replacement))
        restarted.tree.selection_set(str(replacement))
        with (
            patch.object(restarted, "_write_settings", side_effect=SettingsWriteError("replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            restarted.pin_selected_reference()
        showerror.assert_called_once()
        self.assertEqual(restarted.role_trace_path("Reference"), golden)

        restarted._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            mismatched = MKTraceApp(settings_path=settings_path)
        mismatched.withdraw()
        mismatched.update_idletasks()
        self.app = mismatched
        with patch("app.filedialog.askdirectory", return_value=str(second_folder)):
            mismatched.choose_folder()
        self.assertIsNone(mismatched.plotting_state.reference_path)
        self.assertNotIn(golden, mismatched.traces)
        self.assertNotIn("Golden Sample", mismatched.status.get())
        persisted = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertIsNone(persisted["plotting_state"]["reference_path"])

    def test_loading_new_golden_is_atomic_before_trace_or_figure_mutation(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        payload = (
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n"
        )
        prior = folder / "prior.s2p"
        candidate = folder / "candidate.s2p"
        prior.write_text(payload, encoding="utf-8")
        candidate.write_text(payload.replace("2 0", "3 0", 1), encoding="utf-8")
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(prior))
        self.app.tree.selection_set(str(prior))
        self.app.pin_selected_reference()
        panel = self.app.plot_panels[0]
        state_before = deepcopy(self.app.plotting_state.to_dict())
        traces_before = dict(self.app.traces)
        selection_before = self.app.tree.selection()
        figure_before = [
            (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines))
            for axis in panel.figure.axes
        ]
        settings_before = self.app.settings_path.read_bytes()

        with (
            patch("app.filedialog.askopenfilename", return_value=str(candidate)),
            patch.object(Path, "replace", side_effect=OSError("atomic replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            self.app.choose_reference()

        showerror.assert_called_once()
        self.assertEqual(self.app.plotting_state.to_dict(), state_before)
        self.assertEqual(self.app.traces, traces_before)
        self.assertNotIn(candidate, self.app.traces)
        self.assertFalse(self.app.tree.exists(str(candidate)))
        self.assertEqual(self.app.tree.selection(), selection_before)
        self.assertEqual(
            [(tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines)) for axis in panel.figure.axes],
            figure_before,
        )
        self.assertEqual(self.app.settings_path.read_bytes(), settings_before)

    def test_folder_switch_filters_newer_stale_trace_and_rolls_back_when_clear_cannot_persist(self):
        first_folder = Path(tempfile.mkdtemp()).resolve()
        second_folder = Path(tempfile.mkdtemp()).resolve()
        first = first_folder / "older_folder_newer_mtime.s2p"
        second = second_folder / "active_folder_older_mtime.s2p"
        payload = "# Hz S RI R 50\n1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
        first.write_text(payload, encoding="utf-8")
        second.write_text(payload, encoding="utf-8")
        os.utime(first, (300, 300))
        os.utime(second, (100, 100))
        self.app.watch_folder = first_folder
        self.assertTrue(self.app._load_path(first))
        self.app.tree.selection_set(str(first))
        self.app.pin_selected_reference()
        stale_trace = self.app.traces[first]
        before_figure = self.app.plot_panels[0].figure.subplotpars.left

        with (
            patch("app.filedialog.askdirectory", return_value=str(second_folder)),
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("atomic replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            self.app.choose_folder()
        showerror.assert_called_once()
        self.assertEqual(self.app.watch_folder, first_folder)
        self.assertIn(first, self.app.traces)
        self.assertEqual(self.app.role_trace_path("Reference"), first)
        self.assertAlmostEqual(self.app.plot_panels[0].figure.subplotpars.left, before_figure)

        with patch("app.filedialog.askdirectory", return_value=str(second_folder)):
            self.app.choose_folder()
        self.assertTrue(self.app._load_path(second))
        stale_trace.data = replace(stale_trace.data, s=np.ones((1, 4, 4), dtype=complex))
        self.app.traces[first] = stale_trace
        self.assertEqual(self.app.latest_trace_path(), second)
        self.assertNotIn(first, [path for path, _trace in self.app.plot_panels[0]._traces()[0]])
        self.assertNotIn("S44", self.app.parameter_values())
        marker = self.app.plot_panels[0].state.add_marker(1e9, "Latest")
        self.assertEqual(self.app.plot_panels[0]._marker_trace_values(marker)[0], second)

    def test_golden_and_alias_are_user_facing_while_reference_remains_internal(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "neutral.s2p"
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        self.app.tree.selection_set(str(source))
        self.app.pin_selected_reference()
        with patch("app.simpledialog.askstring", return_value="Gold A"):
            self.app.rename_selected_display()
        panel = self.app.plot_panels[0]
        marker = panel.state.add_marker(1e9, "Reference")
        panel.state.selected_marker_id = marker.marker_id
        panel.redraw()
        dialog = panel.open_configuration()

        self.assertEqual(self.app.tree.item(str(source), "text"), "Gold A")
        self.assertEqual(self.app.tree.set(str(source), "source"), "neutral.s2p")
        labels = [label for axis in panel.figure.axes for label in axis.get_legend_handles_labels()[1]]
        self.assertTrue(any("Gold A (neutral.s2p)" in label for label in labels))
        self.assertIn("Golden Sample", self.app.tree.set(str(source), "visible"))
        self.assertIn("Golden Sample", panel.marker_summary.get())
        self.assertEqual(marker.target_role, "Reference")

        visible_strings = [self.app.title(), dialog.title(), self.app.status.get(), panel.marker_summary.get()]
        for widget in (self.app, dialog):
            stack = [widget]
            while stack:
                current = stack.pop()
                stack.extend(current.winfo_children())
                for option in ("text", "values"):
                    try:
                        visible_strings.append(str(current.cget(option)))
                    except tk.TclError:
                        pass
        self.assertNotIn("Reference", " | ".join(visible_strings))
        dialog._close()

    def test_mouse_limits_sync_and_fixed_axes_survive_reload_and_redraw(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "axes.s2p").resolve()
        self.app.watch_folder = folder.resolve()
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]
        axis = panel.figure.axes[0]
        axis.set_xlim(1.2, 2.8)
        axis.set_ylim(-12, 8)
        self.assertAlmostEqual(panel.state.axes.x_start_hz, 1.2e9)
        self.assertAlmostEqual(panel.state.axes.x_stop_hz, 2.8e9)
        self.assertEqual((panel.state.axes.y_min, panel.state.axes.y_max), (-12, 8))
        self.assertTrue(panel.state.axes.y_locked)

        self.assertTrue(self.app._load_path(source))
        panel.redraw()
        x_limits = panel.figure.axes[0].get_xlim()
        y_limits = panel.figure.axes[0].get_ylim()
        self.assertAlmostEqual(x_limits[0], 1.2)
        self.assertAlmostEqual(x_limits[1], 2.8)
        self.assertAlmostEqual(y_limits[0], -12)
        self.assertAlmostEqual(y_limits[1], 8)

    def test_marker_search_delta_and_stale_reference_are_production_plot_paths(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "marker.s2p").resolve()
        self.app.watch_folder = folder.resolve()
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "1500000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2500000000 3 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.assertTrue(self.app._load_path(source))
        self.app.plotting_state.pin_reference(source)
        panel = self.app.plot_panels[0]
        first = panel.state.add_marker(1e9, "Reference")
        second = panel.state.add_marker(1.1e9, "Reference")
        second.reference_marker_id = first.marker_id
        panel.state.selected_marker_id = second.marker_id
        second_id = second.marker_id

        panel.move_marker_to_extreme("Next Peak")
        second = next(item for item in panel.state.markers if item.marker_id == second_id)
        self.assertEqual(second.frequency_hz, 1.5e9)
        panel.move_marker_to_extreme("Peak")
        second = next(item for item in panel.state.markers if item.marker_id == second_id)
        self.assertEqual(second.frequency_hz, 2.5e9)
        panel.redraw()
        self.assertIn("ΔX=", panel.marker_summary.get())
        previous = second.frequency_hz
        with self.assertRaisesRegex(Exception, "outside"):
            panel.move_selected_marker(9e9)
        second = next(item for item in panel.state.markers if item.marker_id == second_id)
        self.assertEqual(second.frequency_hz, previous)
        self.app.unpin_reference()
        panel.redraw()
        self.assertIn("stale", panel.marker_summary.get())

    def test_plot_settings_button_exposes_transactional_existing_marker_tools(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "marker_tools.s2p"
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "1500000000 3 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        self.app.tree.selection_set(str(source))
        self.app.pin_selected_reference()
        panel = self.app.plot_panels[0]

        widgets = [panel]
        settings_button = None
        while widgets:
            widget = widgets.pop()
            widgets.extend(widget.winfo_children())
            try:
                if widget.cget("text") == "Plot Settings / Markers":
                    settings_button = widget
                    break
            except tk.TclError:
                pass
        self.assertIsNotNone(settings_button)
        settings_button.invoke()
        dialog = panel.configuration_dialog
        self.assertIsNotNone(dialog)
        visible_buttons = {}
        widgets = [dialog]
        while widgets:
            widget = widgets.pop()
            widgets.extend(widget.winfo_children())
            try:
                visible_buttons[str(widget.cget("text"))] = widget
            except tk.TclError:
                pass
        for label in ("New Marker", "Move Selected", "Delete Selected", "Peak", "Min", "Next Peak"):
            self.assertIn(label, visible_buttons)

        dialog.marker_frequency.set("1.5")
        dialog.marker_unit.set("GHz")
        dialog.marker_role.set("Golden Sample")
        visible_buttons["New Marker"].invoke()
        dialog.marker_frequency.set("2")
        dialog.marker_role.set("Active")
        visible_buttons["New Marker"].invoke()
        dialog.marker_frequency.set("1")
        visible_buttons["New Marker"].invoke()
        self.assertEqual([marker.marker_id for marker in panel.state.markers], ["M1", "M2", "M3"])
        self.assertEqual(panel.state.markers[0].target_role, "Reference")
        self.assertEqual(
            [marker.frequency_hz for marker in panel.state.markers],
            [1.5e9, 2e9, 1e9],
        )

        dialog.marker_list.selection_clear(0, "end")
        dialog.marker_list.selection_set(1)
        dialog._select_marker()
        dialog.marker_frequency.set("1.75")
        visible_buttons["Move Selected"].invoke()
        self.assertEqual(
            [marker.frequency_hz for marker in panel.state.markers],
            [1.5e9, 1.75e9, 1e9],
        )

        dialog.marker_frequency.set("1.9")
        with (
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("temporary write blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            visible_buttons["Move Selected"].invoke()
        showerror.assert_called_once()
        self.assertEqual(panel.state.markers[1].frequency_hz, 1.75e9)

        dialog.marker_list.selection_clear(0, "end")
        dialog.marker_list.selection_set(0)
        dialog._select_marker()
        dialog._extreme("Min")
        self.assertEqual(panel.state.markers[0].frequency_hz, 1e9)
        visible_buttons["Delete Selected"].invoke()
        self.assertEqual([marker.marker_id for marker in panel.state.markers], ["M2", "M3"])
        dialog._close()

    def test_marker_write_and_replace_failures_resync_live_marker_widgets(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "marker_widget_rollback.s2p"
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "1500000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 3 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]
        reference = panel.state.add_marker(1e9, "Active")
        live = panel.state.add_marker(1.5e9, "Reference")
        live.reference_marker_id = reference.marker_id
        panel.state.selected_marker_id = live.marker_id
        panel.redraw()
        dialog = panel.open_configuration()
        dialog.marker_unit.set("GHz")
        dialog._refresh_markers()
        self.assertTrue(dialog._select_marker())

        model_before = deepcopy(self.app.plotting_state.to_dict())
        figure_before = [
            (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines), len(axis.texts))
            for axis in panel.figure.axes
        ]
        for failure_method, message in (("write_text", "temporary write blocked"), ("replace", "atomic replace blocked")):
            with self.subTest(failure_method=failure_method):
                dialog.marker_frequency.set("2")
                dialog.marker_role.set("Active")
                dialog.marker_reference.set("")
                with (
                    patch.object(Path, failure_method, side_effect=OSError(message)),
                    patch("app.messagebox.showerror") as showerror,
                ):
                    dialog._move_selected_marker()
                showerror.assert_called_once()
                self.assertEqual(self.app.plotting_state.to_dict(), model_before)
                self.assertEqual(panel.state.markers[1].frequency_hz, 1.5e9)
                self.assertEqual(dialog.marker_frequency.get(), "1.5")
                self.assertEqual(dialog.marker_role.get(), "Golden Sample")
                self.assertEqual(dialog.marker_reference.get(), reference.marker_id)
                self.assertEqual(dialog.marker_list.curselection(), (1,))
                self.assertEqual(
                    [
                        (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines), len(axis.texts))
                        for axis in panel.figure.axes
                    ],
                    figure_before,
                )
        dialog._close()

    def test_reset_axes_dialog_stays_open_on_write_and_replace_failure(self):
        panel = self.app.plot_panels[0]
        panel.state.axes.x_auto = False
        panel.state.axes.x_start_hz = 1e9
        panel.state.axes.x_stop_hz = 2e9
        panel.redraw()
        model_before = deepcopy(self.app.plotting_state.to_dict())
        figure_before = [
            (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines))
            for axis in panel.figure.axes
        ]

        for failure_method, message in (("write_text", "temporary write blocked"), ("replace", "atomic replace blocked")):
            with self.subTest(failure_method=failure_method):
                dialog = panel.open_configuration()
                dialog.x_start.set("unchanged input")
                dialog.marker_frequency.set("2")
                widgets_before = (dialog.x_start.get(), dialog.marker_frequency.get(), panel.chart_type.get(), panel.selected_parameters())
                with (
                    patch.object(Path, failure_method, side_effect=OSError(message)),
                    patch("app.messagebox.showerror") as showerror,
                ):
                    self.assertFalse(dialog._reset())
                showerror.assert_called_once()
                self.assertTrue(dialog.winfo_exists())
                self.assertIs(panel.configuration_dialog, dialog)
                self.assertEqual(self.app.plotting_state.to_dict(), model_before)
                self.assertEqual(
                    (dialog.x_start.get(), dialog.marker_frequency.get(), panel.chart_type.get(), panel.selected_parameters()),
                    widgets_before,
                )
                self.assertEqual(
                    [(tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines)) for axis in panel.figure.axes],
                    figure_before,
                )
                dialog._close()

        dialog = panel.open_configuration()
        self.assertTrue(dialog._reset())
        self.assertFalse(dialog.winfo_exists())

    def test_default_dialog_stays_open_on_write_and_replace_failure(self):
        panel = self.app.plot_panels[0]
        panel.state.chart_type = "Phase"
        panel.state.parameters = ["S21"]
        panel.chart_type.set("Phase")
        panel.update_parameter_values(["S11", "S21"], persist=False)
        model_before = deepcopy(self.app.plotting_state.to_dict())
        figure_before = [
            (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines))
            for axis in panel.figure.axes
        ]

        for failure_method, message in (("write_text", "temporary write blocked"), ("replace", "atomic replace blocked")):
            with self.subTest(failure_method=failure_method):
                dialog = panel.open_configuration()
                dialog.x_start.set("unchanged input")
                dialog.marker_frequency.set("2")
                widgets_before = (dialog.x_start.get(), dialog.marker_frequency.get(), panel.chart_type.get(), panel.selected_parameters())
                with (
                    patch.object(Path, failure_method, side_effect=OSError(message)),
                    patch("app.messagebox.showerror") as showerror,
                ):
                    self.assertFalse(dialog._default())
                showerror.assert_called_once()
                self.assertTrue(dialog.winfo_exists())
                self.assertIs(panel.configuration_dialog, dialog)
                self.assertEqual(self.app.plotting_state.to_dict(), model_before)
                self.assertEqual(
                    (dialog.x_start.get(), dialog.marker_frequency.get(), panel.chart_type.get(), panel.selected_parameters()),
                    widgets_before,
                )
                self.assertEqual(
                    [(tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines)) for axis in panel.figure.axes],
                    figure_before,
                )
                dialog._close()

        dialog = panel.open_configuration()
        self.assertTrue(dialog._default())
        self.assertFalse(dialog.winfo_exists())

    def test_native_export_seam_writes_real_formats_and_is_atomic_on_cancel_or_failure(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "export_source.s2p"
        source.write_text(
            "# Hz S RI R 50\n1000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        source_bytes = source.read_bytes()
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]
        toolbar = panel.toolbar
        state_before = deepcopy(self.app.plotting_state.to_dict())

        png = folder / "trace.png"
        svg = folder / "trace.svg"
        pdf = folder / "trace.pdf"
        self.assertEqual(toolbar.export_figure(png), png)
        self.assertEqual(toolbar.export_figure(svg), svg)
        self.assertEqual(toolbar.export_figure(pdf), pdf)
        self.assertTrue(png.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
        svg_root = ET.parse(svg).getroot()
        self.assertEqual(svg_root.tag.rsplit("}", 1)[-1], "svg")
        self.assertTrue(pdf.read_bytes().startswith(b"%PDF-"))
        selected_type_path = folder / "selected_type"
        selected_output = selected_type_path.with_suffix(".png")
        self.assertEqual(toolbar.export_figure(selected_type_path, selected_type="png"), selected_output)
        self.assertTrue(selected_output.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        unsupported = folder / "unsupported.xyz"
        with patch("ui_components.messagebox.showerror") as showerror:
            self.assertIsNone(toolbar.export_figure(unsupported, selected_type="png"))
        showerror.assert_called_once()
        self.assertFalse(unsupported.exists())

        with (
            patch("ui_components.filedialog.asksaveasfilename", return_value=""),
            patch.object(panel.figure, "savefig") as savefig,
        ):
            self.assertIsNone(toolbar.save_figure())
        savefig.assert_not_called()

        failed = folder / "failed.png"
        with (
            patch.object(panel.figure, "savefig", side_effect=OSError("disk full")) as savefig,
            patch("ui_components.messagebox.showerror") as showerror,
        ):
            self.assertIsNone(toolbar.export_figure(failed))
        savefig.assert_called_once()
        showerror.assert_called_once()
        self.assertFalse(failed.exists())
        self.assertEqual(self.app.plotting_state.to_dict(), state_before)
        self.assertEqual(source.read_bytes(), source_bytes)

    def test_plot_configuration_apply_is_atomic_and_mouse_limits_update_open_fields(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "dialog_axes.s2p").resolve()
        self.app.watch_folder = folder.resolve()
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]
        dialog = panel.open_configuration()
        dialog.x_auto.set(False)
        dialog.x_start.set("1.2")
        dialog.x_stop.set("2.8")
        dialog.x_unit.set("GHz")
        dialog.y_auto.set(False)
        dialog.y_min.set("nan")
        dialog.y_max.set("10")
        with patch("app.messagebox.showerror") as showerror:
            dialog._apply()
        showerror.assert_called_once()
        self.assertTrue(panel.state.axes.x_auto)
        self.assertTrue(panel.state.axes.y_auto)

        dialog.y_min.set("-10")
        dialog.y_lock.set(True)
        with patch.object(panel, "redraw", wraps=panel.redraw) as redraw:
            dialog._apply()
        redraw.assert_called_once_with()
        self.assertEqual((panel.state.axes.x_start_hz, panel.state.axes.x_stop_hz), (1.2e9, 2.8e9))
        self.assertEqual((panel.state.axes.y_min, panel.state.axes.y_max), (-10, 10))

        axis = panel.figure.axes[0]
        axis.set_xlim(1.3, 2.7)
        axis.set_ylim(-8, 8)
        self.assertEqual(dialog.x_start.get(), "1.3")
        self.assertEqual(dialog.x_stop.get(), "2.7")
        self.assertEqual(dialog.y_min.get(), "-8")
        self.assertEqual(dialog.y_max.get(), "8")
        dialog._close()

    def test_settings_writer_is_disk_only_and_write_or_replace_failure_is_atomic(self):
        candidate = deepcopy(self.app.settings)
        candidate["sentinel"] = "disk-only"
        candidate["plotting_state"] = self.app.plotting_state.to_dict()
        self.app._write_settings(candidate)
        self.assertEqual(json.loads(self.app.settings_path.read_text(encoding="utf-8")), candidate)
        self.assertNotIn("sentinel", self.app.settings)

        before = self.app.settings_path.read_bytes()
        temporary = self.app.settings_path.with_suffix(self.app.settings_path.suffix + ".tmp")
        failed = dict(candidate, sentinel="failed")
        with patch.object(Path, "write_text", side_effect=OSError("temporary write blocked")):
            with self.assertRaisesRegex(SettingsWriteError, "temporary write"):
                self.app._write_settings(failed)
        self.assertEqual(self.app.settings_path.read_bytes(), before)
        self.assertFalse(temporary.exists())
        self.assertNotIn("sentinel", self.app.settings)

        with patch.object(Path, "replace", side_effect=OSError("replace blocked")):
            with self.assertRaisesRegex(SettingsWriteError, "atomic replace"):
                self.app._write_settings(failed)
        self.assertEqual(self.app.settings_path.read_bytes(), before)
        self.assertFalse(temporary.exists())
        self.assertNotIn("sentinel", self.app.settings)

    def test_layout_and_axis_modes_apply_transactionally_and_rollback_on_write_failure(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "layout_axes.s2p"
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]

        automatic_limits = panel.figure.axes[0].get_xlim()
        with (
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("temporary write blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            panel.figure.axes[0].set_xlim(1.2, 2.8)
        showerror.assert_called_once()
        self.assertTrue(panel.state.axes.x_auto)
        self.assertEqual(panel.figure.axes[0].get_xlim(), automatic_limits)

        layout = LayoutState(left=0.2, right=0.95, bottom=0.15, top=0.9, wspace=0.3, hspace=0.4)
        self.assertTrue(panel.persist_layout(layout))
        panel.redraw()
        self.assertAlmostEqual(panel.figure.subplotpars.left, 0.2)
        self.assertAlmostEqual(panel.figure.subplotpars.right, 0.95)

        dialog = panel.open_configuration()
        dialog.x_auto.set(False)
        dialog.x_mode.set("center_span")
        dialog.x_center.set("2")
        dialog.x_span.set("1")
        dialog.x_unit.set("GHz")
        dialog.y_auto.set(False)
        dialog.y_mode.set("center_span")
        dialog.y_center.set("-20")
        dialog.y_span.set("40")
        dialog.y_lock.set(True)
        dialog._apply()
        self.assertEqual((panel.state.axes.x_start_hz, panel.state.axes.x_stop_hz), (1.5e9, 2.5e9))
        self.assertEqual((panel.state.axes.y_min, panel.state.axes.y_max), (-40, 0))
        self.assertEqual((panel.state.axes.x_mode, panel.state.axes.y_mode), ("center_span", "center_span"))

        before_axes = deepcopy(panel.state.axes)
        before_limits = (panel.figure.axes[0].get_xlim(), panel.figure.axes[0].get_ylim())
        dialog.x_center.set("2.2")
        with (
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("temporary write blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            dialog._apply()
        showerror.assert_called_once()
        self.assertEqual(panel.state.axes, before_axes)
        self.assertEqual((panel.figure.axes[0].get_xlim(), panel.figure.axes[0].get_ylim()), before_limits)

        before_layout = deepcopy(panel.state.layout)
        before_subplot = panel.figure.subplotpars.left
        with (
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            self.assertFalse(panel.persist_layout(LayoutState(left=0.3)))
        showerror.assert_called_once()
        self.assertEqual(panel.state.layout, before_layout)
        self.assertAlmostEqual(panel.figure.subplotpars.left, before_subplot)

        dialog.x_auto.set(True)
        dialog.y_auto.set(True)
        dialog._apply()
        self.assertTrue(panel.state.axes.x_auto)
        self.assertTrue(panel.state.axes.y_auto)
        self.assertEqual((panel.state.axes.x_mode, panel.state.axes.y_mode), ("center_span", "center_span"))
        dialog._close()

    def test_persistent_widget_mutations_rollback_checkbox_listbox_model_and_figure(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        source = folder / "widget_rollback.s2p"
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.4 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(source))
        panel = self.app.plot_panels[0]
        model_before = deepcopy(self.app.plotting_state.to_dict())
        parameters_before = panel.selected_parameters()
        figure_before = [
            (tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines))
            for axis in panel.figure.axes
        ]

        self.app.auto_latest.set(False)
        with (
            patch.object(Path, "write_text", side_effect=OSError("temporary write blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            self.app._toggle_auto_latest()
        showerror.assert_called_once()
        self.assertTrue(self.app.auto_latest.get())
        self.assertEqual(self.app.plotting_state.to_dict(), model_before)

        s21_index = list(panel.parameters.get(0, "end")).index("S21")
        panel.parameters.selection_clear(0, "end")
        panel.parameters.selection_set(s21_index)
        with (
            patch.object(Path, "replace", side_effect=OSError("atomic replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            panel.apply_configuration()
        showerror.assert_called_once()
        self.assertEqual(panel.selected_parameters(), parameters_before)
        self.assertEqual(self.app.plotting_state.to_dict(), model_before)
        self.assertEqual(
            [(tuple(axis.get_xlim()), tuple(axis.get_ylim()), len(axis.lines)) for axis in panel.figure.axes],
            figure_before,
        )

    def test_native_subplot_tool_persists_once_and_survives_redraw_split_and_restart(self):
        from matplotlib.figure import Figure
        from matplotlib.widgets import SubplotTool

        panel = self.app.plot_panels[0]
        native_tool = SubplotTool(panel.figure, Figure(figsize=(6, 3)))
        with patch("ui_components.NavigationToolbar2Tk.configure_subplots", return_value=native_tool):
            tool = panel.toolbar.configure_subplots()
            callbacks_before = len(tool._sliders[0]._observers.callbacks.get("changed", {}))
            self.assertIs(panel.toolbar.configure_subplots(), tool)
            self.assertEqual(len(tool._sliders[0]._observers.callbacks.get("changed", {})), callbacks_before)

        tool._sliders[0].set_val(0.22)
        self.assertAlmostEqual(panel.state.layout.left, 0.22)
        self.assertAlmostEqual(panel.figure.subplotpars.left, 0.22)
        panel.redraw()
        self.assertAlmostEqual(panel.figure.subplotpars.left, 0.22)

        before = deepcopy(panel.state.layout)
        with (
            patch.object(self.app, "_write_settings", side_effect=SettingsWriteError("replace blocked")),
            patch("app.messagebox.showerror") as showerror,
        ):
            tool._sliders[0].set_val(0.3)
        showerror.assert_called_once()
        self.assertEqual(panel.state.layout, before)
        self.assertAlmostEqual(panel.figure.subplotpars.left, 0.22)
        self.assertAlmostEqual(tool._sliders[0].val, 0.22)

        self.app.split_count.set("3")
        self.app.apply_split_view()
        self.assertAlmostEqual(self.app.plot_panels[0].figure.subplotpars.left, 0.22)
        settings_path = self.app.settings_path
        self.app._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted
        self.assertAlmostEqual(restarted.plot_panels[0].figure.subplotpars.left, 0.22)

    def test_subplot_tool_private_api_mismatch_restores_geometry_without_callbacks(self):
        panel = self.app.plot_panels[0]
        layout_before = deepcopy(panel.state.layout)
        geometry_before = panel.state.layout.as_adjust_kwargs()
        partial_slider = MagicMock()
        incompatible_tool = MagicMock()
        incompatible_tool._sliders = [partial_slider] * 5

        def incompatible_native_tool(*_args):
            panel.figure.subplots_adjust(left=0.3, right=0.8)
            return incompatible_tool

        with (
            patch(
                "ui_components.NavigationToolbar2Tk.configure_subplots",
                side_effect=incompatible_native_tool,
            ),
            patch("ui_components.messagebox.showerror") as showerror,
        ):
            self.assertIs(panel.toolbar.configure_subplots(), incompatible_tool)

        showerror.assert_called_once()
        partial_slider.on_changed.assert_not_called()
        self.assertIsNone(panel.toolbar._subplot_observer_tool)
        self.assertEqual(panel.state.layout, layout_before)
        for name, value in geometry_before.items():
            self.assertAlmostEqual(getattr(panel.figure.subplotpars, name), value)

        missing_tool = object()
        with (
            patch("ui_components.NavigationToolbar2Tk.configure_subplots", return_value=missing_tool),
            patch("ui_components.messagebox.showerror") as showerror,
        ):
            self.assertIs(panel.toolbar.configure_subplots(), missing_tool)
        showerror.assert_called_once()
        self.assertIsNone(panel.toolbar._subplot_observer_tool)

    def test_missing_and_corrupt_pinned_reference_never_rebind_or_modify_source(self):
        folder = Path(tempfile.mkdtemp())
        self.app.watch_folder = folder.resolve()
        missing = (folder / "missing.s2p").resolve()
        self.app.plotting_state.pin_reference(missing)
        self.app._restore_plotting_trace_roles()
        self.assertIsNone(self.app.role_trace_path("Reference"))
        self.assertEqual(self.app.plotting_state.reference_path, trace_identity(missing))
        self.assertIn("Golden Sample missing", self.app.status.get())

        corrupt = (folder / "corrupt.s2p").resolve()
        corrupt.write_text("# Hz S RI R 50\n1000000000 1 0\n", encoding="utf-8")
        original = corrupt.read_bytes()
        self.app.plotting_state.pin_reference(corrupt)
        self.app._restore_plotting_trace_roles()
        self.assertIsNone(self.app.role_trace_path("Reference"))
        self.assertEqual(self.app.plotting_state.reference_path, trace_identity(corrupt))
        self.assertIn("Golden Sample corrupt or unsupported", self.app.status.get())
        self.assertEqual(corrupt.read_bytes(), original)

    def test_auto_latest_off_preserves_active_and_pinned_reference_when_new_latest_arrives(self):
        folder = Path(tempfile.mkdtemp())
        self.app.watch_folder = folder.resolve()
        first = (folder / "first.s2p").resolve()
        second = (folder / "second.s2p").resolve()
        payload = "# Hz S RI R 50\n1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
        first.write_text(payload, encoding="utf-8")
        second.write_text(payload, encoding="utf-8")
        os.utime(first, (100, 100))
        os.utime(second, (200, 200))
        self.assertTrue(self.app._load_path(first))
        self.app.plotting_state.pin_reference(first)
        self.app.plotting_state.set_active(first)
        self.app.plot_panels[0].state.axes.set_y(-30, -5, locked=True)
        self.app.plot_panels[0].redraw()
        self.app.auto_latest.set(False)
        self.app._toggle_auto_latest()

        self.assertTrue(self.app._load_path(second))
        self.assertEqual(self.app.role_trace_path("Reference"), first)
        self.assertEqual(self.app.role_trace_path("Active"), first)
        self.assertEqual(self.app.role_trace_path("Latest"), second)

        self.app.auto_latest.set(True)
        self.app._toggle_auto_latest()
        self.assertEqual(self.app.role_trace_path("Reference"), first)
        self.assertEqual(self.app.role_trace_path("Active"), second)
        self.assertEqual(
            (self.app.plot_panels[0].state.axes.y_min, self.app.plot_panels[0].state.axes.y_max),
            (-30, -5),
        )
        self.assertEqual(tuple(round(value, 6) for value in self.app.plot_panels[0].figure.axes[0].get_ylim()), (-30, -5))

    def test_loaded_reference_becomes_nonrenderable_when_missing_or_corrupt_and_recovers_only_after_validation(self):
        folder = Path(tempfile.mkdtemp())
        self.app.watch_folder = folder.resolve()
        reference = (folder / "reference.s2p").resolve()
        active = (folder / "active.s2p").resolve()
        valid = (
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 2 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n"
        )
        reference.write_text(valid, encoding="utf-8")
        active.write_text(valid, encoding="utf-8")
        self.assertTrue(self.app._load_path(reference))
        self.app.plotting_state.pin_reference(reference)
        panel = self.app.plot_panels[0]
        panel.state.add_marker(2e9, "Reference")
        panel.redraw()
        self.assertIn("reference.s2p", panel.marker_summary.get())

        reference.unlink()
        panel.redraw()
        self.app._refresh_trace_states()
        self.assertEqual(self.app.plotting_state.reference_path, trace_identity(reference))
        self.assertIsNone(self.app.role_trace_path("Reference"))
        self.assertIn("Missing", self.app.tree.set(str(reference), "visible"))
        self.assertIn("stale", panel.marker_summary.get())
        labels = [label for axis in panel.figure.axes for label in axis.get_legend_handles_labels()[1]]
        self.assertFalse(any("reference.s2p" in label for label in labels))

        reference.write_text("# Hz S RI R 50\n1000000000 1 0\n", encoding="utf-8")
        self.assertFalse(self.app._load_path(reference))
        panel.redraw()
        self.assertIsNone(self.app.role_trace_path("Reference"))
        self.assertIn("Corrupt", self.app.tree.set(str(reference), "visible"))
        self.assertIn("stale", panel.marker_summary.get())

        self.assertTrue(self.app._load_path(active))
        self.app.plotting_state.set_active(active)
        self.assertEqual(self.app.role_trace_path("Active"), active)
        self.assertIsNone(self.app.role_trace_path("Reference"))
        reference.write_text(valid, encoding="utf-8")
        self.assertTrue(self.app._load_path(reference))
        self.assertEqual(self.app.role_trace_path("Reference"), reference)

        reference.write_text("# Hz S RI R 50\n1000000000 1 0\n", encoding="utf-8")
        self.assertFalse(self.app._load_path(reference))
        settings_path = self.app.settings_path
        self.assertTrue(self.app._persist_plotting_candidate(deepcopy(self.app.plotting_state)))
        self.app.update_idletasks()
        self.app._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted
        self.assertEqual(restarted.plotting_state.reference_path, trace_identity(reference))
        self.assertIsNone(restarted.role_trace_path("Reference"))
        with patch("app.filedialog.askdirectory", return_value=str(folder)):
            restarted.choose_folder()
        self.assertIn("Golden Sample corrupt or unsupported", restarted.status.get())

    def test_unlocked_manual_y_is_one_shot_but_locked_y_persists_per_subplot_and_restart(self):
        folder = Path(tempfile.mkdtemp())
        source = (folder / "yrange.s2p").resolve()
        self.app.watch_folder = folder.resolve()
        source.write_text(
            "# Hz S RI R 50\n"
            "1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
            "2000000000 3 0 0.2 0 0.1 0 0.3 0\n"
            "3000000000 1 0 0.2 0 0.1 0 0.3 0\n",
            encoding="utf-8",
        )
        self.assertTrue(self.app._load_path(source))
        locked = self.app.plot_panels[0]
        unlocked = self.app.plot_panels[1]
        locked.state.axes.set_y(-20, 20, locked=True)
        locked.redraw()

        dialog = unlocked.open_configuration()
        dialog.y_auto.set(False)
        dialog.y_lock.set(False)
        dialog.y_min.set("-8")
        dialog.y_max.set("8")
        dialog._apply()
        self.assertEqual(tuple(round(value, 6) for value in unlocked.figure.axes[0].get_ylim()), (-8, 8))
        self.assertFalse(unlocked.state.axes.y_locked)

        unlocked.redraw()
        self.assertNotEqual(tuple(round(value, 6) for value in unlocked.figure.axes[0].get_ylim()), (-8, 8))
        self.assertTrue(unlocked.state.axes.y_auto)
        self.assertTrue(dialog.y_auto.get())
        self.assertEqual(dialog.y_min.get(), f"{unlocked.figure.axes[0].get_ylim()[0]:g}")
        self.assertEqual(dialog.y_max.get(), f"{unlocked.figure.axes[0].get_ylim()[1]:g}")
        self.assertEqual(tuple(round(value, 6) for value in locked.figure.axes[0].get_ylim()), (-20, 20))

        self.assertTrue(self.app._load_path(source))
        self.assertEqual(tuple(round(value, 6) for value in locked.figure.axes[0].get_ylim()), (-20, 20))
        self.assertNotEqual(tuple(round(value, 6) for value in unlocked.figure.axes[0].get_ylim()), (-8, 8))
        with patch("app.messagebox.showerror") as showerror:
            dialog.y_auto.set(False)
            dialog.y_min.set("inf")
            dialog.y_max.set("10")
            dialog._apply()
        showerror.assert_called_once()
        self.assertTrue(unlocked.state.axes.y_auto)

        settings_path = self.app.settings_path
        dialog._close()
        self.assertTrue(self.app._persist_plotting_candidate(deepcopy(self.app.plotting_state)))
        self.app.update_idletasks()
        self.app._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted
        self.assertEqual((restarted.plot_panels[0].state.axes.y_min, restarted.plot_panels[0].state.axes.y_max), (-20, 20))
        self.assertTrue(restarted.plot_panels[0].state.axes.y_locked)
        self.assertTrue(restarted.plot_panels[1].state.axes.y_auto)

    def test_duplicate_alias_keeps_distinct_source_paths_warning_removal_and_restart(self):
        folder = Path(tempfile.mkdtemp()).resolve()
        first = (folder / "fixture_a.s2p").resolve()
        second = (folder / "fixture_b.s2p").resolve()
        payload = "# Hz S RI R 50\n1000000000 1 0 0.2 0 0.1 0 0.3 0\n"
        first.write_text(payload, encoding="utf-8")
        second.write_text(payload, encoding="utf-8")
        self.app.watch_folder = folder
        self.assertTrue(self.app._load_path(first))
        self.assertTrue(self.app._load_path(second))
        self.app.plotting_state.set_alias(first, "Golden")
        self.app.plotting_state.set_alias(second, "Golden")
        self.app._refresh_trace_states()
        first_text = self.app.tree.item(str(first), "text")
        second_text = self.app.tree.item(str(second), "text")
        self.assertEqual(first_text, "Golden")
        self.assertEqual(second_text, "Golden")
        self.assertEqual(self.app.tree.set(str(first), "source"), "fixture_a.s2p")
        self.assertEqual(self.app.tree.set(str(second), "source"), "fixture_b.s2p")

        self.app.tree.selection_set(str(second))
        with (
            patch("app.simpledialog.askstring", return_value="Golden"),
            patch("app.messagebox.showwarning") as warning,
        ):
            self.app.rename_selected_display()
        warning.assert_called_once()
        warning_text = " ".join(str(value) for value in warning.call_args.args)
        self.assertIn(str(first), warning_text)
        self.assertIn(str(second), warning_text)

        self.app.plotting_state.set_alias(first, "")
        self.app._refresh_trace_states()
        self.assertEqual(self.app.tree.item(str(first), "text"), "fixture_a.s2p")
        self.app.plotting_state.pin_reference(first)
        self.app.plotting_state.set_active(second)
        self.app.plotting_state.auto_latest = False
        self.app.auto_latest.set(False)
        settings_path = self.app.settings_path
        self.assertTrue(self.app._persist_plotting_candidate(deepcopy(self.app.plotting_state)))
        self.app.update_idletasks()
        self.app._on_close()
        self.app = None
        with patch.object(MKTraceApp, "auto_find_na", lambda self: None):
            restarted = MKTraceApp(settings_path=settings_path)
        restarted.withdraw()
        restarted.update_idletasks()
        self.app = restarted
        self.assertEqual(restarted.traces, {})
        with patch("app.filedialog.askdirectory", return_value=str(folder)):
            restarted.choose_folder()
        self.assertEqual(restarted.tree.item(str(first), "text"), "fixture_a.s2p")
        self.assertEqual(restarted.tree.item(str(second), "text"), "Golden")
        self.assertNotEqual(restarted.tree.item(str(first), "text"), restarted.tree.item(str(second), "text"))


if __name__ == "__main__":
    unittest.main()
