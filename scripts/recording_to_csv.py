#!/usr/bin/env python3
"""Convert a complete SensorArray recording archive into a compact wide CSV.

Uses streaming iteration; the original archive remains the authoritative raw
record. Operation and lifecycle events are written to a separate JSONL file.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from sensorarray_backend.core.session_data.compact_tabular import write_compact_csv
from sensorarray_backend.core.session_data.recording_archive import archive_events, iter_recording_archive


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path, help="wide CSV destination")
    args = parser.parse_args()
    events = args.output.with_suffix(".events.jsonl")
    if args.output.exists() or events.exists():
        parser.error("output or event sidecar already exists; choose a new name")
    with args.output.open("x", encoding="utf-8", newline="") as handle:
        write_compact_csv(handle, iter_recording_archive(args.archive))
    with events.open("x", encoding="utf-8") as handle:
        for event in archive_events(args.archive):
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")
    print(f"Frames: {args.output}\nOperations/events: {events}")


if __name__ == "__main__":
    main()
