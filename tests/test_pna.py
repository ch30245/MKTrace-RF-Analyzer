import asyncio
import re
import unittest
from pathlib import Path
import socket
import tempfile
import threading
import sys
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, str(Path(__file__).parents[1]))
from pna import (
    AnalyzerStateRestorationError,
    MAX_SCAN_HOSTS,
    MeasurementSetupResult,
    NaClient,
    ScpiError,
    _Session,
    _candidate_hosts,
    _scan_candidates,
    _wired_ipv4,
    analyzer_vendor,
    capture_file_name,
    discover_analyzers,
    _required_s_parameters,
)


class FakeKeysightSession:
    def __init__(
        self,
        *,
        catalog='"MeasureS11,S11,MeasureS21,S21,MeasureS12,S12,MeasureS22,S22"',
        channel=1,
        mnum=7,
        active_mnum=None,
        trigger="IMM",
        mode="CONT",
        snp_format="MA",
        payload=b"# Hz S RI R 50\n1e9 0.1 0 0.8 0 0.01 0 0.2 0\n",
        error_counts=None,
        errors=None,
        sweep_timeout=False,
        transfer_error=None,
        fail_writes=None,
    ):
        self.catalog = catalog
        self.channel = channel
        # CALC<ch>:PAR:MNUM (channel selection) and SYST:ACT:MEAS:NUMB (front-panel
        # active measurement) are independent nodes on real hardware; a 2026-08-13
        # N5247B session found them holding different values at the same instant.
        # Default them apart so that confusing the two is detectable by every test
        # here, not only by the one that sets them explicitly.
        self.current_mnum = mnum
        self.original_mnum = mnum + 100 if active_mnum is None else active_mnum
        self.trigger = trigger
        self.current_mode = mode
        self.current_format = snp_format
        self.payload = payload
        self.error_counts = list(error_counts or [])
        self.errors = list(errors or [])
        self.sweep_timeout = sweep_timeout
        self.transfer_error = transfer_error
        self.fail_writes = set(fail_writes or [])
        self.commands = []
        self.opc_count = 0

    def write(self, command):
        self.commands.append(command)
        if command in self.fail_writes:
            raise OSError(f"synthetic write failure: {command}")
        if ":PAR:SEL " in command:
            self.current_mnum = 99
        elif ":PAR:MNUM " in command:
            self.current_mnum = int(command.split()[-1].split(",", 1)[0])
        elif ":SWE:MODE " in command:
            self.current_mode = command.rsplit(" ", 1)[-1]
        elif command.startswith("MMEM:STOR:TRAC:FORM:SNP "):
            self.current_format = command.rsplit(" ", 1)[-1]
        elif ":PAR:DEF:EXT " in command:
            match = re.fullmatch(r"CALC\d+:PAR:DEF:EXT '((?:''|[^'])*)','([^']+)'", command)
            if match is None:
                raise AssertionError(command)
            name = match.group(1).replace("''", "'")
            parameter = match.group(2).upper()
            pairs = list(self._catalog_pairs())
            pairs.append((name, parameter))
            self._set_catalog_pairs(pairs)
        elif ":PAR:DEL " in command:
            match = re.fullmatch(r"CALC\d+:PAR:DEL '((?:''|[^'])*)'", command)
            if match is None:
                raise AssertionError(command)
            name = match.group(1).replace("''", "'")
            self._set_catalog_pairs([pair for pair in self._catalog_pairs() if pair[0] != name])

    def _catalog_pairs(self):
        fields = [field.strip().strip('"') for field in self.catalog.strip().strip('"').split(",") if field]
        return tuple((fields[index], fields[index + 1]) for index in range(0, len(fields), 2))

    def _set_catalog_pairs(self, pairs):
        self.catalog = '"' + ",".join(value for pair in pairs for value in pair) + '"'

    def query(self, command):
        self.commands.append(command)
        if command == "SYST:ERR:COUN?":
            return str(self.error_counts.pop(0) if self.error_counts else 0)
        if command == "SYST:ERR?":
            return self.errors.pop(0) if self.errors else "+0,No error"
        if command == "SYST:ACT:CHAN?":
            return str(self.channel)
        if command == "SYST:ACT:MEAS:NUMB?":
            return str(self.original_mnum)
        if command == "TRIG:SOUR?":
            return self.trigger
        if command == f"SENS{self.channel}:SWE:MODE?":
            return self.current_mode
        if command == "MMEM:STOR:TRAC:FORM:SNP?":
            return self.current_format
        if command == f"CALC{self.channel}:PAR:CAT:EXT?":
            return self.catalog
        if command == f"CALC{self.channel}:PAR:MNUM?":
            return str(self.current_mnum)
        if command == "*OPC?":
            self.opc_count += 1
            if self.opc_count == 1 and self.sweep_timeout:
                raise TimeoutError("synthetic sweep timeout")
            if self.opc_count == 1:
                self.current_mode = "HOLD"
            return "+1"
        raise AssertionError(command)

    def query_block(self, command):
        self.commands.append(command)
        if self.transfer_error is not None:
            raise self.transfer_error
        return self.payload


