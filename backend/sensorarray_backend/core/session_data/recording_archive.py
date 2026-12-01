"""Lossless whole-recording archive, without materialising frames in memory."""
from __future__ import annotations

import gzip
import io
import json
import zipfile
from pathlib import Path
from typing import Iterator

from .models import SessionFrame, _frame_from_history_dict


def write_recording_archive(directory: Path, destination: Path) -> None:
    metadata = json.loads((directory / 'metadata.json').read_text(encoding='utf-8'))
    if not metadata.get('clean'):
        raise ValueError('Recording must be finalised cleanly before whole-session export')
    frames = directory / ('frames.jsonl.gz' if (directory / 'frames.jsonl.gz').is_file() else 'frames.jsonl')
    events = directory / 'events.jsonl'
    if not frames.is_file() or not events.is_file():
        raise ValueError('Recording files are missing')
    with zipfile.ZipFile(destination, 'w', allowZip64=True) as archive:
        archive.write(directory / 'metadata.json', 'metadata.json', compress_type=zipfile.ZIP_DEFLATED)
        archive.write(frames, frames.name, compress_type=zipfile.ZIP_STORED if frames.suffix == '.gz' else zipfile.ZIP_DEFLATED)
        archive.write(events, 'events.jsonl', compress_type=zipfile.ZIP_DEFLATED)


def is_recording_archive(path: Path) -> bool:
    if path.suffix.lower() != '.zip':
        return False
    with zipfile.ZipFile(path) as archive:
        return any(name in archive.namelist() for name in ('frames.jsonl.gz', 'frames.jsonl'))


def iter_recording_archive(path: Path) -> Iterator[SessionFrame]:
    with zipfile.ZipFile(path) as archive:
        name = 'frames.jsonl.gz' if 'frames.jsonl.gz' in archive.namelist() else 'frames.jsonl'
        with archive.open(name) as raw:
            with io.TextIOWrapper(gzip.GzipFile(fileobj=raw) if name.endswith('.gz') else raw, encoding='utf-8') as text:
                for index, line in enumerate(text):
                    if line.strip():
                        yield _frame_from_history_dict(index, json.loads(line))


def archive_events(path: Path) -> list[dict]:
    if path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive:
            if 'events.jsonl' in archive.namelist():
                with archive.open('events.jsonl') as raw:
                    return [json.loads(line) for line in raw if line.strip()]
    if path.suffix.lower() == '.xlsx':
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            if 'events' not in wb.sheetnames:
                return []
            rows = wb['events'].iter_rows(values_only=True)
            header = list(next(rows, ()))
            if 'eventJson' in header:
                index = header.index('eventJson')
                return [json.loads(row[index]) for row in rows if row[index]]
        finally:
            wb.close()
    if path.suffix.lower() in ('.h5', '.hdf5'):
        import h5py
        with h5py.File(path, 'r') as handle:
            if 'events' in handle:
                return [json.loads(value) for value in handle['events'].asstr()[:]]
    if path.suffix.lower() == '.mat':
        import numpy as np
        from scipy.io import loadmat
        values = loadmat(path, variable_names=['events_json']).get('events_json')
        if values is not None:
            result = []
            for value in values.ravel():
                text = str(np.asarray(value).reshape(-1)[0])
                if text:
                    result.append(json.loads(text))
            return result
    return []
