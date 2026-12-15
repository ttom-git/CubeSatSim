"""Read-only access to FoxTelem's segmented FOXDB telemetry files."""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any, Optional


SEGMENT_RE = re.compile(r"^(?P<base>.+)_(?P<reset>\d+)_(?P<uptime>\d+)\.log$")
PROFILE_DIR = Path(__file__).resolve().parent.parent / "spacecraft" / "FoxTelem_1.13i"
PROFILE_FILES = {
    "fsk": PROFILE_DIR / "CubeSatSim_rttelemetry.csv",
    "bpsk": PROFILE_DIR / "CubeSatSim_PSK_rttelemetry.csv",
}
RT_TYPES = {"rt", "realtime"}


class FoxDBError(ValueError):
    """A FOXDB row does not match the documented CSV record structure."""


def _read_profiles() -> dict[int, list[dict[str, str]]]:
    profiles = {}
    for path in PROFILE_FILES.values():
        with path.open(newline="", encoding="utf-8-sig") as source:
            rows = list(csv.DictReader(source))
        if rows and all(
            {"FIELD", "SHORT_NAME", "UNIT"}.issubset(row) for row in rows
        ):
            profiles[len(rows)] = rows
    return profiles


PROFILES = _read_profiles()


def parse_foxdb_row(line: str) -> dict[str, Any]:
    """Parse one FOXDB CSV row, retaining field values exactly as saved."""
    try:
        columns = next(csv.reader([line], strict=True))
    except (csv.Error, StopIteration) as error:
        raise FoxDBError(f"invalid CSV row: {error}") from error
    if len(columns) < 5:
        raise FoxDBError("row has fewer than five metadata columns")

    report_date, fox_id, reset_count, uptime, telemetry_type = columns[:5]
    values = columns[5:]
    mode: Optional[str] = None

    profile_rows = None
    if telemetry_type.strip().lower() in RT_TYPES:
        profile_rows = PROFILES.get(len(values))
        if profile_rows is None and len(values) > 1:
            possible_profile = PROFILES.get(len(values) - 1)
            if possible_profile:
                mode = values[0]
                values = values[1:]
                profile_rows = possible_profile

    fields = []
    for index, value in enumerate(values):
        profile = profile_rows[index] if profile_rows else {}
        fields.append(
            {
                "index": index,
                "field": profile.get("FIELD", f"field_{index}"),
                "short_name": profile.get("SHORT_NAME", ""),
                "raw_value": value,
            }
        )

    return {
        "transport": "foxtelem-foxdb",
        "report_date": report_date,
        "fox_id": fox_id,
        "reset_count": reset_count,
        "uptime": uptime,
        "telemetry_type": telemetry_type,
        "mode": mode,
        "layout_profile": (
            "CubeSatSim_rttelemetry.csv"
            if profile_rows and len(values) == 48
            else "CubeSatSim_PSK_rttelemetry.csv"
            if profile_rows and len(values) == 62
            else None
        ),
        "value_format": "raw_unconverted",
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


class FoxDBReader:
    """Poll FOXDB segments without writing to or locking FoxTelem's files."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)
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
                rows.append(parse_foxdb_row(raw_line.decode("utf-8")))
            except (FoxDBError, UnicodeDecodeError) as error:
                self.errors.append(str(error))

        if not self._started:
            self._started = True
            for path, _, _ in segments[:-1]:
                self._offsets[path] = path.stat().st_size
            if segments:
                latest = segments[-1][0]
                line, offset = _last_complete_line(latest)
                self._offsets[latest] = offset
                if line:
                    add_row(line)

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
