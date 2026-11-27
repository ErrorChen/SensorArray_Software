import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { createBackendSnapshot } from "../helpers/snapshot";
import { defaultSetupProfile } from "../../../frontend/state/setupProfile";
import { MeasurementModeControl, measurementControlView } from "../../../frontend/components/SetupPanel/MeasurementModeControl";

describe("MeasurementModeControl state", () => {
  it("shows requested VOLT separately while CAP remains applied", () => {
    const snapshot = createBackendSnapshot();
    snapshot.measurement.pendingMode = "VOLT";
    snapshot.measurement.transitionState = "accepted";
    snapshot.measurement.requestId = 42;

    expect(measurementControlView(snapshot)).toEqual({
      appliedMode: "CAP",
      pendingMode: "VOLT",
      transitionState: "accepted",
      status: "Waiting for firmware apply (MAPP #42)",
      requestId: 42,
      busy: true,
      error: ""
    });
  });

  it("surfaces timeout/error state without committing the pending mode", () => {
    const snapshot = createBackendSnapshot();
    snapshot.measurement.pendingMode = "RES";
    snapshot.measurement.transitionState = "timeout";
    snapshot.measurement.error = "MAPP timeout";

    const view = measurementControlView(snapshot);
    expect(view.appliedMode).toBe("CAP");
    expect(view.pendingMode).toBe("RES");
    expect(view.busy).toBe(false);
    expect(view.error).toBe("MAPP timeout");
  });

  it("renders applied and pending modes as separate user-visible state", () => {
    const snapshot = createBackendSnapshot();
    snapshot.measurement.pendingMode = "VOLT";
    snapshot.measurement.transitionState = "accepted";
    snapshot.measurement.requestId = 42;
    const html = renderToStaticMarkup(
      createElement(MeasurementModeControl, {
        client: null,
        snapshot,
        setupProfile: defaultSetupProfile("."),
        onSetupProfileChange: () => undefined,
        onError: () => undefined
      })
    );
    expect(html).toContain("Applied mode");
    expect(html).toContain("CAP");
    expect(html).toContain("\u2192 VOLT");
    expect(html).toContain("Waiting for firmware apply (MAPP #42)");
  });

  it("removes AVDD/AVSS inputs and presents internal rail telemetry read-only", () => {
    const snapshot = createBackendSnapshot({ mode: "VOLT" });
    snapshot.measurement.railTelemetry = {
      railSpanUv: 5_126_000,
      valid: true,
      fresh: true,
      age: 1.8,
      source: "internal_monitor",
      reason: "",
      timestamp: 123
    };
    const html = renderToStaticMarkup(
      createElement(MeasurementModeControl, {
        client: null,
        snapshot,
        setupProfile: defaultSetupProfile("."),
        onSetupProfileChange: () => undefined,
        onError: () => undefined
      })
    );
    expect(html).toContain("ADS analogue rail span");
    expect(html).toContain("AVDD \u2212 AVSS: 5.126 V");
    expect(html).toContain("age: 1.8 s");
    expect(html).toContain("source: internal monitor");
    expect(html).not.toContain("Measured AVDD to GND");
    expect(html).not.toContain("Measured AVSS to GND");
    expect(html).not.toContain("<input");
  });

  it("keeps a retained rail span visible with stale age", () => {
    const snapshot = createBackendSnapshot({ mode: "VOLT" });
    snapshot.measurement.railTelemetry = {
      railSpanUv: 5_126_000,
      valid: false,
      fresh: false,
      age: 12,
      source: "internal_monitor",
      reason: "connection_stale",
      timestamp: 123
    };
    const html = renderToStaticMarkup(createElement(MeasurementModeControl, {
      client: null,
      snapshot,
      setupProfile: defaultSetupProfile("."),
      onSetupProfileChange: () => undefined,
      onError: () => undefined
    }));
    expect(html).toContain("AVDD − AVSS: 5.126 V");
    expect(html).toContain("stale 12 s");
  });

  it("blocks global MODE while a row-profile transaction is requested or accepted", () => {
    const snapshot = createBackendSnapshot();
    snapshot.measurement.rowProfile!.transitionState = "accepted";
    snapshot.measurement.rowProfile!.pendingModes = ["RES", "VOLT", "VOLT", "CAP", "CAP", "VOLT", "VOLT", "RES"];

    expect(measurementControlView(snapshot).busy).toBe(true);
    const html = renderToStaticMarkup(
      createElement(MeasurementModeControl, {
        client: {} as never,
        snapshot,
        setupProfile: defaultSetupProfile("."),
        onSetupProfileChange: () => undefined,
        onError: () => undefined
      })
    );
    expect((html.match(/disabled=""/g) ?? [])).toHaveLength(3);
  });

  it("guards CAP while FDC shutdown requires a device restart", () => {
    const snapshot = createBackendSnapshot({ mode: "RES" });
    snapshot.fdcIsolation = { sd: "high", verified: true, restartRequired: true };
    const html = renderToStaticMarkup(createElement(MeasurementModeControl, {
      client: {} as never,
      snapshot,
      setupProfile: defaultSetupProfile("."),
      onSetupProfileChange: () => undefined,
      onError: () => undefined
    }));
    expect(html).toContain("CAP is unavailable while FDC shutdown is active");
    expect(html).toContain("Restart the device to reinitialise FDC frontends before selecting CAP");
  });

  it("displays NONE without highlighting CAP when firmware is in SAFE state", () => {
    const snapshot = createBackendSnapshot({ mode: "CAP" });
    snapshot.measurement.deviceState = "SAFE";
    snapshot.measurement.transitionState = "error";
    snapshot.measurement.error = "Device state=SAFE, mode=NONE, err=0x106";
    snapshot.configAuthority = {
      known: true,
      sessionId: "1122334455667788",
      bootId: 2,
      revision: 3,
      appliedFrameBoundary: 15,
      state: "SAFE",
      mode: "NONE",
      rows: 8,
      profile: Array.from({ length: 8 }, () => "CAP")
    };
    const html = renderToStaticMarkup(createElement(MeasurementModeControl, {
      client: {} as never,
      snapshot,
      setupProfile: defaultSetupProfile("."),
      onSetupProfileChange: () => undefined,
      onError: () => undefined
    }));
    expect(html).toContain(">NONE<");
    expect(html).toContain("Device reported SAFE state (no active measurement mode)");
    expect(html).not.toContain('aria-pressed="true"');
  });

  it("shows external rail calibration controls and 0x106 guidance when railMonitor is unavailable", () => {
    const snapshot = createBackendSnapshot({ mode: "CAP" });
    snapshot.device = {
      bootId: 1,
      bootCount: 1,
      resetReason: "power_on",
      ready: true,
      stage: "ready",
      lastError: null,
      protocol: { version: 2, railMonitorCapability: "unavailable", adcCrc: "crc8" },
      build: null,
      lifecycleEvents: []
    };
    snapshot.measurement.deviceState = "DEGRADED";
    snapshot.measurement.transitionState = "error";
    snapshot.measurement.error = "Device state=DEGRADED, mode=NONE, err=0x106 (ESP_ERR_NOT_SUPPORTED)";
    const html = renderToStaticMarkup(
      createElement(MeasurementModeControl, {
        client: {} as never,
        snapshot,
        setupProfile: defaultSetupProfile("."),
        onSetupProfileChange: () => undefined,
        onError: () => undefined
      })
    );
    expect(html).toContain('data-testid="external-rail-calibration"');
    expect(html).toContain("Measured AVDD to GND (V)");
    expect(html).toContain("Measured AVSS to GND (V)");
    expect(html).toContain("Apply rail calibration");
    expect(html).toContain("Error 0x106 (ESP_ERR_NOT_SUPPORTED)");
  });
});
