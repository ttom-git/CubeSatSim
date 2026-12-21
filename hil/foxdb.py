"""Read-only access to FoxTelem's segmented FOXDB telemetry files."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional, Sequence


SEGMENT_RE = re.compile(r"^(?P<base>.+)_(?P<reset>\d+)_(?P<uptime>\d+)\.log$")
PROFILE_DIR = Path(__file__).resolve().parent.parent / "spacecraft" / "FoxTelem_1.13i"
PROFILE_FILES = {
    "fsk_rt": PROFILE_DIR / "CubeSatSim_rttelemetry.csv",
    "fsk_min": PROFILE_DIR / "CubeSatSim_mintelemetry.csv",
    "fsk_max": PROFILE_DIR / "CubeSatSim_maxtelemetry.csv",
    "bpsk_rt": PROFILE_DIR / "CubeSatSim_PSK_rttelemetry.csv",
    "bpsk_min": PROFILE_DIR / "CubeSatSim_PSK_mintelemetry.csv",
    "bpsk_max": PROFILE_DIR / "CubeSatSim_PSK_maxtelemetry.csv",
}
RT_TYPES = {"rt", "realtime", "1"}
PSK_MODES = {"bpsk", "psk"}
FOXDB_TYPES = {"1": "rt", "2": "max", "3": "min"}
TYPE_LABELS = {"rt": "RT", "max": "MAX", "min": "MIN"}
CURVE_COLUMNS = ("a", "bx", "cx^2", "dx^3", "ex^4", "fx^5")


class FoxDBError(ValueError):
    """A FOXDB row does not match the documented CSV record structure."""


def _normalize_type(value: str) -> str:
    normalized = value.strip().lower()
    return "rt" if normalized in RT_TYPES else normalized


def _foxdb_message_type(value: str, mode: Optional[str]) -> str:
    normalized = _normalize_type(value)
    if normalized in FOXDB_TYPES and (mode or "").strip().lower() not in PSK_MODES:
        return FOXDB_TYPES[normalized]
    return normalized


def _parse_conversion_curves(
    content: str, source_name: str
) -> dict[str, tuple[float, ...]]:
    curves = {}
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    if not reader.fieldnames or not {"CurveName", *CURVE_COLUMNS}.issubset(
        reader.fieldnames
    ):
        raise FoxDBError(f"invalid conversion-curve CSV: {source_name}")
    for row in reader:
        name = (row.get("CurveName") or "").strip()
        if not name:
            continue
        try:
            curves[name] = tuple(
                float(row.get(column, "") or 0) for column in CURVE_COLUMNS
            )
        except ValueError as error:
            raise FoxDBError(
                f"invalid coefficients for conversion curve {name!r} "
                f"in {source_name}"
            ) from error
    return curves


def _parse_profile(
    name: str, content: str, conversion_curves: Optional[str] = None
) -> dict[str, Any]:
    reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff")))
    try:
        rows = list(reader)
    except csv.Error as error:
        raise FoxDBError(f"invalid FoxTelem profile CSV {name}: {error}") from error

    required = {"TYPE", "FIELD", "UNIT", "CONVERSION"}
    if not rows or not required.issubset(rows[0]):
        raise FoxDBError(f"invalid FoxTelem profile CSV: {name}")
    profile_types = {_normalize_type(row.get("TYPE") or "") for row in rows}
    if "" in profile_types or len(profile_types) != 1:
        raise FoxDBError(f"profile must contain one message type: {name}")

    curves = (
        _parse_conversion_curves(
            conversion_curves, "CubeSatSim_conversion_curves.csv"
        )
        if conversion_curves is not None
        else {}
    )
    return {
        "name": name,
        "types": profile_types,
        "fields": rows,
        "curves": curves,
    }


def _read_profile(path: Path) -> dict[str, Any]:
    path = Path(path)
    try:
        content = path.read_text(encoding="utf-8-sig")
        curves_path = path.with_name("CubeSatSim_conversion_curves.csv")
        curves = (
            curves_path.read_text(encoding="utf-8-sig")
            if curves_path.is_file()
            else None
        )
    except OSError as error:
        raise FoxDBError(f"cannot read FoxTelem profile {path}: {error}") from error
    return _parse_profile(path.name, content, curves)


def _validate_profiles(profiles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    profile_keys = [
        (next(iter(profile["types"])), len(profile["fields"])) for profile in profiles
    ]
    if len(profile_keys) != len(set(profile_keys)):
        raise FoxDBError(
            "multiple FoxTelem profiles have the same message type and field count"
        )
    return profiles


def load_profiles(
    profile_paths: Optional[Sequence[Path]] = None,
) -> list[dict[str, Any]]:
    """Load explicitly selected FoxTelem profiles, or the bundled defaults."""
    paths = list(profile_paths) if profile_paths else list(PROFILE_FILES.values())
    return _validate_profiles([_read_profile(Path(path)) for path in paths])


def load_profiles_from_uploads(
    files: Sequence[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Load FoxTelem profiles and optional conversion curves from browser uploads."""
    contents = {}
    for name, content in files:
        if (
            not name
            or "/" in name
            or "\\" in name
            or not name.lower().endswith(".csv")
        ):
            raise FoxDBError(f"invalid uploaded CSV filename: {name!r}")
        if name in contents:
            raise FoxDBError(f"duplicate uploaded filename: {name}")
        contents[name] = content

    curves = contents.pop("CubeSatSim_conversion_curves.csv", None)
    if not contents:
        raise FoxDBError("select at least one FoxTelem profile CSV")
    profiles = [
        _parse_profile(name, content, curves)
        for name, content in contents.items()
    ]
    return _validate_profiles(profiles)


