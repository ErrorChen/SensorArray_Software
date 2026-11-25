import { assertAppliedIdentity, commandRecordLog, deferredCommandRecord, requiredLogInteger } from "./hilAssertions.mjs";
import { backendStatus, numeric, poll, safeStatus, screenshot, wait, waitForSnapshot, errorText } from "./hilClient.mjs";
import { activeCellsFresh, compactSnapshot, isCompleteFreshCap, isCompleteFreshMode, logsSince } from "./hilSnapshots.mjs";

const RESISTANCE_ANCHORS = [
  { cell: "S1D1", row: 0, col: 0, minimum: 5_000, maximum: 20_000 },
  { cell: "S8D8", row: 7, col: 7, minimum: 5_000, maximum: 20_000 },
  { cell: "S3D3", row: 2, col: 2, minimum: 800, maximum: 3_500 }
];

function isResistanceAnchorHealthy(snapshot, row, col, minimum, maximum) {
  const value = Number(snapshot.matrix?.values?.[row]?.[col]);
  return (
    Number.isFinite(value) &&
    value >= minimum &&
    value <= maximum &&
    snapshot.matrix?.expected?.[row]?.[col] === true &&
    snapshot.matrix?.acquired?.[row]?.[col] === true &&
    snapshot.matrix?.fresh?.[row]?.[col] === true &&
    snapshot.matrix?.valid?.[row]?.[col] === true &&
    snapshot.matrix?.error?.[row]?.[col] !== true
  );
}

export async function clickTransport(ctx, accessibleName) {
  await ctx.page.getByRole("tab", { name: "Setup" }).click();
  await ctx.page.getByRole("button", { name: accessibleName, exact: true }).click();
  await wait(250);
}

export async function discoverSerialPorts(ctx, pollLabel) {
  await clickTransport(ctx, "Serial");
  await ctx.page.getByTitle("Refresh ports").click();
  await poll(async () => {
    const text = await ctx.page.locator(".scanState").first().textContent();
    return Boolean(text && !text.includes("Scanning"));
  }, 15_000, pollLabel);
  return ctx.page.locator("#serial-port-options option").evaluateAll((options) =>
    options.map((option) => option.getAttribute("value") || "").filter(Boolean)
  );
}

export async function connectSerialForPhase(ctx, label, allowDegraded = false) {
  const { page, config } = ctx;
  const discoveredPorts = await discoverSerialPorts(ctx, `${label} serial port refresh`);
  if (!discoveredPorts.some((port) => port.toUpperCase() === config.serialPort.toUpperCase())) {
    return null;
  }
  await page.getByPlaceholder("Enter or select a serial port").fill(config.serialPort);
  await page.locator(".modePanel input[type='number']").first().fill("115200");
  await page.getByRole("button", { name: "Connect", exact: true }).click();
  return waitForSnapshot(
    ctx,
    (candidate) =>
      candidate.connection?.mode === "serial" &&
      ["connected", "streaming"].includes(candidate.connection?.state) &&
      candidate.bootstrap?.state === "SYNCED" &&
      (candidate.measurement?.syncState === "synced" || (allowDegraded && candidate.measurement?.syncState === "device_degraded")) &&
      candidate.device?.ready === true &&
      candidate.device?.protocol?.compatible === true,
    100_000,
    `${label} serial bootstrap`
  );
}

export async function selectRows(ctx, rows) {
  await ctx.page.getByRole("tab", { name: "Setup" }).click();
  const group = ctx.page.locator(".controlGroup").filter({ has: ctx.page.locator(".panelHeader", { hasText: "Rows" }) });
  await group.locator("select").selectOption(String(rows));
}

