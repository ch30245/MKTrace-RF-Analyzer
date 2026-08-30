from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import csv
import io
import re

import numpy as np


_EXTENSION = re.compile(r"\.s(\d+)p$", re.IGNORECASE)
_UNIT_SCALE = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}
_NETWORK_PARAMETERS = {"S", "Z", "Y", "H", "G"}
_UNSUPPORTED_TOUCHSTONE_KEYWORDS = {
    "matrix format",
    "two-port data order",
    "mixed-mode order",
    "noise data",
}


@dataclass(frozen=True)
class TouchstoneData:
    path: Path
    frequency_hz: np.ndarray
    s: np.ndarray  # shape: (frequency, output port, input port)

    @property
    def ports(self) -> int:
        return self.s.shape[1]


def load_touchstone(path: str | Path, *, expected_ports: int | None = None) -> TouchstoneData:
    path = Path(path)
    match = _EXTENSION.search(path.name)
    if match:
        ports = int(match.group(1))
        if expected_ports is not None and ports != expected_ports:
            raise ValueError("Touchstone port count does not match the expected capture port count.")
    elif expected_ports is not None:
        ports = expected_ports
    else:
        raise ValueError(f"Touchstone 확장자가 아닙니다: {path.name}")
    if ports not in (1, 2, 4):
        raise ValueError("V0.1은 s1p, s2p, s4p만 지원합니다.")

    option = ["GHZ", "S", "MA", "R", "50"]
    option_seen = False
    reference_ohms = 50.0
    declared_frequencies: int | None = None
    numbers: list[float] = []
    with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
        for raw_line in stream:
            line = raw_line.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("["):
                keyword_match = re.match(r"^\[([^]]+)]\s*(.*)$", line)
                if keyword_match is None:
                    raise ValueError(f"Unsupported Touchstone 2.x structure: {line}")
                keyword = keyword_match.group(1).strip().lower()
                value = keyword_match.group(2).strip()
                if keyword in _UNSUPPORTED_TOUCHSTONE_KEYWORDS:
                    raise ValueError(f"Unsupported Touchstone 2.x structure: [{keyword_match.group(1)}]")
                if keyword == "number of ports":
                    if not value.isdigit() or int(value) != ports:
                        raise ValueError("Touchstone [Number of Ports] does not match the file extension.")
                elif keyword == "number of frequencies":
                    if not value.isdigit():
                        raise ValueError("Invalid Touchstone [Number of Frequencies] value.")
                    declared_frequencies = int(value)
                elif keyword == "reference":
                    try:
                        [float(token) for token in value.split()]
                    except ValueError as exc:
                        raise ValueError("Invalid Touchstone [Reference] value.") from exc
                elif keyword == "version":
                    if value not in {"1.0", "2.0"}:
                        raise ValueError(f"Unsupported Touchstone version: {value}")
                elif keyword not in {"network data", "end"}:
                    raise ValueError(f"Unsupported Touchstone 2.x structure: [{keyword_match.group(1)}]")
                continue
            if line.startswith("#"):
                if option_seen:
                    raise ValueError("Multiple Touchstone option lines are not supported.")
                option = line[1:].upper().split()
                if len(option) != 5:
                    raise ValueError(
                        "Invalid Touchstone option line; expected exactly: <unit> S <RI|MA|DB> R <reference>."
                    )
                if option[3] != "R":
                    raise ValueError("Invalid Touchstone option line; expected literal R before reference impedance.")
                try:
                    reference_ohms = float(option[4])
                except ValueError as exc:
                    raise ValueError("Invalid Touchstone reference impedance.") from exc
                if not np.isfinite(reference_ohms) or reference_ohms <= 0:
                    raise ValueError("Touchstone reference impedance must be a positive finite value.")
                option_seen = True
                continue
            numbers.extend(float(token.replace("D", "E").replace("d", "e")) for token in line.split())

    unit = option[0]
    if unit not in _UNIT_SCALE:
        raise ValueError(f"Unsupported Touchstone frequency unit: {unit}")
    network_parameter = option[1]
    if network_parameter != "S":
        raise ValueError(f"Unsupported Touchstone network parameter: {network_parameter}")
    data_format = option[2]
    if data_format not in {"RI", "MA", "DB"}:
        raise ValueError(f"Unsupported Touchstone data format: {data_format}; expected RI, MA, or DB.")
    row_width = 1 + 2 * ports * ports
    if not numbers or len(numbers) % row_width:
        raise ValueError(f"데이터 열 수가 올바르지 않습니다 ({len(numbers)} values).")

    rows = np.asarray(numbers, dtype=float).reshape(-1, row_width)
    if declared_frequencies is not None and len(rows) != declared_frequencies:
        raise ValueError(
            f"Touchstone [Number of Frequencies] declared {declared_frequencies}, found {len(rows)}."
        )
    frequency_hz = rows[:, 0] * _UNIT_SCALE[unit]
    if not np.isfinite(frequency_hz).all() or np.any(frequency_hz <= 0):
        raise ValueError("Touchstone frequencies must be positive finite values.")
    if len(frequency_hz) > 1 and np.any(np.diff(frequency_hz) <= 0):
        raise ValueError("Touchstone frequencies must be strictly increasing.")
    pairs = rows[:, 1:].reshape(-1, ports * ports, 2)
    first, second = pairs[:, :, 0], pairs[:, :, 1]
    if data_format == "RI":
        complex_values = first + 1j * second
    elif data_format == "DB":
        complex_values = 10.0 ** (first / 20.0) * np.exp(1j * np.deg2rad(second))
    else:
        complex_values = first * np.exp(1j * np.deg2rad(second))
    if not np.isfinite(complex_values.real).all() or not np.isfinite(complex_values.imag).all():
        raise ValueError("Touchstone samples must be finite values.")

    # Touchstone 1.x uses a special legacy order for two-port data, while a
    # four-port full matrix is written row-wise.  Keep the mapping explicit:
    #   1-port: S11
    #   2-port: S11, S21, S12, S22
    #   4-port: S11, S12, ... S14, S21, ... S44
    # TouchstoneData.s axes remain (frequency, output port, input port).
    s = np.empty((len(rows), ports, ports), dtype=complex)
    if ports == 1:
        s[:, 0, 0] = complex_values[:, 0]
    elif ports == 2:
        for input_port in range(ports):
            for output_port in range(ports):
                file_index = input_port * ports + output_port
                s[:, output_port, input_port] = complex_values[:, file_index]
    elif ports == 4:
        for output_port in range(ports):
            for input_port in range(ports):
                file_index = output_port * ports + input_port
                s[:, output_port, input_port] = complex_values[:, file_index]
    return TouchstoneData(path=path, frequency_hz=frequency_hz, s=s)