DEFAULT_PROFILES = load_profiles()


def _convert_value(
    raw_value: str,
    profile_field: dict[str, str],
    curves: dict[str, tuple[float, ...]],
) -> Optional[str]:
    conversion = profile_field.get("CONVERSION", "").strip()
    if not conversion:
        return None

    parts = conversion.split("|", 1)
    curve = curves.get(parts[0])
    if curve is None:
        return None
    try:
        value = float(raw_value)
    except ValueError:
        return None

    converted = sum(
        coefficient * value**power for power, coefficient in enumerate(curve)
    )
    if len(parts) == 2 and parts[1].strip().upper() == "FLOAT2":
        return f"{converted:.2f}"
    if len(parts) == 2 and parts[1].strip().upper() == "INT":
        return f"{converted:.0f}"
    return f"{converted:g}"


def _match_profile(
    telemetry_type: str,
    values: list[str],
    profiles: Sequence[dict[str, Any]],
) -> tuple[Optional[dict[str, Any]], list[str], Optional[str]]:
    mode_hint = (
        values[0].strip().lower()
        if values and values[0].strip().upper() in {"FSK", "BPSK", "PSK"}
        else None
    )
    message_type = _foxdb_message_type(telemetry_type, mode_hint)
    candidates = []
    for profile in profiles:
        if message_type not in profile["types"]:
            continue
        field_count = len(profile["fields"])
        if len(values) == field_count:
            candidates.append((profile, values, None))
        elif (
            len(values) == field_count + 1
            and values[0].strip().upper() in {"FSK", "BPSK", "PSK"}
        ):
            candidates.append((profile, values[1:], values[0]))

    if len(candidates) == 1:
        profile, matched_values, mode = candidates[0]
        return profile, matched_values, mode
    return None, values, None


def parse_foxdb_row(
    line: str, profiles: Optional[Sequence[dict[str, Any]]] = None
) -> dict[str, Any]:
    """Parse one FOXDB CSV row, retaining field values exactly as saved."""
    try:
        columns = next(csv.reader([line], strict=True))
    except (csv.Error, StopIteration) as error:
        raise FoxDBError(f"invalid CSV row: {error}") from error
    if len(columns) < 5:
        raise FoxDBError("row has fewer than five metadata columns")

    report_date, fox_id, reset_count, uptime, telemetry_type = columns[:5]
    values = columns[5:]
    mode_hint = (
        values[0].strip().lower()
        if values and values[0].strip().upper() in {"FSK", "BPSK", "PSK"}
        else None
    )
    selected_profiles = DEFAULT_PROFILES if profiles is None else profiles
    profile, values, mode = _match_profile(
        telemetry_type, values, selected_profiles
    )
    message_type = _foxdb_message_type(telemetry_type, mode_hint or mode)

    fields = []
    for index, value in enumerate(values):
        profile_field = profile["fields"][index] if profile else {}
        field = {
            "index": index,
            "field": profile_field.get("FIELD", f"field_{index}"),
            "short_name": profile_field.get("SHORT_NAME", ""),
            "raw_value": value,
        }
        if profile:
            field["unit"] = profile_field.get("UNIT", "")
            field["description"] = profile_field.get("DESCRIPTION", "")
            converted_value = _convert_value(
                value, profile_field, profile["curves"]
            )
            if converted_value is not None:
                field["converted_value"] = converted_value
        fields.append(field)

    return {
        "transport": "foxtelem-foxdb",
        "report_date": report_date,
        "fox_id": fox_id,
        "reset_count": reset_count,
        "uptime": uptime,
        "telemetry_type": telemetry_type,
        "telemetry_type_name": TYPE_LABELS.get(message_type),
        "mode": mode,
        "layout_profile": profile["name"] if profile else None,
        "value_format": (
            "raw_with_profile_conversions"
            if any("converted_value" in field for field in fields)
            else "raw_unconverted"
        ),
        "fields": fields,
    }


