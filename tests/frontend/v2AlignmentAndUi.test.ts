import { describe, expect, it } from "vitest";

import type { HistoryPayload } from "../../frontend/api/types";
import {
  buildDynamicHeatmapOption,
  formatHeatmapCellLabel,
  formatHeatmapTooltip
} from "../../frontend/components/Heatmap/Heatmap";
import { historyForMode } from "../../frontend/components/TrendGrid/TrendGrid";
import { measurementMatrixIsCurrent, snapshotForDisplay } from "../../frontend/state/appStore";
import { colourDomainForMode } from "../../frontend/state/heatmap";
import { matrixDisplayUnit, transitionDescription } from "../../frontend/state/measurement";
import { createBackendSnapshot } from "./helpers/snapshot";

describe("v2 protocol & UI alignment", () => {
  it("clears stale matrix across transport/session changes and disconnect", () => {
    const bleVisual = createBackendSnapshot({ mode: "CAP" });
    bleVisual.connection.mode = "ble";
    bleVisual.connection.connectionGeneration = 1;
    bleVisual.connection.ownerToken = "ble-1";
    bleVisual.matrix.displayValues[0][0] = 42.0;

    const serialReconnecting = createBackendSnapshot({ mode: "CAP" });
    serialReconnecting.connection.mode = "serial";
    serialReconnecting.connection.state = "reconnecting";
    serialReconnecting.connection.connectionGeneration = 2;
    serialReconnecting.connection.ownerToken = "ser-2";
    serialReconnecting.frame.valid = false;
    serialReconnecting.frame.seq = null;
    serialReconnecting.matrix.displayValues[0][0] = null;

    const result = snapshotForDisplay(serialReconnecting, bleVisual);
    expect(result.connection.mode).toBe("serial");
    expect(result.frame.valid).toBe(false);
    expect(result.matrix.displayValues[0][0]).toBeNull();
  });

  it("checks v2 firmwareSession + configRevision authority cleanly", () => {
    const snap = createBackendSnapshot({ mode: "CAP" });
    snap.configAuthority = {
      known: true,
      sessionId: "0123456789ABCDEF",
      revision: 10
    };
    snap.frame.firmwareSession = "0123456789ABCDEF";
    snap.frame.configRevision = 9;
    expect(measurementMatrixIsCurrent(snap, null)).toBe(false);

    snap.frame.configRevision = 10;
    expect(measurementMatrixIsCurrent(snap, null)).toBe(true);
  });

  it("formats v2 transition states and rail_normalized unit", () => {
    const snap = createBackendSnapshot({ mode: "VOLT", unit: "V" });
    snap.measurement.transitionState = "outcome_unknown";
    expect(transitionDescription(snap)).toContain("CONFIG?");
    snap.measurement.transitionState = "resync_confirmed";
    expect(transitionDescription(snap)).toContain("resynced");

    snap.display.voltageReference = "rail_normalized";
    expect(matrixDisplayUnit(snap)).toBe("%");
  });

  it("labels unacquired cells before invalid, exposes v2 tooltip fields, and preserves voltage-scale id", () => {
    const snap = createBackendSnapshot({ mode: "VOLT" });
    snap.display.voltageReference = "rail_normalized";
    snap.frame.firmwareSession = "AABBCCDDEE112233";
    snap.frame.bootId = 7;
    snap.frame.configRevision = 12;
    snap.frame.modeGeneration = 4;
    snap.frame.modeRequestId = 9;
    snap.frame.rowsGeneration = 2;
    snap.frame.rowsRequestId = 1;
    snap.matrix.valid[0][1] = false;
    snap.matrix.acquired![0][1] = false;
    snap.matrix.errorCodes[0][1] = 0x14;

    expect(formatHeatmapCellLabel(snap, 0, 1, null)).toBe("not acquired");
    expect(colourDomainForMode("VOLT", "absolute_pf", "rail_normalized")).toBe("voltage_rail_normalized");

    const tooltip = formatHeatmapTooltip({ value: [0, 0, 0, "S1D1", 1] } as never, snap);
    expect(tooltip).toContain("Session: AABBCCDDEE112233");
    expect(tooltip).toContain("Boot ID: 7");
    expect(tooltip).toContain("Config rev: 12");
    expect(tooltip).toContain("Mode gen/rid: 4 / 9");
    expect(tooltip).toContain("Rows gen/rid: 2 / 1");

    const option = buildDynamicHeatmapOption(snap, new Set(["S1D1"]));
    const visualMapIds = Array.isArray(option.visualMap) ? option.visualMap.map((vm) => vm.id) : [];
    expect(visualMapIds).toContain("voltage-scale");
  });

  it("filters TrendGrid history when voltageReference or connectionGeneration mismatches", () => {
    const history: HistoryPayload = {
      mode: "VOLT",
      quantity: "voltage",
      selectionRevision: 1,
      title: "S1 Primary FDC D1-D4",
      unit: "V",
      voltageReference: "ground",
      connectionGeneration: 1,
      revision: 1,
      series: [{ cell: "S1D1", points: [{ seq: 1, timeSeconds: 0.1, value: 0.5, valid: true, fresh: true }] }]
    };
    expect(historyForMode(history, "VOLT", "ground", 1)).not.toBeNull();
    expect(historyForMode(history, "VOLT", "rail_normalized", 1)).toBeNull();
    expect(historyForMode(history, "VOLT", "ground", 2)).toBeNull();
  });
});
