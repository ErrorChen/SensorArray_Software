from __future__ import annotations

import json
import math
from typing import Any

import numpy as np


def sanitize_json(value: Any) -> Any:
    """Recursively convert non-finite floats (NaN/Inf) to ``None`` (never 0)."""

    if value is None or isinstance(value, (bool, str, int)):
        if isinstance(value, np.bool_):
            return bool(value)
        if isinstance(value, np.integer):
            return int(value)
        return value
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, np.ndarray):
        return [sanitize_json(item) for item in value.tolist()]
    if isinstance(value, dict):
        return {str(key): sanitize_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize_json(item) for item in value]
    return value


def strict_json_dumps(value: Any) -> str:
    return json.dumps(sanitize_json(value), allow_nan=False)


__all__ = ["sanitize_json", "strict_json_dumps"]
