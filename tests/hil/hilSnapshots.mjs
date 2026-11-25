import { errorText, safeStatus } from "./hilClient.mjs";

export function isCompleteFreshCap(snapshot) {
  return (
    snapshot.connection.mode === "serial" || snapshot.connection.mode === "ble"
  ) &&
    isCurrentAuthoritativeFrame(snapshot) &&
    snapshot.measurement.appliedMode === "CAP" &&
    snapshot.matrix.quantity === "capacitance" &&
    snapshot.frame.rows === 8 &&
    snapshot.frame.valid &&
    activeCellsValid(snapshot) === 64 &&
    activeCellsFresh(snapshot) === 64;
}

export function isCompleteFreshCapAnyRows(snapshot) {
  const active = Math.max(1, Math.min(8, Number(snapshot.frame?.rows) || 0)) * 8;
  return (
    ["serial", "ble"].includes(snapshot.connection.mode) &&
    isCurrentAuthoritativeFrame(snapshot) &&
    snapshot.measurement.appliedMode === "CAP" &&
    snapshot.matrix.quantity === "capacitance" &&
    snapshot.frame.valid &&
    activeCellsValid(snapshot) === active &&
    activeCellsFresh(snapshot) === active
  );
}

export function isCompleteFreshMode(snapshot, mode) {
  const quantity = mode === "CAP" ? "capacitance" : mode === "VOLT" ? "voltage" : "resistance";
  // A fresh frame can legitimately contain per-cell measurement errors (for
  // example, an open RES channel). Transaction/stability acceptance therefore
  // requires every active cell to have been attempted freshly, while cellHealth
  // records valid/error counts separately instead of misreporting a completed
  // MAPP as a timeout.
  return (
    ["serial", "ble"].includes(snapshot.connection.mode) &&
    isCurrentAuthoritativeFrame(snapshot) &&
    snapshot.measurement.appliedMode === mode &&
    snapshot.measurement.pendingMode === null &&
    snapshot.matrix.quantity === quantity &&
    snapshot.frame.valid &&
    activeCellsFresh(snapshot) === snapshot.frame.rows * 8
  );
}

export function isCompleteFreshMixed(snapshot, profile) {
  const modes = [...profile].map((mode) => (mode === "C" ? "CAP" : mode === "V" ? "VOLT" : "RES"));
  // Mixed frames use the same attempted-vs-valid distinction as homogeneous
  // V/R frames. CRC/profile/identity checks are covered by frame.valid and the
  // authoritative profile metadata; invalid cells remain explicit diagnostics.
  return (
    ["serial", "ble"].includes(snapshot.connection.mode) &&
    isCurrentAuthoritativeFrame(snapshot) &&
    snapshot.frame.layout === "MIXED" &&
    snapshot.frame.rowModes?.join("") === modes.join("") &&
    snapshot.measurement?.rowProfile?.pendingModes === null &&
    snapshot.measurement?.rowProfile?.appliedModes?.join("") === modes.join("") &&
    snapshot.frame.valid &&
    activeCellsFresh(snapshot) === snapshot.frame.rows * 8
  );
}

export function matchesMeasurementState(snapshot, expectedSnapshot) {
  if (Number(snapshot.frame?.rows) !== Number(expectedSnapshot.frame?.rows)) {
    return false;
  }
  const expectedModes = expectedSnapshot.measurement?.rowProfile?.appliedModes || [];
  if (expectedSnapshot.frame?.layout === "MIXED") {
    const profile = expectedModes.map((mode) => (mode === "CAP" ? "C" : mode === "VOLT" ? "V" : "R")).join("");
    return profile.length === 8 && isCompleteFreshMixed(snapshot, profile);
  }
  const mode = expectedSnapshot.measurement?.appliedMode;
  return ["CAP", "VOLT", "RES"].includes(mode) && isCompleteFreshMode(snapshot, mode);
}

export function isCurrentAuthoritativeFrame(snapshot) {
  const connectionGeneration = Number(snapshot.connection?.connectionGeneration);
  const frameConnectionGeneration = Number(snapshot.matrix?.connectionGeneration);
  return (
    ["connected", "streaming"].includes(snapshot.connection?.state) &&
    snapshot.matrix?.sourceTransport === snapshot.connection?.mode &&
    snapshot.frame?.quarantinedReason === "" &&
    snapshot.matrix?.quarantinedReason === "" &&
    Number.isInteger(connectionGeneration) &&
    connectionGeneration > 0 &&
    frameConnectionGeneration === connectionGeneration
  );
}

export function activeCellsValid(snapshot) {
  return snapshot.matrix.valid.slice(0, snapshot.frame.rows).flat().filter(Boolean).length;
}

export function activeCellsFresh(snapshot) {
  return snapshot.matrix.fresh.slice(0, snapshot.frame.rows).flat().filter(Boolean).length;
}

export function cellHealth(snapshot) {
  const active = snapshot.frame.rows * 8;
  return {
    active,
    valid: activeCellsValid(snapshot),
    fresh: activeCellsFresh(snapshot),
    errors: snapshot.matrix.error.slice(0, snapshot.frame.rows).flat().filter(Boolean).length,
    finite: snapshot.matrix.values.slice(0, snapshot.frame.rows).flat().filter((value) => typeof value === "number" && Number.isFinite(value)).length
  };
}

