from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import ipaddress
import json
from pathlib import Path
import re
import socket
import subprocess
import threading
from typing import Callable

from touchstone import load_touchstone


@dataclass(frozen=True)
class CaptureResult:
    path: Path
    idn: str
    correction_warning: bool
    restoration_warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class AnalyzerInfo:
    host: str
    port: int
    idn: str
    vendor: str


@dataclass(frozen=True)
class MeasurementSetupResult:
    idn: str
    channel: int
    required_parameters: tuple[str, ...]
    existing_parameters: tuple[str, ...]
    created_measurements: tuple[tuple[str, str], ...]
    final_catalog: tuple[tuple[str, str], ...]


class ScpiError(RuntimeError):
    pass


class AnalyzerStateRestorationError(ScpiError):
    """Capture failed and analyzer state restoration also failed."""

    def __init__(
        self,
        analyzer: str,
        operation_error: Exception,
        restoration_errors: list[str] | tuple[str, ...],
        *,
        cancelled: bool,
    ) -> None:
        self.analyzer = analyzer
        self.operation_error = operation_error
        self.restoration_errors = tuple(restoration_errors)
        self.cancelled = cancelled
        detail = "; ".join(self.restoration_errors)
        super().__init__(f"{operation_error} | {analyzer} state restoration failed: {detail}")


class OperationCancelled(RuntimeError):
    pass


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise OperationCancelled("Analyzer operation cancelled")


def _canonical_on_off(value: str, context: str) -> str:
    normalized = value.strip().upper()
    if normalized in {"1", "+1", "ON"}:
        return "ON"
    if normalized in {"0", "+0", "OFF"}:
        return "OFF"
    raise ScpiError(f"{context}: invalid ON/OFF response {value!r}")


def _canonical_snp_format(value: str, context: str) -> str:
    """Return a fixed SCPI-safe SNP token or fail before any state change."""
    normalized = value.strip()
    if len(normalized) >= 2 and normalized[0] == normalized[-1] == '"':
        normalized = normalized[1:-1]
    if re.fullmatch(r"[A-Za-z]+", normalized) is None:
        raise ScpiError(f"{context}: invalid SNP format response {value!r}")
    canonical = normalized.upper()
    if canonical not in {"RI", "MA", "DB"}:
        raise ScpiError(f"{context}: unsupported SNP format response {value!r}")
    return canonical


_INVALID_FILE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_FILE_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
MAX_SCAN_HOSTS = 512
MAX_SCAN_CONCURRENCY = 64
MIN_AUTO_SCAN_PREFIX = 8
MAX_AUTO_SCAN_PREFIX = 30
_SAFE_AUTO_SCAN_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def _is_safe_auto_scan_ipv4(address: ipaddress.IPv4Address) -> bool:
    """Allow automatic probing only on explicit RFC1918 private LAN space."""
    return any(address in network for network in _SAFE_AUTO_SCAN_NETWORKS)


def capture_file_name(value: str | None, port_count: int) -> str:
    """Return a safe Windows file name with the correct Touchstone suffix."""
    if port_count not in (1, 2, 4):
        raise ValueError("Ports must be one of 1, 2, or 4.")
    suffix = f".s{port_count}p"
    if value is None or not value.strip():
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        return f"MKTrace_{timestamp}{suffix}"
    if value.endswith((" ", ".")):
        raise ValueError("File name cannot end with a space or dot.")
    name = value.strip()
    if _INVALID_FILE_NAME.search(name):
        raise ValueError('File name cannot contain < > : " / \\ | ? * characters.')
    name = re.sub(r"\.s(?:1|2|4)p$", "", name, flags=re.IGNORECASE)
    if not name:
        raise ValueError("Enter a file name.")
    if name.split(".", 1)[0].upper() in _RESERVED_FILE_NAMES:
        raise ValueError(f"'{name}' is a reserved Windows file name.")
    if len(name) > 180:
        raise ValueError("File name must be 180 characters or fewer.")
    return f"{name}{suffix}"