export async function setRowsWithEvidence(ctx, rows) {
  const startedAt = Date.now();
  await selectRows(ctx, rows);
  const snapshot = await waitForSnapshot(
    ctx,
    (candidate) =>
      candidate.frame?.rows === rows &&
      candidate.commands?.pendingRows === null &&
      candidate.commands?.activeRows === rows &&
      activeCellsFresh(candidate) === rows * 8,
    45_000,
    `BLE reconnect probe ROWS=${rows}`
  );
  const logs = logsSince(snapshot, startedAt, ["RCMD", "RAPP"]);
  const accepted = logs.find((row) => row.tag === "RCMD");
  const applied = logs.find((row) => row.tag === "RAPP");
  if (!accepted || !applied) {
    throw new Error(`BLE ROWS=${rows} reconnect probe requires RCMD and RAPP: ${JSON.stringify(logs)}`);
  }
  if (accepted.channel !== "ctrl" || applied.channel !== "log") {
    throw new Error(`BLE ROWS=${rows} reconnect probe requires FF11/ctrl RCMD and FF30/log RAPP: ${JSON.stringify(logs)}`);
  }
  assertAppliedIdentity(
    snapshot,
    accepted,
    applied,
    {
      generation: snapshot.commands?.rowsGeneration,
      requestId: snapshot.commands?.rowsAppliedRequestId,
      frameSeq: snapshot.commands?.rowsFrameSeq,
      dataGeneration: snapshot.frame?.generation,
      dataRequestId: snapshot.frame?.requestId
    },
    `ROWS=${rows}`
  );
  return { action: "rowsReconnectProbe", transport: "ble", rows, accepted, applied, snapshot: compactSnapshot(snapshot) };
}

function resolveTransactionPair(snapshot, activeTransport, startedAt, command, acceptedTag, appliedTag, label) {
  const logs = logsSince(snapshot, startedAt, [acceptedTag, appliedTag]);
  const record = activeTransport === "serial" ? deferredCommandRecord(snapshot, startedAt, command) : null;
  const accepted = logs.find((row) => row.tag === acceptedTag) || commandRecordLog(record, acceptedTag, "accepted");
  const applied = logs.find((row) => row.tag === appliedTag) || commandRecordLog(record, appliedTag, "terminal");
  if (!accepted || !applied) {
    throw new Error(`${activeTransport} ${label} requires ${acceptedTag} and ${appliedTag}: ${JSON.stringify(logs)}`);
  }
  if (activeTransport === "ble" && (accepted.channel !== "ctrl" || applied.channel !== "log")) {
    throw new Error(`BLE ${label} requires FF11/ctrl ${acceptedTag} and FF30/log ${appliedTag}: ${JSON.stringify(logs)}`);
  }
  return { logs, accepted, applied };
}

export async function setGlobalMode(ctx, mode) {
  const activeTransport = (await backendStatus(ctx)).connection.mode;
  const startedAt = Date.now();
  await ctx.page.getByRole("tab", { name: "Setup" }).click();
  await ctx.page.getByTestId("measurement-mode-control").getByRole("button", { name: mode, exact: true }).click();
  const snapshot = await waitForSnapshot(ctx, (candidate) => isCompleteFreshMode(candidate, mode), 120_000, `${activeTransport} ${mode} MAPP and complete fresh frame`);
  const { logs, accepted, applied } = resolveTransactionPair(snapshot, activeTransport, startedAt, "MODE", "MACK", "MAPP", mode);
  if (accepted.parsedFields?.new !== mode || applied.parsedFields?.new !== mode) {
    throw new Error(`BLE ${mode} MACK/MAPP payload mismatch: ${JSON.stringify(logs)}`);
  }
  const identity = {
    generation: snapshot.measurement?.generation,
    requestId: snapshot.measurement?.requestId,
    frameSeq: snapshot.measurement?.frameSeq
  };
  if (mode !== "CAP") {
    // V/R headers carry MODE gen/rid. Legacy C/D/K carries the independent
    // ROWS identity, so CAP proves MAPP only through its sequence boundary.
    identity.dataGeneration = snapshot.frame?.generation;
    identity.dataRequestId = snapshot.frame?.requestId;
  }
  assertAppliedIdentity(snapshot, accepted, applied, identity, `MODE=${mode}`);
  return { action: "globalMode", transport: activeTransport, mode, accepted, applied, snapshot: compactSnapshot(snapshot) };
}

