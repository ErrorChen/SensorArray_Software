import { numeric } from "./hilClient.mjs";
import { logsSince } from "./hilSnapshots.mjs";

export function assertAppliedIdentity(snapshot, accepted, applied, identity, label) {
  const acceptedId = requiredLogInteger(accepted, "id", label);
  const appliedId = requiredLogInteger(applied, "id", label);
  const appliedGeneration = requiredLogInteger(applied, "gen", label);
  const appliedFrameSeq = requiredLogInteger(applied, "seq", label);
  if (acceptedId !== appliedId) {
    throw new Error(`${label} accepted/applied request ID mismatch: ${acceptedId} != ${appliedId}`);
  }
  const expected = {
    generation: appliedGeneration,
    requestId: appliedId,
    frameSeq: appliedFrameSeq
  };
  if (Object.hasOwn(identity, "dataGeneration")) {
    expected.dataGeneration = appliedGeneration;
  }
  if (Object.hasOwn(identity, "dataRequestId")) {
    expected.dataRequestId = appliedId;
  }
  for (const key of Object.keys(expected)) {
    if (Number(identity[key]) !== expected[key]) {
      throw new Error(`${label} ${key} mismatch: ${identity[key]} != ${expected[key]}`);
    }
  }
  if (Number(snapshot.frame?.seq) < appliedFrameSeq) {
    throw new Error(`${label} visible frame sequence ${snapshot.frame?.seq} precedes RM/MAPP seq ${appliedFrameSeq}`);
  }
}

export function assertNoParserCorruption(before, after, label) {
  const crcDelta = numeric(after?.crcFailures) - numeric(before?.crcFailures);
  const parserRejectDelta = numeric(after?.parserRejects) - numeric(before?.parserRejects);
  const reasonNames = new Set([
    ...Object.keys(before?.rejectsByReason || {}),
    ...Object.keys(after?.rejectsByReason || {})
  ]);
  const rejectDeltas = {};
  for (const reason of reasonNames) {
    const delta = numeric(after?.rejectsByReason?.[reason]) - numeric(before?.rejectsByReason?.[reason]);
    if (delta > 0) {
      rejectDeltas[reason] = delta;
    }
  }
  // Sequence accounting shares rejectsByReason for backwards-compatible UI
  // visibility, but does not increment parserRejects. Keep parser integrity
  // tied to CRC and actual parser rejects. A final stale callback during a
  // tested disconnect/reconnect is an intentional safety rejection.
  const accountingReasons = new Set([
    "unknown_sequence_gap",
    "debug_unexplained_sequence_gap",
    "non_monotonic_sequence",
    "firmware_suppressed_non_fresh",
    "firmware_transport_drop_gap"
  ]);
  const disallowedRejects = Object.fromEntries(
    Object.entries(rejectDeltas).filter(
      ([reason]) => reason !== "stale_session_generation" && !accountingReasons.has(reason)
    )
  );
  const allowedStaleDelta = numeric(rejectDeltas.stale_session_generation);
  const disallowedParserRejectDelta = Math.max(0, parserRejectDelta - allowedStaleDelta);
  if (crcDelta !== 0 || disallowedParserRejectDelta !== 0 || Object.keys(disallowedRejects).length) {
    throw new Error(
      `${label} parser corruption counters changed: crc=${crcDelta}, parserRejects=${disallowedParserRejectDelta}, rejects=${JSON.stringify(disallowedRejects)}`
    );
  }
  return {
    action: "parserIntegrity",
    label,
    crcDelta,
    parserRejectDelta,
    disallowedParserRejectDelta,
    rejectDeltas,
    disallowedRejects
  };
}

export function assertReconnectBoundaryIntegrity(before, after, requiredReconnects) {
  const evidence = {
    action: "reconnectBoundaryIntegrity",
    requiredReconnects,
    reconnectDelta: numeric(after?.reconnectCount) - numeric(before?.reconnectCount),
    observedSequenceGapDelta: numeric(after?.observedSequenceGapFrames) - numeric(before?.observedSequenceGapFrames),
    firmwareSuppressedDelta: numeric(after?.firmwareSuppressedNonFresh) - numeric(before?.firmwareSuppressedNonFresh),
    firmwareDropDelta: numeric(after?.firmwareTransportDrop) - numeric(before?.firmwareTransportDrop),
    boundaryUnexplainedDelta: numeric(after?.hostUnexplainedSequenceGap) - numeric(before?.hostUnexplainedSequenceGap),
    hostTransportDropDelta: numeric(after?.hostTransportDrop) - numeric(before?.hostTransportDrop),
    hostQueueDropDelta: numeric(after?.hostQueueDrops) - numeric(before?.hostQueueDrops),
    fragmentDropDelta: numeric(after?.fragmentDrops) - numeric(before?.fragmentDrops),
    note: "Sequence jumps inside deliberate disconnect/bootstrap/configuration windows are boundary evidence, not a lossless sustained-run interval. Every connection epoch separately requires bootstrap, FF11/FF30 ROWS completion, and a fresh FF20 frame."
  };
  if (
    evidence.reconnectDelta < requiredReconnects ||
    evidence.hostTransportDropDelta !== 0 ||
    evidence.hostQueueDropDelta !== 0 ||
    evidence.fragmentDropDelta !== 0
  ) {
    throw new Error(`BLE reconnect boundary integrity failed: ${JSON.stringify(evidence)}`);
  }
  return evidence;
}