def _scpi_single_quoted(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _required_s_parameters(port_count: int) -> tuple[str, ...]:
    if port_count not in (1, 2, 4):
        raise ValueError("Ports must be one of 1, 2, or 4.")
    return tuple(
        f"S{output_port}{input_port}"
        for input_port in range(1, port_count + 1)
        for output_port in range(1, port_count + 1)
    )


def analyzer_vendor(idn: str) -> str:
    upper = idn.upper()
    if "KEYSIGHT" in upper or "AGILENT" in upper or "HEWLETT" in upper:
        return "keysight"
    if "ROHDE" in upper or "R&S" in upper:
        return "rohde-schwarz"
    return "unknown"


def is_supported_analyzer(idn: str) -> bool:
    """Return True only for analyzer families supported by the capture code."""
    upper = idn.upper()
    vendor = analyzer_vendor(idn)
    if vendor == "keysight":
        return any(model in upper for model in ("PNA", "N522", "N523", "N524", "N526", "N529"))
    if vendor == "rohde-schwarz":
        return any(model in upper for model in ("ZVA", "ZVB", "ZVT"))
    return False


class _Session:
    def __init__(self, host: str, port: int = 5025, timeout: float = 180.0) -> None:
        self.socket = socket.create_connection((host, port), timeout=10)
        self.socket.settimeout(timeout)
        self.reader = self.socket.makefile("rb")
        self._closed = False
        self._close_lock = threading.Lock()

    def close(self) -> None:
        with self._close_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.socket.close()
            finally:
                try:
                    self.reader.close()
                except (OSError, ValueError):
                    pass

    def write(self, command: str) -> None:
        self.socket.sendall((command + "\n").encode("ascii"))

    def query(self, command: str) -> str:
        self.write(command)
        while True:
            line = self.reader.readline()
            if not line:
                raise ConnectionError("NA가 연결을 종료했습니다.")
            value = line.decode("utf-8", errors="replace").strip()
            if value:
                return value

    def query_block(self, command: str) -> bytes:
        self.write(command)
        marker = self.reader.read(1)
        if marker != b"#":
            remainder = self.reader.readline()
            raise ScpiError(f"NA binary block 응답이 아닙니다: {(marker + remainder)!r}")
        digit = self.reader.read(1)
        if not digit.isdigit():
            raise ScpiError(f"잘못된 binary block header: {digit!r}")
        digit_count = int(digit)
        byte_count = int(self.reader.read(digit_count))
        payload = self.reader.read(byte_count)
        if len(payload) != byte_count:
            raise ConnectionError(f"파일 수신이 중단됐습니다 ({len(payload)}/{byte_count} bytes).")
        ending = self.reader.read(1)
        if ending == b"\r":
            self.reader.read(1)
        return payload


class NaClient:
    def __init__(self, host: str, port: int = 5025) -> None:
        self.host = host.strip()
        self.port = port
        self._session_lock = threading.Lock()
        self._active_session: _Session | None = None

    def _set_active_session(self, session: _Session | None) -> None:
        with self._session_lock:
            self._active_session = session

    def abort_active_session(self) -> None:
        """Close active I/O so application shutdown can complete cooperatively."""
        with self._session_lock:
            session = self._active_session
        if session is not None:
            session.close()

    def identify(self, cancel_event: threading.Event | None = None) -> str:
        _check_cancelled(cancel_event)
        session = _Session(self.host, self.port, timeout=10)
        self._set_active_session(session)
        try:
            result = session.query("*IDN?")
            _check_cancelled(cancel_event)
            return result
        finally:
            session.close()
            self._set_active_session(None)

    def capture(
        self,
        destination_folder: Path,
        port_count: int,
        file_name: str | None = None,
        progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> CaptureResult:
        if port_count not in (1, 2, 4):
            raise ValueError("포트 수는 1, 2, 4 중 하나여야 합니다.")
        _check_cancelled(cancel_event)
        session = _Session(self.host, self.port)
        self._set_active_session(session)
        try:
            idn = session.query("*IDN?")
            _check_cancelled(cancel_event)
            if not is_supported_analyzer(idn):
                raise ScpiError(f"지원하지 않는 NA입니다: {idn}")
            vendor = analyzer_vendor(idn)
            if vendor == "keysight":
                return self._capture_keysight(
                    session,
                    idn,
                    destination_folder,
                    port_count,
                    file_name,
                    progress,
                    cancel_event,
                )
            if vendor == "rohde-schwarz" and any(model in idn.upper() for model in ("ZVA", "ZVB", "ZVT")):
                return self._capture_rs_zva(
                    session, idn, destination_folder, port_count, file_name, cancel_event
                )
            raise ScpiError(f"지원하지 않는 NA입니다: {idn}")
        finally:
            session.close()
            self._set_active_session(None)

    def configure_measurements(
        self,
        port_count: int,
        progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> MeasurementSetupResult:
        """Add missing Keysight S-parameter measurements without replacing existing ones."""
        required = _required_s_parameters(port_count)
        _check_cancelled(cancel_event)
        session = _Session(self.host, self.port)
        self._set_active_session(session)
        try:
            idn = session.query("*IDN?")
            _check_cancelled(cancel_event)
            if not is_supported_analyzer(idn):
                raise ScpiError(f"Unsupported network analyzer: {idn}")
            if analyzer_vendor(idn) != "keysight":
                raise ScpiError(
                    "NA trace setup is currently supported only for Keysight PNA analyzers; "
                    "no analyzer state was changed."
                )
            return self._configure_keysight_measurements(
                session,
                idn,
                required,
                progress,
                cancel_event,
            )
        finally:
            session.close()
            self._set_active_session(None)

    @staticmethod
    def _paths(destination_folder: Path, port_count: int, file_name: str | None = None) -> tuple[str, Path, Path]:
        name = capture_file_name(file_name, port_count)
        local_path = destination_folder / name
        return name, local_path, local_path.with_suffix(local_path.suffix + ".part")

    @staticmethod
    def _store_payload(payload: bytes, destination_folder: Path, local_path: Path, temp_path: Path) -> None:
        if not payload.lstrip().startswith((b"!", b"#", b"[")):
            raise ScpiError("수신 파일이 Touchstone 형식이 아닙니다.")
        destination_folder.mkdir(parents=True, exist_ok=True)
        try:
            temp_path.write_bytes(payload)
            match = re.search(r"\.s(1|2|4)p$", local_path.name, re.IGNORECASE)
            if match is None:
                raise ScpiError(f"Unsupported capture file extension: {local_path.name}")
            expected_ports = int(match.group(1))
            try:
                validated = load_touchstone(temp_path, expected_ports=expected_ports)
            except (OSError, ValueError) as exc:
                raise ScpiError(f"Received Touchstone payload failed validation: {exc}") from exc
            if validated.ports != expected_ports or len(validated.frequency_hz) == 0:
                raise ScpiError("Received Touchstone payload has no valid capture points.")
            temp_path.replace(local_path)
        except Exception:
            if temp_path.exists():
                temp_path.unlink()
            raise

    @staticmethod
    def _notify_progress(progress: Callable[[str], None] | None, stage: str) -> None:
        if progress is not None:
            progress(stage)

    @staticmethod
    def _check_scpi_errors(session: _Session, context: str) -> None:
        raw_count = session.query("SYST:ERR:COUN?").strip()
        try:
            count = int(raw_count)
        except ValueError as exc:
            raise ScpiError(f"{context}: invalid SYST:ERR:COUN? response: {raw_count!r}") from exc
        errors: list[str] = []
        for _ in range(max(count, 0)):
            error = session.query("SYST:ERR?").strip()
            if not error.startswith(("0,", "+0,")):
                errors.append(error)
        if errors:
            raise ScpiError(f"{context}: {'; '.join(errors)}")

    @staticmethod
    def _require_empty_scpi_error_queue(session: _Session, context: str) -> None:
        raw_count = session.query("SYST:ERR:COUN?").strip()
        try:
            count = int(raw_count)
        except ValueError as exc:
            raise ScpiError(f"{context}: invalid SYST:ERR:COUN? response: {raw_count!r}") from exc
        if count != 0:
            raise ScpiError(
                f"{context}: analyzer has {count} pre-existing SCPI error(s). "
                "Clear them on the analyzer before changing measurements."
            )

    @staticmethod
    def _check_single_scpi_error(session: _Session, context: str) -> None:
        response = session.query("SYST:ERR?").strip()
        if re.match(r"^\+?0\s*,", response) is None:
            raise ScpiError(f"{context}: {response}")

    @staticmethod
    def _parse_keysight_measurement_catalog(catalog: str) -> tuple[tuple[str, str], ...]:
        value = catalog.strip().strip('"')
        if not value or value.upper() == "NO CATALOG":
            return ()
        fields = [field.strip().strip('"') for field in value.split(",")]
        if len(fields) % 2:
            raise ScpiError(f"Invalid Keysight measurement catalog response: {catalog!r}")
        measurements: list[tuple[str, str]] = []
        for index in range(0, len(fields), 2):
            name, parameter = fields[index], fields[index + 1].upper()
            if not name or not parameter:
                raise ScpiError(f"Invalid Keysight measurement catalog response: {catalog!r}")
            measurements.append((name, parameter))
        return tuple(measurements)

    @classmethod
    def _compatible_keysight_measurement(cls, catalog: str, port_count: int) -> tuple[str, str]:
        measurements = cls._parse_keysight_measurement_catalog(catalog)
        if not measurements:
            raise ScpiError("Channel has no S-parameter measurements.")
        compatible: list[tuple[str, str]] = []
        for name, parameter in measurements:
            match = re.fullmatch(r"S([1-4])([1-4])", parameter)
            if match is None:
                continue
            output_port, input_port = (int(value) for value in match.groups())
            if output_port <= port_count and input_port <= port_count:
                compatible.append((name, parameter))
        for item in compatible:
            if item[1] == "S11":
                return item
        if compatible:
            return compatible[0]
        requested = ",".join(str(port) for port in range(1, port_count + 1))
        raise ScpiError(
            "No compatible standard S-parameter measurement is available "
            f"for the requested port set. Requested ports: {requested}"
        )

    @classmethod
    def _capture_keysight_measurement(cls, catalog: str, port_count: int) -> tuple[str, str]:
        measurements = cls._parse_keysight_measurement_catalog(catalog)
        required = _required_s_parameters(port_count)
        available = {parameter for _name, parameter in measurements}
        missing = tuple(parameter for parameter in required if parameter not in available)
        if missing:
            raise ScpiError(
                "Channel is missing required S-parameter measurements for a complete "
                f"{port_count}-port capture: {', '.join(missing)}. "
                "Use NA TRACE SETUP before MEASURE. No sweep or file save was started."
            )
        return next((item for item in measurements if item[1] == "S11"), measurements[0])

    @staticmethod
    def _unique_measurement_name(channel: int, parameter: str, existing_names: set[str]) -> str:
        base = f"MKTRACE_CH{channel}_{parameter}"
        candidate = base
        suffix = 2
        while candidate.casefold() in existing_names:
            candidate = f"{base}_{suffix}"
            suffix += 1
        existing_names.add(candidate.casefold())
        return candidate

    def _configure_keysight_measurements(
        self,
        session: _Session,
        idn: str,
        required: tuple[str, ...],
        progress: Callable[[str], None] | None,
        cancel_event: threading.Event | None,
    ) -> MeasurementSetupResult:
        channel: int | None = None
        original_mnum: int | None = None
        before_catalog: tuple[tuple[str, str], ...] = ()
        created: list[tuple[str, str]] = []
        operation_error: Exception | None = None
        restoration_errors: list[str] = []
        result: MeasurementSetupResult | None = None
        try:
            _check_cancelled(cancel_event)
            self._notify_progress(progress, "Reading NA measurements")
            self._require_empty_scpi_error_queue(session, "Before NA trace setup")
            channel = self._query_positive_int(session, "SYST:ACT:CHAN?", "the active channel")
            original_mnum = self._query_positive_int(
                session,
                f"CALC{channel}:PAR:MNUM?",
                "the original selected measurement number",
            )
            before_catalog = self._parse_keysight_measurement_catalog(
                session.query(f"CALC{channel}:PAR:CAT:EXT?")
            )
            existing_parameters = tuple(parameter for _name, parameter in before_catalog)
            missing = tuple(parameter for parameter in required if parameter not in set(existing_parameters))
            existing_names = {name.casefold() for name, _parameter in before_catalog}
            for parameter in missing:
                _check_cancelled(cancel_event)
                name = self._unique_measurement_name(channel, parameter, existing_names)
                self._notify_progress(progress, f"Adding {parameter}")
                _check_cancelled(cancel_event)
                # Record ownership before the write. A transport exception can
                # occur after the analyzer accepted the command, so rollback
                # must still account for this exact, operation-owned name.
                created.append((name, parameter))
                session.write(
                    f"CALC{channel}:PAR:DEF:EXT "
                    f"{_scpi_single_quoted(name)},{_scpi_single_quoted(parameter)}"
                )
                self._check_scpi_errors(session, f"Adding {parameter} failed")

            _check_cancelled(cancel_event)
            final_catalog = self._parse_keysight_measurement_catalog(
                session.query(f"CALC{channel}:PAR:CAT:EXT?")
            )
            final_pairs = set(final_catalog)
            missing_original = tuple(pair for pair in before_catalog if pair not in final_pairs)
            missing_required = tuple(
                parameter for parameter in required if parameter not in {item[1] for item in final_catalog}
            )
            if missing_original:
                raise ScpiError(
                    "NA trace setup unexpectedly changed existing measurements: "
                    + ", ".join(name for name, _parameter in missing_original)
                )
            if missing_required:
                raise ScpiError(
                    "NA trace setup query-back is missing: " + ", ".join(missing_required)
                )
            self._require_empty_scpi_error_queue(session, "After NA trace setup")
            result = MeasurementSetupResult(
                idn=idn,
                channel=channel,
                required_parameters=required,
                existing_parameters=existing_parameters,
                created_measurements=tuple(created),
                final_catalog=final_catalog,
            )
        except Exception as exc:
            operation_error = exc
        finally:
            if operation_error is not None and channel is not None and created:
                # Delete only operation-owned definitions that query-back says
                # exist. If that query itself fails, conservatively attempt all
                # owned names because the preceding write may have succeeded.
                rollback_candidates = list(created)
                try:
                    current_catalog = self._parse_keysight_measurement_catalog(
                        session.query(f"CALC{channel}:PAR:CAT:EXT?")
                    )
                    current_pairs = set(current_catalog)
                    rollback_candidates = [pair for pair in created if pair in current_pairs]
                except Exception:
                    pass
                for name, _parameter in reversed(rollback_candidates):
                    try:
                        session.write(f"CALC{channel}:PAR:DEL {_scpi_single_quoted(name)}")
                        self._check_scpi_errors(session, f"Rollback delete {name} failed")
                    except Exception as exc:
                        restoration_errors.append(f"measurement rollback {name}: {exc}")
                if not restoration_errors:
                    try:
                        restored_catalog = self._parse_keysight_measurement_catalog(
                            session.query(f"CALC{channel}:PAR:CAT:EXT?")
                        )
                        if set(restored_catalog) != set(before_catalog):
                            raise ScpiError("measurement catalog query-back does not match the pre-operation catalog")
                    except Exception as exc:
                        restoration_errors.append(f"measurement catalog: {exc}")
            if created and channel is not None and original_mnum is not None:
                try:
                    session.write(f"CALC{channel}:PAR:MNUM {original_mnum},fast")
                    restored_mnum = self._query_positive_int(
                        session,
                        f"CALC{channel}:PAR:MNUM?",
                        "the restored measurement number",
                    )
                    if restored_mnum != original_mnum:
                        raise ScpiError(
                            f"query-back returned {restored_mnum}, expected {original_mnum}"
                        )
                except Exception as exc:
                    restoration_errors.append(f"selected measurement: {exc}")
            if created:
                try:
                    self._require_empty_scpi_error_queue(session, "NA trace setup restoration")
                except Exception as exc:
                    restoration_errors.append(f"SCPI error queue: {exc}")

        if operation_error is not None:
            if restoration_errors:
                raise AnalyzerStateRestorationError(
                    "Keysight",
                    operation_error,
                    restoration_errors,
                    cancelled=bool(cancel_event is not None and cancel_event.is_set()),
                ) from operation_error
            raise operation_error
        if restoration_errors:
            raise AnalyzerStateRestorationError(
                "Keysight",
                ScpiError("NA trace setup completed but analyzer selection restoration failed"),
                restoration_errors,
                cancelled=False,
            )
        if result is None:
            raise ScpiError("NA trace setup ended without a result.")
        self._notify_progress(progress, "NA measurements ready")
        return result

    @staticmethod
    def _query_positive_int(session: _Session, command: str, description: str) -> int:
        raw = session.query(command).strip()
        try:
            value = int(raw)
        except ValueError as exc:
            raise ScpiError(f"Could not read {description}: {raw!r}") from exc
        if value < 1:
            raise ScpiError(f"Could not read {description}: {raw!r}")
        return value

    @staticmethod
    def _query_opc(session: _Session, context: str) -> None:
        response = session.query("*OPC?").strip()
        if response not in {"1", "+1"}:
            raise ScpiError(f"{context}: invalid *OPC? response: {response!r}")

    def _capture_keysight(
        self,
        session: _Session,
        idn: str,
        destination_folder: Path,
        port_count: int,
        file_name: str | None = None,
        progress: Callable[[str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> CaptureResult:
        name, local_path, temp_path = self._paths(destination_folder, port_count, file_name)
        remote_path = f"D:/{name}"
        port_list = ",".join(str(index) for index in range(1, port_count + 1))
        channel: int | None = None
        original_mnum: int | None = None
        original_mode: str | None = None
        original_trigger: str | None = None
        original_format: str | None = None
        selection_changed = False
        mode_changed = False
        format_changed = False
        remote_save_requested = False
        result: CaptureResult | None = None
        capture_error: Exception | None = None
        restore_errors: list[str] = []
        try:
            _check_cancelled(cancel_event)
            self._notify_progress(progress, "Preparing measurement")
            self._check_scpi_errors(session, "Before Keysight capture")
            channel = self._query_positive_int(session, "SYST:ACT:CHAN?", "the active channel")
            # Save from the same node the capture modifies. CALC:PAR:SEL moves
            # CALC<ch>:PAR:MNUM, which is independent of the front-panel active
            # measurement reported by SYST:ACT:MEAS:NUMB?; reading the latter and
            # writing it back into the former silently reselects the channel's
            # measurement while the query-back still confirms its own write.
            original_mnum = self._query_positive_int(
                session,
                f"CALC{channel}:PAR:MNUM?",
                "the original selected measurement number",
            )
            original_trigger = session.query("TRIG:SOUR?").strip().upper()
            original_mode = session.query(f"SENS{channel}:SWE:MODE?").strip().upper()
            original_format = _canonical_snp_format(
                session.query("MMEM:STOR:TRAC:FORM:SNP?"),
                "Keysight SNP format state query",
            )
            if not original_trigger or not original_mode or not original_format:
                raise ScpiError("Keysight state query returned an empty response; capture was not started.")
            if original_trigger not in {"IMM", "IMMEDIATE", "INT", "INTERNAL"}:
                if original_trigger in {"MAN", "MANUAL"}:
                    raise ScpiError(
                        "Fresh Sweep is not yet validated for MANUAL trigger source. "
                        "Change the PNA trigger source to Internal/Immediate or use File Watch mode."
                    )
                if original_trigger in {"EXT", "EXTERNAL"}:
                    raise ScpiError(
                        "Fresh Sweep cannot be guaranteed with EXTERNAL trigger source. "
                        "Change the PNA trigger source to Internal/Immediate or use File Watch mode."
                    )
                raise ScpiError(f"Unsupported Keysight trigger source: {original_trigger!r}")

            catalog = session.query(f"CALC{channel}:PAR:CAT:EXT?")
            _check_cancelled(cancel_event)
            measurement_name, _ = self._capture_keysight_measurement(catalog, port_count)
            quoted_measurement = measurement_name.replace('"', '""')
            session.write(f'CALC{channel}:PAR:SEL "{quoted_measurement}",fast')
            selection_changed = True
            self._check_scpi_errors(session, "Measurement selection failed")

            self._notify_progress(progress, "Sweeping")
            _check_cancelled(cancel_event)
            session.write(f"SENS{channel}:SWE:MODE SING")
            mode_changed = True
            self._query_opc(session, "Fresh Sweep failed")
            self._check_scpi_errors(session, "Fresh Sweep failed")
            self._notify_progress(progress, "Sweep complete")

            session.write("MMEM:STOR:TRAC:FORM:SNP RI")
            format_changed = True
            _check_cancelled(cancel_event)
            self._notify_progress(progress, "Saving Touchstone")
            remote_save_requested = True
            session.write(f'CALC{channel}:DATA:SNP:PORTS:SAVE "{port_list}","{remote_path}"')
            self._query_opc(session, "Touchstone save failed")
            self._check_scpi_errors(session, "Touchstone save failed")
            payload = session.query_block(f'MMEM:TRAN? "{remote_path}"')
            self._store_payload(payload, destination_folder, local_path, temp_path)
            self._notify_progress(progress, "Loading trace")
            lower = payload.lower()
            result = CaptureResult(local_path, idn, b"correction:" in lower and b"(off)" in lower)
        except Exception as exc:
            capture_error = exc
        finally:
            if remote_save_requested:
                try:
                    session.write(f'MMEM:DEL "{remote_path}"')
                except Exception as exc:
                    restore_errors.append(f"temporary file cleanup: {exc}")
            if format_changed and original_format is not None:
                try:
                    session.write(f"MMEM:STOR:TRAC:FORM:SNP {original_format}")
                    restored = _canonical_snp_format(
                        session.query("MMEM:STOR:TRAC:FORM:SNP?"),
                        "Keysight SNP format query-back",
                    )
                    if restored != original_format:
                        raise ScpiError(f"query-back returned {restored!r}")
                except Exception as exc:
                    restore_errors.append(f"SNP format: {exc}")
            if selection_changed and channel is not None and original_mnum is not None:
                try:
                    session.write(f"CALC{channel}:PAR:MNUM {original_mnum},fast")
                    restored = self._query_positive_int(
                        session,
                        f"CALC{channel}:PAR:MNUM?",
                        "the restored measurement number",
                    )
                    if restored != original_mnum:
                        raise ScpiError(f"query-back returned {restored}, expected {original_mnum}")
                except Exception as exc:
                    restore_errors.append(f"selected measurement: {exc}")
            if mode_changed and channel is not None and original_mode is not None:
                normalized_mode = {
                    "CONTINUOUS": "CONT",
                    "SINGLE": "SING",
                    "GROUPS": "GRO",
                }.get(original_mode, original_mode)
                if normalized_mode in {"CONT", "HOLD"}:
                    try:
                        session.write(f"SENS{channel}:SWE:MODE {normalized_mode}")
                        restored = session.query(f"SENS{channel}:SWE:MODE?").strip().upper()
                        if restored != normalized_mode:
                            raise ScpiError(f"query-back returned {restored!r}")
                    except Exception as exc:
                        restore_errors.append(f"sweep mode: {exc}")
                else:
                    restore_errors.append(
                        f"sweep mode: original transient mode {original_mode!r} was not re-issued "
                        "because it could start an additional sweep"
                    )
            if original_trigger is not None:
                try:
                    restored_trigger = session.query("TRIG:SOUR?").strip().upper()
                    if restored_trigger != original_trigger:
                        raise ScpiError(f"query-back returned {restored_trigger!r}, expected {original_trigger!r}")
                except Exception as exc:
                    restore_errors.append(f"trigger source: {exc}")
            if selection_changed or mode_changed or format_changed:
                try:
                    self._check_scpi_errors(session, "Keysight state restoration failed")
                except Exception as exc:
                    restore_errors.append(f"SCPI error queue: {exc}")
            if temp_path.exists():
                temp_path.unlink()
        if capture_error is not None:
            if restore_errors:
                raise AnalyzerStateRestorationError(
                    "Keysight",
                    capture_error,
                    restore_errors,
                    cancelled=bool(cancel_event is not None and cancel_event.is_set()),
                ) from capture_error
            raise capture_error
        if result is None:
            raise ScpiError("Keysight capture가 결과 없이 종료됐습니다.")
        if restore_errors:
            result = CaptureResult(result.path, result.idn, result.correction_warning, tuple(restore_errors))
        return result

    def _capture_rs_zva(
        self,
        session: _Session,
        idn: str,
        destination_folder: Path,
        port_count: int,
        file_name: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> CaptureResult:
        name, local_path, temp_path = self._paths(destination_folder, port_count, file_name)
        remote_path = f"C:\\Rohde&Schwarz\\Nwa\\Traces\\{name}"
        quoted_remote_path = _scpi_single_quoted(remote_path)
        ports = ",".join(str(index) for index in range(1, port_count + 1))
        continuous: str | None = None
        correction_on = True
        remote_save_requested = False
        continuous_changed = False
        result: CaptureResult | None = None
        capture_error: Exception | None = None
        restore_errors: list[str] = []
        try:
            _check_cancelled(cancel_event)
            continuous = _canonical_on_off(
                session.query("INIT1:CONT?"),
                "R&S continuous sweep state query",
            )
            try:
                correction_on = session.query("SENS1:CORR:STAT?").strip().upper() in {"1", "ON"}
            except Exception:
                pass
            _check_cancelled(cancel_event)
            session.write("INIT1:CONT OFF")
            continuous_changed = True
            session.write("INIT1:IMM")
            if session.query("*OPC?") not in {"1", "+1"}:
                raise ScpiError("R&S sweep 완료 응답이 올바르지 않습니다.")
            _check_cancelled(cancel_event)
            command = "MMEM:STOR:TRAC:PORTS" if port_count == 1 else "MMEM:STOR:TRAC:PORTS:INCOMP"
            remote_save_requested = True
            session.write(f"{command} 1,{quoted_remote_path},COMP,{ports}")
            if session.query("*OPC?") not in {"1", "+1"}:
                raise ScpiError("R&S Touchstone 저장 완료 응답이 올바르지 않습니다.")
            self._check_single_scpi_error(session, "R&S Touchstone save failed")
            payload = session.query_block(f"MMEM:DATA? {quoted_remote_path}")
            self._store_payload(payload, destination_folder, local_path, temp_path)
            result = CaptureResult(local_path, idn, not correction_on)
        except Exception as exc:
            capture_error = exc
        finally:
            if remote_save_requested:
                try:
                    session.write(f"MMEM:DEL {quoted_remote_path}")
                except Exception as exc:
                    restore_errors.append(f"temporary file cleanup: {exc}")
            if continuous_changed and continuous is not None:
                try:
                    session.write(f"INIT1:CONT {continuous}")
                    restored = _canonical_on_off(
                        session.query("INIT1:CONT?"),
                        "R&S continuous sweep state query-back",
                    )
                    if restored != continuous:
                        raise ScpiError(
                            f"query-back returned {restored!r}, expected state {continuous!r}"
                        )
                    self._check_single_scpi_error(session, "R&S continuous sweep restoration failed")
                except Exception as exc:
                    restore_errors.append(f"continuous sweep: {exc}")
            if temp_path.exists():
                temp_path.unlink()
        if capture_error is not None:
            if restore_errors:
                raise AnalyzerStateRestorationError(
                    "R&S",
                    capture_error,
                    restore_errors,
                    cancelled=bool(cancel_event is not None and cancel_event.is_set()),
                ) from capture_error
            raise capture_error
        if result is None:
            raise ScpiError("R&S capture가 결과 없이 종료됐습니다.")
        if restore_errors:
            result = CaptureResult(result.path, result.idn, result.correction_warning, tuple(restore_errors))
        return result


def _wired_ipv4() -> list[tuple[str, int]]:
    command = (
        "& { $items = foreach ($adapter in (Get-NetAdapter -Physical | "
        "Where-Object {$_.Status -eq 'Up' -and $_.HardwareInterface -eq $true})) { "
        "Get-NetIPAddress -InterfaceIndex $adapter.ifIndex -AddressFamily IPv4 | "
        "Where-Object {$_.AddressState -eq 'Preferred' -and $_.IPAddress -ne '127.0.0.1'} | "
        "ForEach-Object { [PSCustomObject]@{ IPAddress=$_.IPAddress; PrefixLength=$_.PrefixLength; "
        "InterfaceAlias=$adapter.Name; InterfaceIndex=$adapter.ifIndex; "
        "HardwareInterface=[bool]$adapter.HardwareInterface; AdapterStatus=[string]$adapter.Status; "
        "MediaType=[string]$adapter.MediaType; PhysicalMediaType=[string]$adapter.PhysicalMediaType } } "
        "}; $items | ConvertTo-Json -Compress }"
    )
    items: list[tuple[str, int]] = []
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", command],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            creationflags=flags,
        ).strip()
        decoded = json.loads(raw) if raw else []
        if isinstance(decoded, dict):
            decoded = [decoded]
        excluded = (
            "wi-fi",
            "wifi",
            "wlan",
            "무선",
            "bluetooth",
            "블루투스",
            "virtual",
            "vmware",
            "vbox",
            "hyper-v",
            "vpn",
            "tunnel",
            "citrix",
            "docker",
            "wsl",
        )
        for item in decoded:
            alias = str(item.get("InterfaceAlias", "")).lower()
            if any(word in alias for word in excluded):
                continue
            # Alias text is never proof of a physical wired interface.  Require
            # independent adapter metadata emitted by Get-NetAdapter -Physical.
            if item.get("HardwareInterface") is not True:
                continue
            if str(item.get("AdapterStatus", "")).strip().lower() != "up":
                continue
            try:
                interface_index = int(item.get("InterfaceIndex", 0))
            except (TypeError, ValueError):
                continue
            if interface_index <= 0:
                continue
            media_evidence = " ".join(
                str(item.get(key, "")).strip().lower()
                for key in ("MediaType", "PhysicalMediaType")
            )
            if "802.3" not in media_evidence and "ethernet" not in media_evidence:
                continue
            try:
                address = ipaddress.ip_address(str(item["IPAddress"]))
                prefix = int(item["PrefixLength"])
            except (KeyError, TypeError, ValueError):
                continue
            if address.version != 4 or prefix < 0 or prefix > 32:
                continue
            if not _is_safe_auto_scan_ipv4(address):
                continue
            if prefix < MIN_AUTO_SCAN_PREFIX or prefix > MAX_AUTO_SCAN_PREFIX:
                continue
            items.append((str(address), prefix))
    except Exception:
        pass
    # Fail closed when Windows cannot provide interface metadata.  A hostname
    # lookup cannot distinguish a physical wired NIC from Wi-Fi, VPN, WSL, or
    # other virtual adapters.  Preferred/manual addresses are still attempted
    # directly by discover_analyzers without any subnet scan.
    return list(dict.fromkeys(items))


def _candidate_hosts(preferred_hosts: list[str] | None = None, max_hosts: int = MAX_SCAN_HOSTS) -> list[str]:
    # Explicit/manual endpoints are handled only by discover_analyzers.  They
    # are intentionally never mixed into automatic subnet candidates.
    candidates: list[str] = []
    limit = min(max(int(max_hosts), 0), MAX_SCAN_HOSTS)
    if limit == 0:
        return []
    interfaces = sorted(_wired_ipv4(), key=lambda item: item[0])
    for local_ip, prefix in interfaces:
        try:
            address = ipaddress.ip_address(local_ip)
            prefix = int(prefix)
        except (TypeError, ValueError):
            continue
        if not isinstance(address, ipaddress.IPv4Address) or not _is_safe_auto_scan_ipv4(address):
            continue
        if prefix < MIN_AUTO_SCAN_PREFIX or prefix > MAX_AUTO_SCAN_PREFIX:
            continue
        # Restrict every safe private interface to its local /24 (or narrower)
        # and enforce the global ceiling even when metadata is mocked/corrupt.
        scan_prefix = max(prefix, 24)
        network = ipaddress.ip_network(f"{address}/{scan_prefix}", strict=False)
        for host in network.hosts():
            value = str(host)
            if host != address:
                candidates.append(value)
            if len(dict.fromkeys(candidates)) >= limit:
                return list(dict.fromkeys(candidates))[:limit]
    return list(dict.fromkeys(candidates))[:limit]


async def _scan_candidates(
    preferred_hosts: list[str],
    cancel_event: threading.Event | None = None,
) -> list[tuple[str, int]]:
    if cancel_event is not None and cancel_event.is_set():
        return []
    candidates = _candidate_hosts(preferred_hosts)
    semaphore = asyncio.Semaphore(MAX_SCAN_CONCURRENCY)
    found: list[tuple[str, int]] = []

    async def probe(host: str, port: int) -> None:
        if cancel_event is not None and cancel_event.is_set():
            return
        async with semaphore:
            if cancel_event is not None and cancel_event.is_set():
                return
            try:
                _reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=0.22)
                if cancel_event is None or not cancel_event.is_set():
                    found.append((host, port))
                writer.close()
                await writer.wait_closed()
            except (OSError, asyncio.TimeoutError):
                pass

    for start in range(0, len(candidates), 128):
        if cancel_event is not None and cancel_event.is_set():
            break
        batch = candidates[start : start + 128]
        await asyncio.gather(*(probe(host, port) for host in batch for port in (5025, 5125)))
    return list(dict.fromkeys(found))


def discover_analyzers(
    preferred_hosts: list[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> list[AnalyzerInfo]:
    preferred = [host.strip() for host in preferred_hosts or [] if host.strip()]
    for host in preferred:
        for port in (5025, 5125):
            _check_cancelled(cancel_event)
            try:
                idn = NaClient(host, port).identify(cancel_event=cancel_event)
                if is_supported_analyzer(idn):
                    return [AnalyzerInfo(host, port, idn, analyzer_vendor(idn))]
            except Exception:
                continue

    _check_cancelled(cancel_event)
    endpoints = asyncio.run(_scan_candidates([], cancel_event=cancel_event))
    analyzers: list[AnalyzerInfo] = []
    for host, port in endpoints:
        _check_cancelled(cancel_event)
        try:
            idn = NaClient(host, port).identify(cancel_event=cancel_event)
            vendor = analyzer_vendor(idn)
            if is_supported_analyzer(idn):
                analyzers.append(AnalyzerInfo(host, port, idn, vendor))
        except Exception:
            continue
    return analyzers


# Compatibility for earlier imports.
PnaClient = NaClient