export async function applyRowProfile(ctx, profile) {
  const activeTransport = (await backendStatus(ctx)).connection.mode;
  const modes = [...profile].map((mode) => (mode === "C" ? "CAP" : mode === "V" ? "VOLT" : "RES"));
  await ctx.page.getByRole("tab", { name: "Setup" }).click();
  const control = ctx.page.getByTestId("row-mode-profile-control");
  const startedAt = Date.now();
  for (let row = 0; row < 8; row += 1) {
    await control.getByLabel(`S${row + 1} measurement mode`).selectOption(modes[row]);
  }
  await control.getByRole("button", { name: "Apply row modes", exact: true }).click();
  const snapshot = await waitForSnapshot(
    ctx,
    (candidate) =>
      candidate.frame.layout === (new Set(modes).size > 1 ? "MIXED" : "HOMOGENEOUS") &&
      candidate.measurement?.rowProfile?.pendingModes === null &&
      candidate.measurement?.rowProfile?.appliedModes?.join("") === modes.join("") &&
      activeCellsFresh(candidate) === candidate.frame.rows * 8,
    120_000,
    `${activeTransport} ROWMODES=${profile} RMAPP and fresh frame`
  );
  const { logs, accepted, applied } = resolveTransactionPair(snapshot, activeTransport, startedAt, "ROWMODES", "RMACK", "RMAPP", profile);
  if (accepted.parsedFields?.new !== profile || applied.parsedFields?.profile !== profile) {
    throw new Error(`BLE ${profile} RMACK/RMAPP payload mismatch: ${JSON.stringify(logs)}`);
  }
  assertAppliedIdentity(
    snapshot,
    accepted,
    applied,
    {
      generation: snapshot.measurement?.rowProfile?.generation,
      requestId: snapshot.measurement?.rowProfile?.requestId,
      frameSeq: snapshot.measurement?.rowProfile?.frameSeq,
      dataGeneration: snapshot.frame?.profileGeneration,
      dataRequestId: snapshot.frame?.profileRequestId
    },
    `ROWMODES=${profile}`
  );
  return { action: "rowProfile", transport: activeTransport, profile, accepted, applied, snapshot: compactSnapshot(snapshot) };
}

export async function setUsbStreamViaGui(ctx, mode) {
  const startedAt = Date.now();
  await ctx.page.getByRole("tab", { name: "Advanced" }).click();
  const group = ctx.page.locator(".advancedPanel .controlGroup").filter({
    has: ctx.page.locator(".panelHeader.small", { hasText: "USB Stream" })
  });
  await group.getByRole("button", { name: mode, exact: true }).click();
  const snapshot = await waitForSnapshot(ctx, (candidate) => candidate.usbStream?.mode === mode && candidate.usbStream?.state === "applied", 15_000, `USBSTREAM=${mode} applied`);
  await ctx.page.getByRole("tab", { name: "Setup" }).click();
  return {
    action: "usbStream",
    mode,
    dataEvery: snapshot.usbStream?.dataEvery,
    diagEvery: snapshot.usbStream?.diagEvery,
    logs: logsSince(snapshot, startedAt, ["USBSTREAM", "ACK"])
  };
}

export async function sendGuiCommand(ctx, command, expectedTag) {
  return (await sendGuiCommandWithSnapshot(ctx, command, expectedTag)).response;
}

export async function sendGuiCommandWithSnapshot(ctx, command, expectedTag) {
  const sentAt = Date.now();
  await submitGuiCommand(ctx, command);
  const responseSnapshot = await waitForSnapshot(ctx, (candidate) => logsSince(candidate, sentAt, [expectedTag]).length > 0, 12_000, `${command} ${expectedTag} response`);
  return { response: logsSince(responseSnapshot, sentAt, [expectedTag]).at(-1), snapshot: responseSnapshot };
}

export async function sendCausalPerformanceSnapshot(ctx, label) {
  const result = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
  const causalSequenceEnd = requiredLogInteger(result.response, "frames", `${label} PERF`);
  const latestObservedSequence = Number(result.snapshot?.frame?.seq);
  return {
    ...result,
    causalSequenceEnd,
    excludedLiveTail: {
      startSequence: causalSequenceEnd + 1,
      endSequence: Number.isInteger(latestObservedSequence) ? latestObservedSequence : null,
      pendingGapCount: numeric(result.snapshot?.diagnostics?.pendingFirmwareEvidenceGap)
    }
  };
}

export async function submitGuiCommand(ctx, command) {
  const input = ctx.page.getByPlaceholder("Enter command text");
  await input.fill(command);
  await ctx.page.getByRole("button", { name: "Send", exact: true }).click();
  await ctx.page.locator(".commandRecords").waitFor({ state: "visible" });
}

