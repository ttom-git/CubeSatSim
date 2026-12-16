"""Write HIL observations to a local, field-oriented CSV file."""

from __future__ import annotations

import csv
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4


CSV_COLUMNS = (
    "logged_at_utc",
    "source_mode",
    "source_backend",
    "event_id",
    "event_type",
    "field_path",
    "value_json",
)


class LoggingError(ValueError):
    """The requested logging operation is not valid."""


def _flatten(value: Any, path: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict) and value:
        for key, child in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            yield from _flatten(child, child_path)
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            child_path = f"{path}[{index}]"
            yield from _flatten(child, child_path)
    else:
        yield path or "$", value


class CSVSessionLogger:
    """Maintain one active CSV log, appending observations as flattened fields."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory).expanduser()
        self._lock = threading.Lock()
        self._file = None
        self._writer = None
        self._source_mode: str | None = None
        self._source_backend: str | None = None
        self._path: Path | None = None
        self._event_count = 0
        self._row_count = 0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> dict[str, Any]:
        return {
            "active": self._file is not None,
            "source_mode": self._source_mode,
            "source_backend": self._source_backend,
            "path": str(self._path) if self._path is not None else None,
            "events": self._event_count,
            "rows": self._row_count,
        }

    def start(self, source_mode: str, source_backend: str) -> dict[str, Any]:
        if source_mode not in ("ssh", "rf"):
            raise LoggingError("logging is supported only for SSH and RF sources")
        with self._lock:
            if self._file is not None:
                raise LoggingError("a logging session is already active")
            self.directory.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            filename = (
                f"cubesatsim-hil_{source_mode}_{timestamp}_{uuid4().hex[:8]}.csv"
            )
            path = self.directory / filename
            output = path.open("x", encoding="utf-8", newline="")
            writer = csv.writer(output)
            writer.writerow(CSV_COLUMNS)
            output.flush()
            self._file = output
            self._writer = writer
            self._source_mode = source_mode
            self._source_backend = source_backend
            self._path = path
            self._event_count = 0
            self._row_count = 0
            return self._status_locked()

    def append(
        self, source_mode: str, event_type: str, record: dict[str, Any]
    ) -> dict[str, Any]:
        with self._lock:
            if self._file is None or self._writer is None:
                raise LoggingError("no logging session is active")
            if source_mode != self._source_mode:
                raise LoggingError(
                    f"active log source is {self._source_mode}, not {source_mode}"
                )
            try:
                fields = [
                    (
                        field_path,
                        json.dumps(
                            value,
                            ensure_ascii=False,
                            allow_nan=False,
                            separators=(",", ":"),
                        ),
                    )
                    for field_path, value in _flatten(record)
                ]
            except (TypeError, ValueError) as error:
                raise LoggingError(f"record is not valid JSON data: {error}") from error

            logged_at = datetime.now(timezone.utc).isoformat()
            event_id = self._event_count + 1
            for field_path, value_json in fields:
                self._writer.writerow(
                    (
                        logged_at,
                        self._source_mode,
                        self._source_backend,
                        event_id,
                        event_type,
                        field_path,
                        value_json,
                    )
                )
            self._file.flush()
            self._event_count = event_id
            self._row_count += len(fields)
            return self._status_locked()

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if self._file is not None:
                self._file.flush()
                self._file.close()
                self._file = None
                self._writer = None
            status = self._status_locked()
            self._source_mode = None
            self._source_backend = None
            return status
