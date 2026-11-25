from __future__ import annotations



from sensorarray_app.domain.battery import parse_battery_fields
from sensorarray_app.domain.models import (
    RailTelemetry,
)
from sensorarray_app.store.telemetry_store import TelemetryStore



def test_battery_latest_last_good_firmware_preference_and_device_isolation():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "1", "reason": "ok"}, 100.0))
    store.update_battery(
        parse_battery_fields(
            {
                "bt": "-1",
                "valid": "0",
                "fresh": "0",
                "reason": "adc_timeout",
                "lastGoodMv": "4092",
                "lastGoodValid": "1",
                "lastGoodFresh": "1",
                "lastGoodAgeMs": "1800",
                "lastGoodFrame": "88",
            },
            101.0,
        )
    )
    failed = store.battery_snapshot(102.0)
    assert failed["batteryMv"] == 4092
    assert failed["batteryText"] == "4.092 V"
    assert failed["fresh"] is False
    assert failed["reason"] == "adc_timeout"
    assert failed["latestAttempt"]["valid"] is False
    assert failed["lastGood"]["firmwareAuthoritative"] is True
    assert failed["lastGood"]["fresh"] is True
    assert failed["lastGood"]["frame"] == 88

    store.begin_device("ble:board-a")
    assert store.battery_snapshot(103.0)["batteryMv"] == 4092
    store.begin_device("ble:board-b")
    assert store.battery_snapshot(104.0)["batteryMv"] is None
    assert store.battery_snapshot(104.0)["available"] is False


def test_battery_snapshot_preserves_legacy_flat_attempt_diagnostics():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(
        parse_battery_fields(
            {
                "bt": "4012",
                "valid": "1",
                "fresh": "1",
                "retry": "0/1",
                "unstable": "1",
                "spreadRaw": "5",
                "spreadMaxRaw": "9",
            },
            100.0,
        )
    )

    payload = store.battery_snapshot(101.0)
    assert payload["retryCount"] == 0
    assert payload["retryLimit"] == 1
    assert payload["unstableCount"] == 1
    assert payload["spreadRaw"] == 5
    assert payload["spreadMaximumRaw"] == 9
    assert payload["latestAttempt"]["spreadMaximumRaw"] == 9


def test_rail_span_is_retained_but_marked_stale_across_same_device_gap():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_rail(
        RailTelemetry(
            railSpanUv=5_126_000,
            valid=True,
            fresh=True,
            age=0,
            ageMs=100,
            source="internal_monitor",
            reason="ok",
            timestamp=100.0,
        )
    )
    assert store.rail_snapshot(101.0)["fresh"] is True
    store.mark_connection_stale()
    stale = store.rail_snapshot(102.0)
    assert stale["railSpanUv"] == 5_126_000
    assert stale["valid"] is True
    assert stale["fresh"] is False
    assert stale["reason"] == "connection_stale"


def test_fresh_rail_does_not_relabel_retained_battery_as_fresh_after_gap():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "1", "reason": "ok"}, 100.0))
    store.mark_connection_stale()
    store.update_rail(
        RailTelemetry(
            railSpanUv=5_126_000,
            valid=True,
            fresh=True,
            age=0,
            ageMs=0,
            source="internal_monitor",
            reason="ok",
            timestamp=101.0,
        )
    )
    assert store.rail_snapshot(102.0)["fresh"] is True
    assert store.battery_snapshot(102.0)["fresh"] is False


def test_same_device_connection_gap_reports_battery_as_last_known_stale_not_ok():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "1", "reason": "ok"}, 100.0))
    store.mark_connection_stale()

    payload = store.battery_snapshot(102.0)
    assert payload["batteryMv"] == 4092
    assert payload["fresh"] is False
    assert payload["lastKnown"] is True
    assert payload["state"] == "stale"
    assert payload["reason"] == "connection_stale"


def test_valid_but_nonfresh_battery_attempt_reports_stale_reason():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "1", "reason": "ok"}, 100.0))
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "0", "reason": "ok"}, 101.0))

    payload = store.battery_snapshot(102.0)
    assert payload["batteryMv"] == 4092
    assert payload["state"] == "stale"
    assert payload["reason"] == "stale"


def test_explicit_invalid_firmware_last_good_overrides_host_fallback():
    store = TelemetryStore()
    store.begin_device("ble:board-a")
    store.update_battery(parse_battery_fields({"bt": "4092", "valid": "1", "fresh": "1"}, 100.0))
    assert store.battery_snapshot(100.0)["batteryMv"] == 4092
    store.update_battery(
        parse_battery_fields(
            {"bt": "-1", "valid": "0", "fresh": "0", "bl": "-1", "blValid": "0", "reason": "adc_timeout"},
            101.0,
        )
    )
    snapshot = store.battery_snapshot(101.0)
    assert snapshot["available"] is False
    assert snapshot["batteryMv"] is None