export async function forceUncappedFirmwarePipeline(ctx) {
  await submitGuiCommand(ctx, "FPSCAP=OFF");
  await submitGuiCommand(ctx, "OUTCAP=OFF");
  const deadline = Date.now() + 12_000;
  let response = null;
  while (Date.now() < deadline) {
    response = await sendGuiCommand(ctx, "FPS?", "FPS");
    if (Number(response?.parsedFields?.cfcap) === 0 && Number(response?.parsedFields?.ofcap) === 0) {
      return { action: "uncappedFirmwarePipeline", captureFpsCap: 0, outputFpsCap: 0, response };
    }
    await wait(250);
  }
  throw new Error(`Firmware did not apply FPSCAP=OFF and OUTCAP=OFF: ${JSON.stringify(response)}`);
}

export async function probeSerialWithoutCap(ctx, result) {
  const snapshot = await safeStatus(ctx);
  if (!snapshot || snapshot.connection.mode !== "serial" || !["connected", "streaming"].includes(snapshot.connection.state) || isCompleteFreshCap(snapshot)) {
    return;
  }
  const probe = {
    action: "serialNoCapCommandProbe",
    reason: "Serial connected but no complete fresh CAP frame was available; MODE?/STATE? were attempted through the GUI Command panel.",
    modeQuery: null,
    stateQuery: null,
    errors: []
  };
  for (const [field, command] of [["modeQuery", "MODE?"], ["stateQuery", "STATE?"]]) {
    try {
      probe[field] = await sendGuiCommand(ctx, command, "MODE");
    } catch (error) {
      probe.errors.push({ command, error: errorText(error) });
    }
  }
  result.observations.push(probe);
}

export async function exerciseCellInspection(ctx, mode, row, col) {
  const { page } = ctx;
  const heatmap = page.locator(".heatmapCanvas");
  await heatmap.scrollIntoViewIfNeeded();
  const box = await heatmap.boundingBox();
  if (!box) {
    throw new Error(`Cannot inspect ${mode} cell because the heatmap has no visible bounding box`);
  }
  const gridWidth = box.width - 64 - 28;
  const snapshot = await backendStatus(ctx);
  const gridHeight = box.height - 28 - 72;
  const x = box.x + 64 + ((col + 0.5) * gridWidth) / 8;
  const y = box.y + 28 + ((row + 0.5) * gridHeight) / Math.max(1, Math.min(8, snapshot.frame.rows));
  const cell = `S${row + 1}D${col + 1}`;
  await poll(async () => {
    // A scheduled ECharts setOption can hide an existing tooltip. Re-enter
    // the same cell on every bounded poll so a live high-rate renderer is
    // tested without relying on one race-prone mousemove.
    await page.mouse.move(box.x + 2, box.y + 2);
    await page.mouse.move(x, y);
    const bodyText = (await page.locator("body").textContent()) || "";
    const modeSpecificText = mode === "RES" ? "Raw integer m\u03A9" : mode === "VOLT" ? "Raw integer \u00B5V" : "Raw pF";
    return bodyText.includes(cell) && bodyText.includes(`Mode: ${mode}`) && bodyText.includes(modeSpecificText);
  }, 10_000, `${mode} ${cell} tooltip`);
  await page.mouse.click(x, y);
  const selected = await waitForSnapshot(ctx, (candidate) => Array.isArray(candidate.selection?.cells) && candidate.selection.cells.includes(cell), 8_000, `${mode} ${cell} selection`);
  const trendHeader = ((await page.locator(".trendPanel .panelHeader").first().textContent()) || "").trim();
  const expectedQuantity = mode === "RES" ? "Resistance" : mode === "VOLT" ? "Voltage" : "Capacitance";
  if (!trendHeader.includes(expectedQuantity)) {
    throw new Error(`${mode} trend header did not identify ${expectedQuantity}: ${trendHeader}`);
  }
  return { action: "cellInspection", mode, cell, selection: selected.selection, trendHeader, tooltipVerified: true };
}