def _last_complete_line(path: Path) -> tuple[Optional[bytes], int]:
    """Return the last newline-terminated line and the next unread byte offset."""
    with path.open("rb") as source:
        source.seek(0, 2)
        size = source.tell()
        if size == 0:
            return None, 0

        def find_newline(before: int) -> int:
            cursor = before
            while cursor:
                amount = min(4096, cursor)
                cursor -= amount
                source.seek(cursor)
                newline = source.read(amount).rfind(b"\n")
                if newline >= 0:
                    return cursor + newline
            return -1

        source.seek(size - 1)
        ends_with_newline = source.read(1) == b"\n"
        complete_end = size if ends_with_newline else find_newline(size) + 1
        if complete_end <= 0:
            return None, 0
        line_end = complete_end - 1
        line_start = find_newline(line_end) + 1
        source.seek(line_start)
        return source.read(line_end - line_start).rstrip(b"\r"), complete_end


def _record_key(raw_line: bytes) -> Optional[tuple[datetime, int, int]]:
    try:
        columns = next(csv.reader([raw_line.decode("utf-8")], strict=True))
        if len(columns) < 5:
            return None
        report_date, _, reset_count, uptime = columns[:4]
        try:
            timestamp = datetime.strptime(report_date, "%Y%m%d%H%M%S")
        except ValueError:
            timestamp = datetime.fromisoformat(report_date.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        else:
            timestamp = timestamp.astimezone(timezone.utc)
        return timestamp, int(reset_count), int(uptime)
    except (csv.Error, UnicodeDecodeError, ValueError):
        return None


class FoxDBReader:
    """Poll FOXDB segments without writing to or locking FoxTelem's files."""

    def __init__(
        self,
        directory: Path | str,
        profiles: Optional[Sequence[dict[str, Any]]] = None,
    ) -> None:
        self.directory = Path(directory)
        self.profiles = DEFAULT_PROFILES if profiles is None else profiles
        self._offsets: dict[Path, int] = {}
        self._started = False
        self.errors: list[str] = []

    def _segments(self) -> list[tuple[Path, int, int]]:
        segments = []
        for path in self.directory.iterdir():
            match = SEGMENT_RE.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            segments.append(
                (path, int(match.group("reset")), int(match.group("uptime")))
            )
        return sorted(segments, key=lambda item: (item[1], item[2], item[0].name))

    def read_new(self) -> list[dict[str, Any]]:
        """Return the latest existing row once, then any newly appended rows."""
        segments = self._segments()
        rows: list[dict[str, Any]] = []
        self.errors = []

        def add_row(raw_line: bytes) -> None:
            try:
                rows.append(
                    parse_foxdb_row(raw_line.decode("utf-8"), self.profiles)
                )
            except (FoxDBError, UnicodeDecodeError) as error:
                self.errors.append(str(error))

        if not self._started:
            self._started = True
            latest_line = None
            latest_key = None
            for path, _, _ in segments:
                line, offset = _last_complete_line(path)
                self._offsets[path] = offset
                key = _record_key(line) if line else None
                if key is not None and (latest_key is None or key > latest_key):
                    latest_line = line
                    latest_key = key
            if latest_line:
                add_row(latest_line)

        for path, _, _ in segments:
            size = path.stat().st_size
            offset = self._offsets.get(path, 0)
            if size < offset:
                offset = 0
            with path.open("rb") as source:
                source.seek(offset)
                data = source.read()
            last_newline = data.rfind(b"\n")
            if last_newline < 0:
                self._offsets[path] = offset
                continue
            complete = data[: last_newline + 1]
            self._offsets[path] = offset + last_newline + 1
            for raw_line in complete.splitlines():
                if raw_line.strip():
                    add_row(raw_line)

        return rows