export function assertNoUnexplainedSequenceLoss(before, after, label) {
  const unknownDelta = numeric(after?.hostUnexplainedSequenceGap) - numeric(before?.hostUnexplainedSequenceGap);
  const expectedOutputDelta = numeric(after?.expectedOutputDecimation) - numeric(before?.expectedOutputDecimation);
  const intentionalDelta = numeric(after?.intentionalFirmwareDecimation) - numeric(before?.intentionalFirmwareDecimation);
  const firmwareSuppressedDelta = numeric(after?.firmwareSuppressedNonFresh) - numeric(before?.firmwareSuppressedNonFresh);
  const firmwareDropDelta = numeric(after?.firmwareReportedDrop) - numeric(before?.firmwareReportedDrop);
  const hostDropDelta = numeric(after?.hostTransportDrop) - numeric(before?.hostTransportDrop);
  const pendingFirmwareEvidenceDelta = numeric(after?.pendingFirmwareEvidenceGap) - numeric(before?.pendingFirmwareEvidenceGap);
  if (unknownDelta > 0) {
    throw new Error(
      `${label} retained ${unknownDelta} host-unexplained sequence gaps after SF50/PERF reconciliation`
    );
  }
  return {
    action: "sequenceIntegrity",
    label,
    unknownDelta,
    expectedOutputDelta,
    intentionalDelta,
    firmwareSuppressedDelta,
    firmwareDropDelta,
    hostDropDelta,
    pendingFirmwareEvidenceDelta
  };
}

export function requiredLogInteger(log, field, label) {
  const value = Number(log?.parsedFields?.[field]);
  if (!Number.isInteger(value) || value < 0) {
    throw new Error(`${label} log lacks non-negative integer ${field}: ${JSON.stringify(log)}`);
  }
  return value;
}

export function hasDeferredCommand(snapshot, startedAt, acceptedTag, terminalTag, command, terminalStates) {
  const rows = logsSince(snapshot, startedAt, [acceptedTag, terminalTag]);
  const accepted = rows.find((row) => row.tag === acceptedTag && (!row.parsedFields?.cmd || row.parsedFields.cmd === command));
  const terminal = rows.find(
    (row) => row.tag === terminalTag &&
      (!row.parsedFields?.cmd || row.parsedFields.cmd === command) &&
      terminalStates.includes(row.parsedFields?.state)
  );
  if (accepted && terminal) {
    return true;
  }
  const record = deferredCommandRecord(snapshot, startedAt, command);
  return Boolean(
    record &&
    record.acceptedMessage?.startsWith(`${acceptedTag},`) &&
    record.terminalMessage?.startsWith(`${terminalTag},`) &&
    terminalStates.includes(record.terminalRawFields?.state)
  );
}

export function deferredCommandEvidence(snapshot, startedAt, acceptedTag, terminalTag, command) {
  const rows = logsSince(snapshot, startedAt, [acceptedTag, terminalTag]);
  let accepted = rows.find((row) => row.tag === acceptedTag && (!row.parsedFields?.cmd || row.parsedFields.cmd === command));
  let terminal = rows.find((row) => row.tag === terminalTag && (!row.parsedFields?.cmd || row.parsedFields.cmd === command));
  const record = deferredCommandRecord(snapshot, startedAt, command);
  accepted ||= commandRecordLog(record, acceptedTag, "accepted");
  terminal ||= commandRecordLog(record, terminalTag, "terminal");
  if (!accepted || !terminal) {
    throw new Error(`${command} did not expose ${acceptedTag}/${terminalTag}: ${JSON.stringify(rows)}`);
  }
  const acceptedId = Number(accepted.parsedFields?.id);
  const terminalId = Number(terminal.parsedFields?.id);
  if (!Number.isInteger(acceptedId) || acceptedId !== terminalId) {
    throw new Error(`${command} request ID mismatch: ${acceptedId} != ${terminalId}`);
  }
  return { accepted, terminal, requestId: acceptedId };
}

export function deferredCommandRecord(snapshot, startedAt, command) {
  const commandType = ({ ROWMODES: "row_modes", FDCISO: "fdc_isolation" })[command] || command.toLowerCase();
  const sinceSeconds = startedAt / 1000;
  return [...(snapshot.commands?.transactions || [])].reverse().find(
    (record) => record.commandType === commandType && Number(record.sentTime) >= sinceSeconds
  );
}

export function commandRecordLog(record, tag, phase) {
  if (!record) {
    return null;
  }
  const accepted = phase === "accepted";
  const rawText = accepted ? record.acceptedMessage : record.terminalMessage;
  const parsedFields = accepted ? record.acceptedRawFields : record.terminalRawFields;
  if (!rawText?.startsWith(`${tag},`) || !parsedFields) {
    return null;
  }
  return {
    tag,
    timestamp: accepted ? record.acceptedTime : record.appliedTime,
    parsedFields,
    rawText,
    source: "serial",
    channel: "transaction-audit"
  };
}

export function causalPerformanceWindow(openingResponse, closingResult, label) {
  const startExclusive = requiredLogInteger(openingResponse, "frames", `${label} opening PERF`);
  const endInclusive = Number(closingResult?.causalSequenceEnd);
  if (!Number.isInteger(endInclusive) || endInclusive < startExclusive) {
    throw new Error(
      `${label} invalid PERF causal window: start=${startExclusive}, end=${endInclusive}`
    );
  }
  return {
    startExclusive,
    endInclusive,
    excludedLiveTail: closingResult.excludedLiveTail
  };
}