export async function verifyResistanceFixture(ctx) {
  const { page } = ctx;
  const current = await backendStatus(ctx);
  if (!isCompleteFreshMode(current, "RES") || Number(current.frame?.rows) !== 8) {
    throw new Error(`Resistance fixture requires a complete fresh 8x8 RES frame: ${JSON.stringify(compactSnapshot(current))}`);
  }
  const anchors = RESISTANCE_ANCHORS.map((anchor) => ({ ...anchor, value: Number(current.matrix?.values?.[anchor.row]?.[anchor.col]) }));
  for (const anchor of anchors) {
    if (!isResistanceAnchorHealthy(current, anchor.row, anchor.col, anchor.minimum, anchor.maximum)) {
      throw new Error(`Resistance fixture anchor failed: ${JSON.stringify(anchor)}`);
    }
  }
  const invalidCells = [];
  for (let row = 0; row < 8; row += 1) {
    for (let col = 0; col < 8; col += 1) {
      const errorCode = Number(current.matrix?.errorCodes?.[row]?.[col]);
      if (errorCode !== 0x08 && errorCode !== 0x0d) continue;
      const m = current.matrix;
      const evidence = {
        cell: `S${row + 1}D${col + 1}`, row, col, errorCode,
        value: m?.values?.[row]?.[col], expected: m?.expected?.[row]?.[col],
        acquired: m?.acquired?.[row]?.[col], fresh: m?.fresh?.[row]?.[col],
        valid: m?.valid?.[row]?.[col], error: m?.error?.[row]?.[col]
      };
      if (evidence.value !== null || evidence.expected !== true || evidence.acquired !== true || evidence.fresh !== true || evidence.valid !== false || evidence.error !== true) {
        throw new Error(`OPEN fixture cell lost acquired/fresh/invalid semantics: ${JSON.stringify(evidence)}`);
      }
      invalidCells.push({ ...evidence, classification: errorCode === 0x0d ? "OPEN" : "SATURATED" });
    }
  }
  const openCells = invalidCells.filter((cell) => cell.errorCode === 0x0d);
  if (!openCells.length) {
    throw new Error("Resistance fixture exposed no authoritative X0D OPEN cells");
  }
  const invalid = invalidCells[0];
  const heatmap = page.locator(".heatmapCanvas");
  await heatmap.scrollIntoViewIfNeeded();
  const box = await heatmap.boundingBox();
  if (!box) throw new Error("Resistance fixture heatmap has no visible bounding box");
  const x = box.x + 64 + ((invalid.col + 0.5) * (box.width - 64 - 28)) / 8;
  const y = box.y + 28 + ((invalid.row + 0.5) * (box.height - 28 - 72)) / 8;
  const expectedError = `X${invalid.errorCode.toString(16).toUpperCase().padStart(2, "0")}`;
  await poll(async () => {
    await page.mouse.move(box.x + 2, box.y + 2);
    await page.mouse.move(x, y);
    const bodyText = (await page.locator("body").textContent()) || "";
    return bodyText.includes(invalid.cell) && bodyText.includes(expectedError) && bodyText.includes("Acquired: yes") && bodyText.includes("Fresh: yes") && bodyText.includes("Valid: no");
  }, 10_000, `${invalid.cell} ${invalid.classification} tooltip semantics`);
  await screenshot(ctx, "HIL_T00_resistance_fixture_open.png");
  return {
    action: "resistanceFixture",
    anchors,
    openCount: openCells.length,
    saturatedCount: invalidCells.filter((cell) => cell.errorCode === 0x08).length,
    invalidSample: invalid,
    tooltipError: expectedError
  };
}

export function resistanceFixtureAnchorsInRange(snapshot) {
  if (!isCompleteFreshMode(snapshot, "RES") || Number(snapshot.frame?.rows) !== 8) {
    return false;
  }
  return RESISTANCE_ANCHORS.every(({ row, col, minimum, maximum }) => isResistanceAnchorHealthy(snapshot, row, col, minimum, maximum));
}

export async function exerciseRawLogAndStatus(ctx, transport) {
  const { page } = ctx;
  await page.getByRole("button", { name: "Status", exact: true }).click();
  await page.locator(".statusList").waitFor({ state: "visible", timeout: 5_000 });
  const statusCardCount = await page.locator(".statusCard").count();
  const statusText = ((await page.locator(".statusList").textContent()) || "").trim().slice(0, 1_000);
  await page.getByRole("button", { name: "Raw Log", exact: true }).click();
  const terminal = page.locator(".logTerminal");
  await terminal.waitFor({ state: "visible", timeout: 5_000 });
  const rawLogText = ((await terminal.textContent()) || "").trim();
  if (!rawLogText) {
    throw new Error(`${transport} Raw Log was empty during connected hardware acceptance`);
  }
  return {
    action: "rawLogAndStatus",
    transport,
    statusCardCount,
    statusText: statusText.length === 1_000 ? `${statusText}...` : statusText,
    rawLogCharacters: rawLogText.length,
    rawLogTail: rawLogText.slice(-1_000)
  };
}