def group_delay_seconds(values: np.ndarray, frequency_hz: np.ndarray) -> np.ndarray:
    """Return group delay = -d(phi)/d(omega), preserving the input point count."""
    if len(values) < 2:
        return np.full(len(values), np.nan)
    phase = np.unwrap(np.angle(values))
    return -np.gradient(phase, frequency_hz) / (2 * np.pi)


def load_measurement(path: str | Path) -> TouchstoneData:
    path = Path(path)
    if path.suffix.lower() == ".csv":
        return load_csv(path)
    return load_touchstone(path)


def _csv_kind(header: str) -> str | None:
    text = re.sub(r"[^a-z0-9]+", " ", header.lower())
    if "real" in text or re.search(r"\bre\b", text):
        return "real"
    if "imag" in text or re.search(r"\bim\b", text):
        return "imag"
    if "phase" in text or "angle" in text or " ang " in f" {text} " or "deg" in text:
        return "phase"
    if "db" in text or "log mag" in text or "logmag" in text:
        return "db"
    if "mag" in text or "linear" in text or "lin" in text:
        return "mag"
    return None


def load_csv(path: str | Path) -> TouchstoneData:
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header_index = next(
        (
            index
            for index, row in enumerate(rows)
            if any("freq" in cell.lower() for cell in row)
            and any(re.search(r"s[1-4][1-4]", cell, re.IGNORECASE) for cell in row)
        ),
        None,
    )
    if header_index is None:
        raise ValueError("CSV header에서 Frequency와 S11/S21 같은 열을 찾지 못했습니다.")
    header = [cell.strip() for cell in rows[header_index]]
    frequency_column = next(index for index, cell in enumerate(header) if "freq" in cell.lower())
    frequency_header = header[frequency_column].lower()
    frequency_scale = 1.0
    for unit in ("GHZ", "MHZ", "KHZ", "HZ"):
        if unit.lower() in frequency_header:
            frequency_scale = _UNIT_SCALE[unit]
            break

    columns: dict[tuple[int, int], dict[str, int]] = {}
    undecided: dict[tuple[int, int], list[int]] = {}
    for index, cell in enumerate(header):
        match = re.search(r"s([1-4])([1-4])", cell, re.IGNORECASE)
        if not match:
            continue
        key = (int(match.group(1)) - 1, int(match.group(2)) - 1)
        kind = _csv_kind(cell)
        if kind:
            columns.setdefault(key, {})[kind] = index
        else:
            undecided.setdefault(key, []).append(index)
    for key, indexes in undecided.items():
        target = columns.setdefault(key, {})
        for kind, index in zip(("db", "phase"), indexes):
            target.setdefault(kind, index)
    if not columns:
        raise ValueError("CSV에서 S-parameter 열을 찾지 못했습니다.")

    numeric_rows: list[list[float]] = []
    for row in rows[header_index + 1 :]:
        if len(row) <= frequency_column:
            continue
        try:
            numeric_rows.append([float(cell.strip().replace("D", "E").replace("d", "e")) for cell in row])
        except ValueError:
            continue
    if not numeric_rows:
        raise ValueError("CSV에 숫자 측정 데이터가 없습니다.")
    width = max(len(row) for row in numeric_rows)
    table = np.full((len(numeric_rows), width), np.nan)
    for row_index, row in enumerate(numeric_rows):
        table[row_index, : len(row)] = row
    valid = np.isfinite(table[:, frequency_column])
    table = table[valid]
    frequency_hz = table[:, frequency_column] * frequency_scale
    ports = max(max(key) for key in columns) + 1
    s = np.full((len(table), ports, ports), np.nan + 1j * np.nan, dtype=complex)
    for key, kinds in columns.items():
        if {"real", "imag"} <= kinds.keys():
            values = table[:, kinds["real"]] + 1j * table[:, kinds["imag"]]
        elif "db" in kinds:
            phase = table[:, kinds["phase"]] if "phase" in kinds else np.zeros(len(table))
            values = 10 ** (table[:, kinds["db"]] / 20) * np.exp(1j * np.deg2rad(phase))
        elif "mag" in kinds:
            phase = table[:, kinds["phase"]] if "phase" in kinds else np.zeros(len(table))
            values = table[:, kinds["mag"]] * np.exp(1j * np.deg2rad(phase))
        else:
            continue
        s[:, key[0], key[1]] = values
    order = np.argsort(frequency_hz)
    return TouchstoneData(path=path, frequency_hz=frequency_hz[order], s=s[order])