class PnaTests(unittest.TestCase):
    @staticmethod
    def _touchstone_payload() -> bytes:
        return b"# Hz S RI R 50\n1e9 0.1 0 0.8 0 0.01 0 0.2 0\n"

    def test_rejects_invalid_port_count_before_network_use(self):
        with self.assertRaises(ValueError):
            NaClient("127.0.0.1").capture(Path("."), 3)

    def test_store_payload_validates_complete_touchstone_before_atomic_replace(self):
        folder = Path(tempfile.mkdtemp())
        target = folder / "DUT.s2p"
        temporary = folder / "DUT.s2p.part"
        original = b"# Hz S RI R 50\n1e9 1 0 0 0 0 0 1 0\n"
        target.write_bytes(original)
        malformed_payloads = (
            b"# Hz S RI R 50\n1e9 1 0 0 0",
            b"# Hz S XYZ R 50\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R 50\n1e9 nan 0 0 0 0 0 1 0\n",
            b"# Hz S RI X 50\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R bogus\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R 50 GARBAGE\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R nan\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R 0\n1e9 1 0 0 0 0 0 1 0\n",
            b"# Hz S RI R 50\n1e9 1 0\n",
        )

        for payload in malformed_payloads:
            with self.subTest(payload=payload), self.assertRaisesRegex(ScpiError, "failed validation"):
                NaClient._store_payload(payload, folder, target, temporary)
            self.assertEqual(target.read_bytes(), original)
            self.assertFalse(temporary.exists())

        replacement = self._touchstone_payload()
        NaClient._store_payload(replacement, folder, target, temporary)
        self.assertEqual(target.read_bytes(), replacement)
        self.assertFalse(temporary.exists())

    def test_store_payload_accepts_strict_option_with_valid_inline_comment(self):
        folder = Path(tempfile.mkdtemp())
        target = folder / "commented.s1p"
        temporary = folder / "commented.s1p.part"
        payload = b"# Hz S RI R 50 ! validated fixture\n1e9 0.25 -0.1\n"

        NaClient._store_payload(payload, folder, target, temporary)

        self.assertEqual(target.read_bytes(), payload)
        self.assertFalse(temporary.exists())

    def test_session_sets_bounded_connect_and_io_timeouts_and_closes_idempotently(self):
        fake_socket = MagicMock()
        reader = MagicMock()
        fake_socket.makefile.return_value = reader

        with patch("pna.socket.create_connection", return_value=fake_socket) as create_connection:
            session = _Session("192.0.2.40", 5025, timeout=12.5)
            session.close()
            session.close()

        create_connection.assert_called_once_with(("192.0.2.40", 5025), timeout=10)
        fake_socket.settimeout.assert_called_once_with(12.5)
        fake_socket.makefile.assert_called_once_with("rb")
        fake_socket.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        fake_socket.close.assert_called_once_with()
        reader.close.assert_called_once_with()

    def test_abort_active_session_closes_current_socket_session(self):
        client = NaClient("192.0.2.40")
        session = MagicMock()
        client._set_active_session(session)

        client.abort_active_session()

        session.close.assert_called_once_with()

    def test_vendor_detection(self):
        self.assertEqual(analyzer_vendor("Keysight Technologies,N5247B,123,A.14"), "keysight")
        self.assertEqual(analyzer_vendor("Rohde&Schwarz,ZVA24,123,4.10"), "rohde-schwarz")
        self.assertEqual(analyzer_vendor("Unknown,Model,1,1"), "unknown")

    def test_required_s_parameter_order_matches_touchstone_port_order(self):
        self.assertEqual(_required_s_parameters(1), ("S11",))
        self.assertEqual(_required_s_parameters(2), ("S11", "S21", "S12", "S22"))
        self.assertEqual(len(_required_s_parameters(4)), 16)
        self.assertEqual(_required_s_parameters(4)[:5], ("S11", "S21", "S31", "S41", "S12"))
        with self.assertRaises(ValueError):
            _required_s_parameters(3)

    def test_keysight_trace_setup_adds_only_missing_measurements_and_restores_selection(self):
        session = FakeKeysightSession(catalog='"ExistingS11,S11"', mnum=7)
        stages = []

        result = NaClient("127.0.0.1")._configure_keysight_measurements(
            session,
            "Keysight Technologies,N5247B,123,A.14",
            _required_s_parameters(2),
            stages.append,
            None,
        )

        self.assertIsInstance(result, MeasurementSetupResult)
        self.assertEqual(result.existing_parameters, ("S11",))
        self.assertEqual(
            result.created_measurements,
            (
                ("MKTRACE_CH1_S21", "S21"),
                ("MKTRACE_CH1_S12", "S12"),
                ("MKTRACE_CH1_S22", "S22"),
            ),
        )
        self.assertEqual({parameter for _name, parameter in result.final_catalog}, {"S11", "S21", "S12", "S22"})
        self.assertEqual(session.current_mnum, 7)
        self.assertIn("CALC1:PAR:MNUM 7,fast", session.commands)
        self.assertFalse(any(":PAR:DEL " in command for command in session.commands))
        self.assertEqual(stages[0], "Reading NA measurements")
        self.assertEqual(stages[-1], "NA measurements ready")

    def test_keysight_trace_setup_is_idempotent_when_matrix_is_complete(self):
        session = FakeKeysightSession()

        result = NaClient("127.0.0.1")._configure_keysight_measurements(
            session,
            "Keysight Technologies,N5247B,123,A.14",
            _required_s_parameters(2),
            None,
            None,
        )

        self.assertEqual(result.created_measurements, ())
        self.assertFalse(any(":PAR:DEF:EXT " in command for command in session.commands))
        self.assertFalse(any(":PAR:DEL " in command for command in session.commands))
        self.assertFalse(any(":PAR:MNUM " in command for command in session.commands))

    def test_keysight_trace_setup_uses_unique_owned_name_without_rebinding(self):
        session = FakeKeysightSession(catalog='"ExistingS11,S11,MKTRACE_CH1_S21,Gain"')

        result = NaClient("127.0.0.1")._configure_keysight_measurements(
            session,
            "Keysight Technologies,N5247B,123,A.14",
            _required_s_parameters(2),
            None,
            None,
        )

        self.assertIn(("MKTRACE_CH1_S21_2", "S21"), result.created_measurements)
        self.assertIn(("MKTRACE_CH1_S21", "GAIN"), result.final_catalog)

    def test_keysight_trace_setup_failure_rolls_back_only_created_measurements(self):
        failure = "CALC1:PAR:DEF:EXT 'MKTRACE_CH1_S12','S12'"
        session = FakeKeysightSession(catalog='"ExistingS11,S11"', fail_writes={failure})

        with self.assertRaisesRegex(OSError, "synthetic write failure"):
            NaClient("127.0.0.1")._configure_keysight_measurements(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                _required_s_parameters(2),
                None,
                None,
            )

        self.assertEqual(session._catalog_pairs(), (("ExistingS11", "S11"),))
        self.assertIn("CALC1:PAR:DEL 'MKTRACE_CH1_S21'", session.commands)
        self.assertNotIn("CALC1:PAR:DEL 'ExistingS11'", session.commands)
        self.assertEqual(session.current_mnum, 7)

    def test_keysight_trace_setup_ambiguous_write_failure_rolls_back_query_back_owned_name(self):
        class AcceptedThenFailedSession(FakeKeysightSession):
            def write(self, command):
                super().write(command)
                if command == "CALC1:PAR:DEF:EXT 'MKTRACE_CH1_S21','S21'":
                    raise OSError("synthetic transport failure after acceptance")

        session = AcceptedThenFailedSession(catalog='"ExistingS11,S11"')

        with self.assertRaisesRegex(OSError, "after acceptance"):
            NaClient("127.0.0.1")._configure_keysight_measurements(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                _required_s_parameters(2),
                None,
                None,
            )

        self.assertEqual(session._catalog_pairs(), (("ExistingS11", "S11"),))
        self.assertIn("CALC1:PAR:DEL 'MKTRACE_CH1_S21'", session.commands)
        self.assertNotIn("CALC1:PAR:DEL 'ExistingS11'", session.commands)

    def test_keysight_trace_setup_read_failure_before_mutation_is_not_false_restoration_failure(self):
        class SelectionReadFailureSession(FakeKeysightSession):
            def query(self, command):
                if command == "CALC1:PAR:MNUM?":
                    raise OSError("synthetic selection query failure")
                return super().query(command)

        session = SelectionReadFailureSession(catalog='"ExistingS11,S11"')

        with self.assertRaisesRegex(OSError, "selection query failure"):
            NaClient("127.0.0.1")._configure_keysight_measurements(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                _required_s_parameters(2),
                None,
                None,
            )

        self.assertFalse(any(":PAR:DEF:EXT " in command for command in session.commands))
        self.assertFalse(any(":PAR:DEL " in command for command in session.commands))

    def test_keysight_trace_setup_cancellation_rolls_back_and_restores(self):
        session = FakeKeysightSession(catalog='"ExistingS11,S11"')
        cancel = threading.Event()

        def progress(stage):
            if stage == "Adding S21":
                cancel.set()

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            NaClient("127.0.0.1")._configure_keysight_measurements(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                _required_s_parameters(2),
                progress,
                cancel,
            )

        self.assertEqual(session._catalog_pairs(), (("ExistingS11", "S11"),))
        self.assertFalse(any(":PAR:DEF:EXT " in command for command in session.commands))

    def test_keysight_trace_setup_rollback_failure_is_structured_restoration_failure(self):
        add_failure = "CALC1:PAR:DEF:EXT 'MKTRACE_CH1_S12','S12'"
        delete_failure = "CALC1:PAR:DEL 'MKTRACE_CH1_S21'"
        session = FakeKeysightSession(
            catalog='"ExistingS11,S11"',
            fail_writes={add_failure, delete_failure},
        )

        with self.assertRaises(AnalyzerStateRestorationError) as raised:
            NaClient("127.0.0.1")._configure_keysight_measurements(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                _required_s_parameters(2),
                None,
                None,
            )

        self.assertTrue(any("measurement rollback" in item for item in raised.exception.restoration_errors))
        self.assertFalse(raised.exception.cancelled)

    def test_public_trace_setup_rejects_unsupported_vendor_before_any_write(self):
        session = MagicMock()
        session.query.return_value = "Rohde&Schwarz,ZVA24,123,4.10"

        with patch("pna._Session", return_value=session):
            with self.assertRaisesRegex(ScpiError, "supported only for Keysight"):
                NaClient("192.0.2.1").configure_measurements(2)

        session.write.assert_not_called()
        session.close.assert_called_once_with()

    def test_manual_capture_file_name(self):
        self.assertEqual(capture_file_name("DUT_A_Bias_3V", 2), "DUT_A_Bias_3V.s2p")
        self.assertEqual(capture_file_name("copied name.s4p", 2), "copied name.s2p")
        with self.assertRaises(ValueError):
            capture_file_name("bad/name", 2)
        with self.assertRaises(ValueError):
            capture_file_name("CON", 2)
        for reserved in ("CON.txt", "PRN.dat", "AUX.csv", "NUL.bin", "COM1.log", "LPT1.xxx"):
            with self.subTest(reserved=reserved), self.assertRaises(ValueError):
                capture_file_name(reserved, 2)
        for unsafe in ("trailing ", "trailing."):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                capture_file_name(unsafe, 2)

    def test_rs_zva_capture_command_and_file_transfer(self):
        class FakeSession:
            def __init__(self):
                self.commands = []

            def write(self, command):
                self.commands.append(command)

            def query(self, command):
                self.commands.append(command)
                return {
                    "INIT1:CONT?": "1",
                    "SENS1:CORR:STAT?": "1",
                    "*OPC?": "+1",
                    "SYST:ERR?": "+0,No error",
                }[command]

            def query_block(self, command):
                self.commands.append(command)
                return PnaTests._touchstone_payload()

        folder = Path(tempfile.mkdtemp())
        session = FakeSession()
        result = NaClient("127.0.0.1")._capture_rs_zva(
            session, "Rohde&Schwarz,ZVA24,123,4.10", folder, 2
        )
        self.assertTrue(result.path.exists())
        self.assertTrue(any("PORTS:INCOMP" in command for command in session.commands))
        self.assertTrue(any(command.startswith("MMEM:DATA?") for command in session.commands))
        self.assertIn("INIT1:CONT OFF", session.commands)
        restore_index = session.commands.index("INIT1:CONT ON")
        self.assertEqual(session.commands[restore_index + 1], "INIT1:CONT?")
        self.assertEqual(result.restoration_warnings, ())

    def test_keysight_state_restore_success(self):
        folder = Path(tempfile.mkdtemp())
        session = FakeKeysightSession()
        result = NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", folder, 2
        )

        self.assertTrue(result.path.exists())
        self.assertIn('CALC1:PAR:SEL "MeasureS11",fast', session.commands)
        self.assertEqual(session.commands.count("SENS1:SWE:MODE SING"), 1)
        self.assertLess(
            session.commands.index("SENS1:SWE:MODE SING"),
            next(index for index, command in enumerate(session.commands) if "SNP:PORTS:SAVE" in command),
        )
        sweep_index = session.commands.index("SENS1:SWE:MODE SING")
        first_opc_index = session.commands.index("*OPC?", sweep_index)
        save_index = next(index for index, command in enumerate(session.commands) if "SNP:PORTS:SAVE" in command)
        self.assertLess(first_opc_index, save_index)
        self.assertIn("MMEM:STOR:TRAC:FORM:SNP RI", session.commands)
        self.assertIn("MMEM:STOR:TRAC:FORM:SNP MA", session.commands)
        self.assertIn("CALC1:PAR:MNUM 7,fast", session.commands)
        self.assertIn("CALC1:PAR:MNUM?", session.commands)
        self.assertIn("SENS1:SWE:MODE CONT", session.commands)
        self.assertEqual(session.current_mnum, 7)
        self.assertEqual(session.current_format, "MA")
        self.assertEqual(session.current_mode, "CONT")
        self.assertTrue(any(command.startswith("MMEM:DEL") for command in session.commands))
        self.assertEqual(result.restoration_warnings, ())

    def test_keysight_restores_channel_selection_not_front_panel_active_measurement(self):
        # Hardware finding, N5247B firmware A.14.00.23, 2026-08-13: CALC<ch>:PAR:MNUM
        # and SYST:ACT:MEAS:NUMB are independent nodes. Writing the former does not
        # move the latter, so a capture that saves the front-panel active measurement
        # and writes it into the channel selection leaves the channel pointing at a
        # different measurement while its own query-back still confirms the write.
        # Give the two nodes different values so that confusing them is detectable.
        folder = Path(tempfile.mkdtemp())
        session = FakeKeysightSession(mnum=2, active_mnum=5)

        result = NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", folder, 2
        )

        self.assertEqual(result.restoration_warnings, ())
        self.assertEqual(session.current_mnum, 2)
        self.assertIn("CALC1:PAR:MNUM 2,fast", session.commands)
        self.assertNotIn("CALC1:PAR:MNUM 5,fast", session.commands)
        self.assertFalse(
            [command for command in session.commands if command.startswith("SYST:ACT:MEAS:NUMB ")],
            "the front-panel active measurement must never be written",
        )

    def test_na_client_closes_session_only_after_keysight_state_restoration(self):
        class OrderedSession(FakeKeysightSession):
            def query(self, command):
                if command == "*IDN?":
                    self.commands.append(command)
                    return "Keysight Technologies,N5247B,123,A.14"
                return super().query(command)

            def close(self):
                self.commands.append("SESSION:CLOSE")

        session = OrderedSession()
        with patch("pna._Session", return_value=session):
            result = NaClient("192.0.2.1").capture(Path(tempfile.mkdtemp()), 2, "ordered")

        close_index = session.commands.index("SESSION:CLOSE")
        self.assertLess(session.commands.index("MMEM:STOR:TRAC:FORM:SNP MA"), close_index)
        self.assertLess(session.commands.index("CALC1:PAR:MNUM 7,fast"), close_index)
        self.assertLess(session.commands.index("SENS1:SWE:MODE CONT"), close_index)
        self.assertTrue(result.path.exists())

    def test_keysight_snp_state_is_canonicalized_before_any_state_change(self):
        malicious_values = (
            "MA;SYST:PRES",
            "RI\nSYST:PRES",
            "MA,RI",
            "LOG",
            '"DB;SYST:PRES"',
        )
        for response in malicious_values:
            with self.subTest(response=response):
                session = FakeKeysightSession(snp_format=response)
                with self.assertRaisesRegex(ScpiError, "SNP format response"):
                    NaClient("127.0.0.1")._capture_keysight(
                        session,
                        "Keysight Technologies,N5247B,123,A.14",
                        Path(tempfile.mkdtemp()),
                        2,
                    )
                self.assertFalse(any(":PAR:SEL " in command for command in session.commands))
                self.assertFalse(any(":SWE:MODE " in command for command in session.commands))
                self.assertFalse(
                    any(command.startswith("MMEM:STOR:TRAC:FORM:SNP ") for command in session.commands)
                )

        quoted = FakeKeysightSession(snp_format='"db"')
        NaClient("127.0.0.1")._capture_keysight(
            quoted,
            "Keysight Technologies,N5247B,123,A.14",
            Path(tempfile.mkdtemp()),
            2,
        )
        self.assertIn("MMEM:STOR:TRAC:FORM:SNP DB", quoted.commands)

    def test_cancelled_capture_and_restore_failure_are_structurally_separate(self):
        cancel = threading.Event()

        class CancelledTransfer(FakeKeysightSession):
            def query_block(self, command):
                self.commands.append(command)
                cancel.set()
                raise OSError("synthetic socket abort")

        session = CancelledTransfer(fail_writes={"MMEM:STOR:TRAC:FORM:SNP MA"})
        with self.assertRaises(AnalyzerStateRestorationError) as raised:
            NaClient("127.0.0.1")._capture_keysight(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                Path(tempfile.mkdtemp()),
                2,
                cancel_event=cancel,
            )

        self.assertTrue(raised.exception.cancelled)
        self.assertIsInstance(raised.exception.operation_error, OSError)
        self.assertTrue(any("SNP format" in item for item in raised.exception.restoration_errors))

    def test_keysight_restore_failure_is_reported(self):
        result = NaClient("127.0.0.1")._capture_keysight(
            FakeKeysightSession(fail_writes={"MMEM:STOR:TRAC:FORM:SNP MA"}),
            "Keysight Technologies,N5247B,123,A.14",
            Path(tempfile.mkdtemp()),
            2,
        )

        self.assertTrue(any("SNP format" in warning for warning in result.restoration_warnings))

    def test_keysight_capture_exception_still_restores_state(self):
        session = FakeKeysightSession(transfer_error=ConnectionError("synthetic transfer failure"))
        with self.assertRaises(ConnectionError):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )

        self.assertIn("MMEM:STOR:TRAC:FORM:SNP MA", session.commands)
        self.assertIn("CALC1:PAR:MNUM 7,fast", session.commands)
        self.assertIn("SENS1:SWE:MODE CONT", session.commands)
        self.assertTrue(any(command.startswith("MMEM:DEL") for command in session.commands))

    def test_keysight_cancellation_after_sweep_restores_state_and_never_saves(self):
        session = FakeKeysightSession()
        cancel = threading.Event()

        def progress(stage):
            if stage == "Sweep complete":
                cancel.set()

        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            NaClient("127.0.0.1")._capture_keysight(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                Path(tempfile.mkdtemp()),
                2,
                progress=progress,
                cancel_event=cancel,
            )

        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))
        self.assertIn("CALC1:PAR:MNUM 7,fast", session.commands)
        self.assertIn("SENS1:SWE:MODE CONT", session.commands)

    def test_keysight_sweep_timeout_does_not_save_or_replace_existing_file(self):
        folder = Path(tempfile.mkdtemp())
        existing = folder / "DUT.s2p"
        original = b"# original valid file\n"
        existing.write_bytes(original)
        session = FakeKeysightSession(sweep_timeout=True)

        with self.assertRaisesRegex(TimeoutError, "sweep timeout"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", folder, 2, "DUT"
            )

        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))
        self.assertEqual(existing.read_bytes(), original)
        self.assertFalse((folder / "DUT.s2p.part").exists())

    def test_keysight_sweep_scpi_error_does_not_save(self):
        session = FakeKeysightSession(
            error_counts=[0, 0, 1, 0],
            errors=["-222,Synthetic sweep error"],
        )
        with self.assertRaisesRegex(ScpiError, "Synthetic sweep error"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))

    def test_keysight_selects_s11_by_priority(self):
        session = FakeKeysightSession(
            catalog='"FirstS21,S21,MeasureS12,S12,MeasureS22,S22,PreferredS11,S11"'
        )
        NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
        )
        self.assertIn('CALC1:PAR:SEL "PreferredS11",fast', session.commands)

    def test_keysight_capture_rejects_missing_matrix_before_sweep_save_or_replacement(self):
        folder = Path(tempfile.mkdtemp())
        target = folder / "DUT.s2p"
        original = self._touchstone_payload()
        target.write_bytes(original)
        session = FakeKeysightSession(catalog='"OnlyS11,S11"')

        with self.assertRaisesRegex(ScpiError, "S21, S12, S22"):
            NaClient("127.0.0.1")._capture_keysight(
                session,
                "Keysight Technologies,N5247B,123,A.14",
                folder,
                2,
                "DUT",
            )

        self.assertFalse(any(":PAR:SEL " in command for command in session.commands))
        self.assertNotIn("SENS1:SWE:MODE SING", session.commands)
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))
        self.assertEqual(target.read_bytes(), original)
        self.assertFalse((folder / "DUT.s2p.part").exists())

    def test_keysight_rejects_incomplete_matrix_when_s11_is_absent(self):
        session = FakeKeysightSession(catalog='"InvalidS33,S33,MeasureS21,S21,MeasureS12,S12"')
        with self.assertRaisesRegex(ScpiError, "missing required S-parameter"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertFalse(any(":PAR:SEL " in command for command in session.commands))
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))

    def test_keysight_rejects_incompatible_port_measurement(self):
        session = FakeKeysightSession(catalog='"OnlyS33,S33"')
        with self.assertRaisesRegex(ScpiError, "missing required S-parameter"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertFalse(any(":PAR:SEL " in command for command in session.commands))
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))

    def test_keysight_rejects_mixed_mode_and_custom_measurements(self):
        session = FakeKeysightSession(catalog='"Mixed,SDS21,Receiver,A/R1,Gain,Gain"')
        with self.assertRaisesRegex(ScpiError, "missing required S-parameter"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 4
            )

    def test_keysight_preserves_original_hold_mode(self):
        session = FakeKeysightSession(mode="HOLD")
        result = NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
        )
        self.assertIn("SENS1:SWE:MODE HOLD", session.commands)
        self.assertEqual(session.current_mode, "HOLD")
        self.assertEqual(result.restoration_warnings, ())

    def test_keysight_manual_trigger_is_rejected_without_sweep_or_save(self):
        session = FakeKeysightSession(trigger="MAN")
        with self.assertRaisesRegex(ScpiError, "MANUAL trigger"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertNotIn("SENS1:SWE:MODE SING", session.commands)
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))

    def test_keysight_external_trigger_is_rejected_without_sweep_or_save(self):
        session = FakeKeysightSession(trigger="EXT")
        with self.assertRaisesRegex(ScpiError, "EXTERNAL trigger"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertNotIn("SENS1:SWE:MODE SING", session.commands)
        self.assertFalse(any("SNP:PORTS:SAVE" in command for command in session.commands))

    def test_keysight_correction_off_warning_is_preserved(self):
        payload = b"! Correction: S11(Off)\n# Hz S RI R 50\n1e9 0.1 0\n"
        result = NaClient("127.0.0.1")._capture_keysight(
            FakeKeysightSession(payload=payload),
            "Keysight Technologies,N5247B,123,A.14",
            Path(tempfile.mkdtemp()),
            1,
        )
        self.assertTrue(result.correction_warning)

    def test_keysight_progress_reports_sweep_before_save(self):
        stages = []
        NaClient("127.0.0.1")._capture_keysight(
            FakeKeysightSession(),
            "Keysight Technologies,N5247B,123,A.14",
            Path(tempfile.mkdtemp()),
            2,
            progress=stages.append,
        )
        self.assertEqual(
            stages,
            ["Preparing measurement", "Sweeping", "Sweep complete", "Saving Touchstone", "Loading trace"],
        )

    def test_keysight_each_capture_has_exactly_one_fresh_sweep(self):
        sessions = [FakeKeysightSession(), FakeKeysightSession()]
        for session in sessions:
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertEqual([session.commands.count("SENS1:SWE:MODE SING") for session in sessions], [1, 1])

    def test_keysight_uses_active_channel_for_selection_sweep_and_save(self):
        session = FakeKeysightSession(channel=2)
        NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
        )
        self.assertIn('CALC2:PAR:SEL "MeasureS11",fast', session.commands)
        self.assertIn("SENS2:SWE:MODE SING", session.commands)
        self.assertTrue(any(command.startswith("CALC2:DATA:SNP:PORTS:SAVE") for command in session.commands))

    def test_keysight_required_state_query_failure_aborts_before_change(self):
        class StateQueryFailure(FakeKeysightSession):
            def query(self, command):
                if command == f"CALC{self.channel}:PAR:MNUM?":
                    self.commands.append(command)
                    raise TimeoutError("synthetic state query timeout")
                return super().query(command)

        session = StateQueryFailure()
        with self.assertRaisesRegex(TimeoutError, "state query timeout"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
            )
        self.assertFalse(any(":PAR:SEL " in command for command in session.commands))
        self.assertFalse(any(":SWE:MODE " in command for command in session.commands))

    def test_keysight_restore_query_back_failure_is_reported(self):
        class BadMnumQueryBack(FakeKeysightSession):
            # The capture reads this node twice: once to save the original value and
            # once to verify the restore. Answer the save truthfully and corrupt only
            # the query-back, so the mismatch under test is the restoration itself.
            def __init__(self):
                super().__init__()
                self.mnum_reads = 0

            def query(self, command):
                if command == f"CALC{self.channel}:PAR:MNUM?":
                    self.commands.append(command)
                    self.mnum_reads += 1
                    if self.mnum_reads == 1:
                        return str(self.current_mnum)
                    return str(self.current_mnum + 1)
                return super().query(command)

        result = NaClient("127.0.0.1")._capture_keysight(
            BadMnumQueryBack(),
            "Keysight Technologies,N5247B,123,A.14",
            Path(tempfile.mkdtemp()),
            2,
        )
        self.assertTrue(any("selected measurement" in warning for warning in result.restoration_warnings))
        self.assertTrue(any("query-back" in warning for warning in result.restoration_warnings))

    def test_keysight_save_scpi_error_does_not_create_final_output(self):
        folder = Path(tempfile.mkdtemp())
        session = FakeKeysightSession(
            error_counts=[0, 0, 0, 1, 0],
            errors=["-256,Synthetic save error"],
        )
        with self.assertRaisesRegex(ScpiError, "Synthetic save error"):
            NaClient("127.0.0.1")._capture_keysight(
                session, "Keysight Technologies,N5247B,123,A.14", folder, 2, "failed_save"
            )
        self.assertTrue(any("SNP:PORTS:SAVE" in command for command in session.commands))
        self.assertFalse((folder / "failed_save.s2p").exists())
        self.assertTrue(any(command.startswith("MMEM:DEL") for command in session.commands))

    def test_keysight_restoration_scpi_error_is_reported_as_warning(self):
        session = FakeKeysightSession(
            error_counts=[0, 0, 0, 0, 1],
            errors=["-221,Synthetic restoration error"],
        )
        result = NaClient("127.0.0.1")._capture_keysight(
            session, "Keysight Technologies,N5247B,123,A.14", Path(tempfile.mkdtemp()), 2
        )
        self.assertTrue(any("SCPI error queue" in warning for warning in result.restoration_warnings))

    def test_rs_state_query_failure_aborts_before_change(self):
        class FakeSession:
            def __init__(self):
                self.writes = []

            def write(self, command):
                self.writes.append(command)

            def query(self, command):
                if command == "INIT1:CONT?":
                    raise OSError("query failed")
                raise AssertionError(command)

        session = FakeSession()
        with self.assertRaises(OSError):
            NaClient("127.0.0.1")._capture_rs_zva(
                session, "Rohde&Schwarz,ZVA24,123,4.10", Path(tempfile.mkdtemp()), 2
            )
        self.assertEqual(session.writes, [])

    def test_rs_continuous_restore_query_back_failure_is_reported(self):
        class BadRestoreQuerySession:
            def __init__(self):
                self.commands = []
                self.restore_written = False

            def write(self, command):
                self.commands.append(command)
                if command == "INIT1:CONT ON":
                    self.restore_written = True

            def query(self, command):
                self.commands.append(command)
                if command == "INIT1:CONT?":
                    return "0" if self.restore_written else "1"
                return {
                    "SENS1:CORR:STAT?": "1",
                    "*OPC?": "+1",
                    "SYST:ERR?": "+0,No error",
                }[command]

            def query_block(self, command):
                self.commands.append(command)
                return PnaTests._touchstone_payload()

        result = NaClient("127.0.0.1")._capture_rs_zva(
            BadRestoreQuerySession(),
            "Rohde&Schwarz,ZVA24,123,4.10",
            Path(tempfile.mkdtemp()),
            2,
        )

        self.assertTrue(any("continuous sweep" in warning for warning in result.restoration_warnings))
        self.assertTrue(any("query-back" in warning for warning in result.restoration_warnings))

    def test_rs_restore_query_back_success_with_error_queue_failure_is_reported(self):
        class RestoreErrorQueueSession:
            def __init__(self):
                self.commands = []
                self.error_queries = 0

            def write(self, command):
                self.commands.append(command)

            def query(self, command):
                self.commands.append(command)
                if command == "INIT1:CONT?":
                    return "1"
                if command == "SYST:ERR?":
                    self.error_queries += 1
                    if self.error_queries == 2:
                        return "-221,Restoration state rejected"
                    return "+0,No error"
                return {
                    "SENS1:CORR:STAT?": "1",
                    "*OPC?": "+1",
                }[command]

            def query_block(self, command):
                self.commands.append(command)
                return PnaTests._touchstone_payload()

        session = RestoreErrorQueueSession()
        result = NaClient("127.0.0.1")._capture_rs_zva(
            session,
            "Rohde&Schwarz,ZVA24,123,4.10",
            Path(tempfile.mkdtemp()),
            2,
        )

        restore_index = session.commands.index("INIT1:CONT ON")
        query_back_index = session.commands.index("INIT1:CONT?", restore_index)
        post_restore_error_index = session.commands.index("SYST:ERR?", query_back_index)
        self.assertLess(restore_index, query_back_index)
        self.assertLess(query_back_index, post_restore_error_index)
        self.assertTrue(any("Restoration state rejected" in item for item in result.restoration_warnings))

    def test_rs_malformed_continuous_state_is_rejected_without_injected_write(self):
        class MaliciousStateSession:
            def __init__(self):
                self.writes = []

            def write(self, command):
                self.writes.append(command)

            def query(self, command):
                if command == "INIT1:CONT?":
                    return "1;SYST:PRES"
                raise AssertionError(command)

        session = MaliciousStateSession()
        with self.assertRaisesRegex(ScpiError, "invalid ON/OFF response"):
            NaClient("127.0.0.1")._capture_rs_zva(
                session,
                "Rohde&Schwarz,ZVA24,123,4.10",
                Path(tempfile.mkdtemp()),
                2,
            )

        self.assertEqual(session.writes, [])

    def test_rs_file_name_single_quote_is_scpi_escaped(self):
        class FakeSession:
            def __init__(self):
                self.commands = []

            def write(self, command):
                self.commands.append(command)

            def query(self, command):
                self.commands.append(command)
                return {
                    "INIT1:CONT?": "1",
                    "SENS1:CORR:STAT?": "1",
                    "*OPC?": "1",
                    "SYST:ERR?": "0,No error",
                }[command]

            def query_block(self, command):
                self.commands.append(command)
                return PnaTests._touchstone_payload()

        session = FakeSession()
        NaClient("127.0.0.1")._capture_rs_zva(
            session,
            "Rohde&Schwarz,ZVA24,123,4.10",
            Path(tempfile.mkdtemp()),
            2,
            "DUT's",
        )

        self.assertTrue(any("DUT''s.s2p" in command for command in session.commands))

    def test_auto_search_ignores_non_vna_open_endpoint(self):
        endpoints = [("192.0.2.10", 5025), ("192.0.2.20", 5025)]

        def identify(client, cancel_event=None):
            if client.host == "192.0.2.10":
                return "Keysight Technologies,DSOX3104T,123,1.0"
            return "Keysight Technologies,N5247B,456,A.14"

        with (
            patch("pna._scan_candidates", new=AsyncMock(return_value=endpoints)),
            patch.object(NaClient, "identify", autospec=True, side_effect=identify),
        ):
            found = discover_analyzers([])

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].host, "192.0.2.20")

    def test_auto_search_scan_range_is_bounded(self):
        with patch("pna._wired_ipv4", return_value=[("169.254.175.10", 16), ("10.20.30.40", 8)]):
            hosts = _candidate_hosts([])

        self.assertLessEqual(len(hosts), MAX_SCAN_HOSTS)
        self.assertNotIn("169.254.175.10", hosts)
        self.assertNotIn("169.254.175.1", hosts)
        self.assertIn("10.20.30.1", hosts)
        self.assertNotIn("10.20.29.254", hosts)

    def test_auto_search_rejects_unsafe_address_classes_and_boundary_prefixes(self):
        interfaces = [
            ("169.254.10.20", 16),
            ("0.0.0.0", 0),
            ("127.0.0.10", 8),
            ("224.0.0.10", 24),
            ("192.0.2.10", 24),
            ("8.8.8.8", 24),
            ("10.0.0.10", 0),
            ("10.0.1.10", 31),
            ("10.0.2.10", 32),
            ("192.168.50.10", 24),
        ]

        with patch("pna._wired_ipv4", return_value=interfaces):
            hosts = _candidate_hosts([], max_hosts=MAX_SCAN_HOSTS * 4)

        self.assertTrue(hosts)
        self.assertLessEqual(len(hosts), MAX_SCAN_HOSTS)
        self.assertTrue(all(host.startswith("192.168.50.") for host in hosts))
        self.assertNotIn("192.168.50.10", hosts)

    def test_auto_search_manual_endpoint_is_not_inserted_into_subnet_candidates(self):
        with patch("pna._wired_ipv4", return_value=[]):
            hosts = _candidate_hosts(["192.0.2.50", "169.254.10.20", "127.0.0.1"])

        self.assertEqual(hosts, [])

    def test_auto_search_uses_only_physical_wired_alias_candidates(self):
        payload = (
            '[{"IPAddress":"10.20.30.40","PrefixLength":8,"InterfaceAlias":"Ethernet",'
            '"InterfaceIndex":7,"HardwareInterface":true,"AdapterStatus":"Up",'
            '"MediaType":"802.3","PhysicalMediaType":"802.3"},'
            '{"IPAddress":"192.168.10.20","PrefixLength":24,"InterfaceAlias":"Ethernet",'
            '"InterfaceIndex":8,"HardwareInterface":true,"AdapterStatus":"Up",'
            '"MediaType":"Native 802.11","PhysicalMediaType":"Native 802.11"},'
            '{"IPAddress":"10.0.0.20","PrefixLength":24,"InterfaceAlias":"Ethernet",'
            '"InterfaceIndex":9,"HardwareInterface":false,"AdapterStatus":"Up",'
            '"MediaType":"802.3","PhysicalMediaType":"802.3"},'
            '{"IPAddress":"172.16.0.20","PrefixLength":24,"InterfaceAlias":"Corporate VPN",'
            '"InterfaceIndex":10,"HardwareInterface":true,"AdapterStatus":"Up",'
            '"MediaType":"802.3","PhysicalMediaType":"802.3"}]'
        )

        with patch("pna.subprocess.check_output", return_value=payload):
            interfaces = _wired_ipv4()

        self.assertEqual(interfaces, [("10.20.30.40", 8)])

    def test_auto_search_alias_alone_is_never_physical_wired_evidence(self):
        payload = (
            '[{"IPAddress":"192.0.2.10","PrefixLength":24,"InterfaceAlias":"Ethernet"},'
            '{"IPAddress":"192.0.2.11","PrefixLength":24,"InterfaceAlias":"USB Ethernet",'
            '"InterfaceIndex":11,"HardwareInterface":true,"AdapterStatus":"Down",'
            '"MediaType":"802.3","PhysicalMediaType":"802.3"},'
            '{"IPAddress":"192.0.2.12","PrefixLength":24,"InterfaceAlias":"LAN",'
            '"InterfaceIndex":0,"HardwareInterface":true,"AdapterStatus":"Up",'
            '"MediaType":"802.3","PhysicalMediaType":"802.3"}]'
        )

        with patch("pna.subprocess.check_output", return_value=payload):
            interfaces = _wired_ipv4()

        self.assertEqual(interfaces, [])

    def test_auto_search_requests_physical_adapter_metadata(self):
        with patch("pna.subprocess.check_output", return_value="[]") as check_output:
            _wired_ipv4()

        command = check_output.call_args.args[0][-1]
        self.assertIn("Get-NetAdapter -Physical", command)
        self.assertIn("HardwareInterface", command)
        self.assertIn("PhysicalMediaType", command)
        self.assertIn("InterfaceIndex", command)

    def test_auto_search_fails_closed_when_nic_metadata_is_unavailable(self):
        with (
            patch("pna.subprocess.check_output", side_effect=OSError("PowerShell unavailable")),
            patch("pna.socket.getaddrinfo") as getaddrinfo,
        ):
            interfaces = _wired_ipv4()

        self.assertEqual(interfaces, [])
        getaddrinfo.assert_not_called()

    def test_auto_search_preferred_supported_address_avoids_subnet_scan(self):
        scan = AsyncMock(return_value=[])
        with (
            patch("pna._scan_candidates", new=scan),
            patch.object(
                NaClient,
                "identify",
                autospec=True,
                return_value="Keysight Technologies,N5247B,456,A.14",
            ),
        ):
            found = discover_analyzers(["192.0.2.50"])

        self.assertEqual([(item.host, item.port) for item in found], [("192.0.2.50", 5025)])
        scan.assert_not_awaited()

    def test_discovery_cancellation_prevents_next_endpoint_attempt_and_subnet_scan(self):
        cancel = threading.Event()
        attempts = []

        def identify(client, cancel_event=None):
            attempts.append((client.host, client.port))
            cancel.set()
            raise OSError("synthetic cancelled connection")

        scan = AsyncMock(return_value=[])
        with (
            patch("pna._scan_candidates", new=scan),
            patch.object(NaClient, "identify", autospec=True, side_effect=identify),
        ):
            with self.assertRaisesRegex(RuntimeError, "cancelled"):
                discover_analyzers(["192.0.2.50"], cancel_event=cancel)

        self.assertEqual(attempts, [("192.0.2.50", 5025)])
        scan.assert_not_awaited()

    def test_cancelled_subnet_scan_never_opens_a_socket(self):
        cancel = threading.Event()
        cancel.set()
        open_connection = AsyncMock()
        with (
            patch("pna._candidate_hosts", return_value=["192.168.1.2"]),
            patch("pna.asyncio.open_connection", new=open_connection),
        ):
            found = asyncio.run(_scan_candidates([], cancel_event=cancel))

        self.assertEqual(found, [])
        open_connection.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