export function compactSnapshot(snapshot) {
  return {
    connection: snapshot.connection,
    device: snapshot.device,
    bootstrap: snapshot.bootstrap,
    usbStream: snapshot.usbStream,
    fdcIsolation: snapshot.fdcIsolation,
    calibration: snapshot.calibration,
    battery: snapshot.battery,
    rail: snapshot.rail,
    voltage: snapshot.voltage,
    recording: snapshot.recording,
    performance: snapshot.performance,
    commands: snapshot.commands,
    measurement: snapshot.measurement,
    frame: snapshot.frame,
    matrix: {
      quantity: snapshot.matrix.quantity,
      unit: snapshot.matrix.unit,
      wireUnit: snapshot.matrix.wireUnit,
      scale: snapshot.matrix.scale,
      sourceTransport: snapshot.matrix.sourceTransport,
      generation: snapshot.matrix.generation,
      requestId: snapshot.matrix.requestId,
      diagnostics: snapshot.matrix.diagnostics
    },
    cellHealth: cellHealth(snapshot),
    diagnostics: snapshot.diagnostics,
    rates: snapshot.rates
  };
}

export function compactStallEvidence(snapshot) {
  return {
    connection: snapshot.connection,
    device: {
      bootId: snapshot.device?.bootId,
      ready: snapshot.device?.ready,
      stage: snapshot.device?.stage,
      lastError: snapshot.device?.lastError
    },
    frame: {
      seq: snapshot.frame?.seq,
      revision: snapshot.frame?.revision,
      layout: snapshot.frame?.layout,
      rowModes: snapshot.frame?.rowModes,
      valid: snapshot.frame?.valid,
      quarantinedReason: snapshot.frame?.quarantinedReason
    },
    latestCommand: snapshot.commands?.latestCommand,
    diagnostics: {
      parserFrames: snapshot.diagnostics?.parserFrames,
      parserRejects: snapshot.diagnostics?.parserRejects,
      crcFailures: snapshot.diagnostics?.crcFailures,
      hostTransportDrop: snapshot.diagnostics?.hostTransportDrop,
      hostUnexplainedSequenceGap: snapshot.diagnostics?.hostUnexplainedSequenceGap
    }
  };
}

export function logsSince(snapshot, timeMs, tags) {
  const sinceSeconds = timeMs / 1000;
  return (snapshot.logs.rows || []).filter((row) => row.timestamp >= sinceSeconds && tags.includes(row.tag)).map(compactLog);
}

export function recentLogs(snapshot, tags, limit) {
  return (snapshot.logs.rows || []).filter((row) => tags.includes(row.tag)).slice(-limit).map(compactLog);
}

export function compactLog(row) {
  return {
    timestamp: row.timestamp,
    source: row.source,
    channel: row.channel,
    tag: row.tag,
    severity: row.severity,
    rawText: row.rawText,
    parsedFields: row.parsedFields,
    recognised: row.recognised,
    sessionGeneration: row.sessionGeneration
  };
}

export function countBy(rows, keyForRow) {
  const counts = {};
  for (const row of rows) {
    const key = String(keyForRow(row));
    counts[key] = (counts[key] || 0) + 1;
  }
  return counts;
}

export function boundaryLog(row) {
  if (!row) {
    return null;
  }
  return {
    timestamp: row.timestamp,
    source: row.source,
    channel: row.channel,
    tag: row.tag,
    sessionGeneration: row.sessionGeneration,
    rawText: compactText(row.rawText)
  };
}

export function compactText(value, maximumLength = 512) {
  if (typeof value !== "string" || !value) {
    return null;
  }
  return value.length <= maximumLength ? value : `${value.slice(0, maximumLength)}...`;
}

export async function collectFailureEvidence(ctx, scope, error) {
  const snapshot = await safeStatus(ctx);
  if (!snapshot) {
    return {
      scope,
      capturedAt: new Date().toISOString(),
      error: errorText(error),
      backendStatusAvailable: false
    };
  }
  const rows = Array.isArray(snapshot.logs?.rows) ? snapshot.logs.rows : [];
  const transportRows = rows.filter(
    (row) => row.tag === "Transport" || row.source === "host" || ["BLE_RX50", "BLE_FRAG50", "PROTO50", "FRAME_DROP", "PARSER"].includes(row.tag)
  );
  return {
    scope,
    capturedAt: new Date().toISOString(),
    error: errorText(error),
    backendStatusAvailable: true,
    connection: snapshot.connection,
    snapshot: compactSnapshot(snapshot),
    discovery: snapshot.discovery || {},
    diagnostics: { host: snapshot.diagnostics || {}, matrix: snapshot.matrix?.diagnostics || {}, rates: snapshot.rates || {} },
    logCounts: {
      totalVisible: rows.length,
      byTag: countBy(rows, (row) => row.tag || "UNKNOWN"),
      bySource: countBy(rows, (row) => row.source || "unknown"),
      byChannel: countBy(rows, (row) => row.channel || "unknown"),
      transportEvidenceByTag: countBy(transportRows, (row) => row.tag || "UNKNOWN")
    },
    parserErrors: rows.filter((row) => row.tag === "PARSER").slice(-100).map(compactLog),
    criticalLogs: rows
      .filter((row) => row.severity === "error" || ["MFAULT", "ADSFAULT", "FERR", "BATERR", "MERR", "RMERR", "RERR"].includes(row.tag))
      .slice(-100)
      .map(compactLog),
    payloadBoundary: {
      firstPayload: compactText(snapshot.matrix?.rawHeader),
      lastPayload: compactText(snapshot.matrix?.rawTrailer),
      firstRawText: boundaryLog(rows.at(0)),
      lastRawText: boundaryLog(rows.at(-1)),
      firstTransportRawText: boundaryLog(transportRows.at(0)),
      lastTransportRawText: boundaryLog(transportRows.at(-1)),
      currentFrameHeader: compactText(snapshot.matrix?.rawHeader),
      currentFrameTrailer: compactText(snapshot.matrix?.rawTrailer)
    }
  };
}
