"""Patient JSON loader with schema validation."""

import json
from pathlib import Path
from typing import Any


class LoadError(Exception):
    pass


def load_patient_file(path: Path) -> dict[str, Any]:
    """Load and validate a single patient JSON file."""
    if not path.exists():
        raise LoadError(f"File not found: {path}")

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    _validate_schema(data)
    return data


def load_all_patients(example_dir: Path) -> list[dict[str, Any]]:
    """Load and validate all patient JSON files from the example directory."""
    files = sorted(example_dir.glob("patient_*.json"))
    if not files:
        raise LoadError(f"No patient files found in {example_dir}")
    return [load_patient_file(f) for f in files]


def _validate_schema(data: dict[str, Any]) -> None:
    """Validate required fields and data integrity."""
    # Required top-level fields
    if data.get("schema_version") != "1.0":
        raise LoadError(f"Invalid schema_version: {data.get('schema_version')}")

    if data.get("synthetic") is not True:
        raise LoadError("synthetic must be true")

    patient = data.get("patient")
    if not patient or not isinstance(patient, dict):
        raise LoadError("Missing or invalid patient")

    patient_id = patient.get("id")
    if not patient_id or not isinstance(patient_id, str):
        raise LoadError("Missing or invalid patient.id")

    # Validate events
    events = data.get("events")
    if not events or not isinstance(events, list):
        raise LoadError("Missing or invalid events array")

    seen_ids: set[str] = set()
    prev_ts: str | None = None

    for i, event in enumerate(events):
        if not isinstance(event, dict):
            raise LoadError(f"Event[{i}] is not a dict")

        eid = event.get("id")
        if not eid or not isinstance(eid, str):
            raise LoadError(f"Event[{i}] missing or invalid id")

        if eid in seen_ids:
            raise LoadError(f"Duplicate event id: {eid}")
        seen_ids.add(eid)

        if event.get("user_id") != patient_id:
            raise LoadError(f"Event {eid}: user_id mismatch ({event.get('user_id')} != {patient_id})")

        ts = event.get("timestamp")
        if not ts:
            raise LoadError(f"Event {eid}: missing timestamp")
        if prev_ts and ts < prev_ts:
            raise LoadError(f"Event {eid}: timestamp out of order")
        prev_ts = ts

        payload = event.get("payload")
        if not isinstance(payload, dict):
            raise LoadError(f"Event {eid}: missing or invalid payload")

        if "red_flag" not in payload or not isinstance(payload["red_flag"], bool):
            raise LoadError(f"Event {eid}: red_flag must be a boolean")
