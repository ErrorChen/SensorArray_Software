import { assertNoParserCorruption, assertNoUnexplainedSequenceLoss, causalPerformanceWindow } from "../hilAssertions.mjs";
import { backendStatus, disconnectIfConnected, errorText, exportDiagnosticSession, numeric, restoreCapIfPossible, screenshot, wait, waitForSnapshot } from "../hilClient.mjs";
import {
  applyRowProfile,
  connectSerialForPhase,
  discoverSerialPorts,
  exerciseCellInspection,
  exerciseRawLogAndStatus,
  forceUncappedFirmwarePipeline,
  probeSerialWithoutCap,
  resistanceFixtureAnchorsInRange,
  selectRows,
  sendCausalPerformanceSnapshot,
  sendGuiCommand,
  sendGuiCommandWithSnapshot,
  setGlobalMode,
  setUsbStreamViaGui,
  verifyResistanceFixture
} from "../hilGuiActions.mjs";
import {
  activeCellsFresh,
  cellHealth,
  collectFailureEvidence,
  compactLog,
  compactSnapshot,
  isCompleteFreshCap,
  isCompleteFreshCapAnyRows,
  isCompleteFreshMixed,
  isCompleteFreshMode,
  logsSince
} from "../hilSnapshots.mjs";
import { observeSparseDebugRun, observeSustainedRun, runFullRateRecording } from "../hilSustainedRuns.mjs";

export async function runSerialAcceptance(ctx) {
  const { page, config, report } = ctx;
  const result = report.serial;
  try {
    const discoveredPorts = await discoverSerialPorts(ctx, "serial port refresh");
    result.observations.push({ action: "serialPortDiscovery", ports: discoveredPorts });
    if (!discoveredPorts.some((port) => port.toUpperCase() === config.serialPort.toUpperCase())) {
      result.status = "BLOCKED";
      result.errors.push(`GUI serial refresh did not find ${config.serialPort}; no missing device was counted as a hardware failure or PASS.`);
      await screenshot(ctx, "HIL_S00_serial_port_missing.png");
      return;
    }
    const portInput = page.getByPlaceholder("Enter or select a serial port");
    await portInput.fill(config.serialPort);
    const baudInput = page.locator(".modePanel input[type='number']").first();
    await baudInput.fill("115200");
    result.observations.push({ action: "guiSerialSelection", port: await portInput.inputValue(), baud: Number(await baudInput.inputValue()) });

    const diagnosticsBefore = (await backendStatus(ctx)).diagnostics;
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    let snapshot = await waitForSnapshot(ctx, (candidate) => ["connected", "streaming"].includes(candidate.connection.state), 20_000, "serial connection");
    const firstGeneration = snapshot.connection.generation;
    snapshot = await waitForSnapshot(
      ctx,
      (candidate) =>
        ["connected", "streaming"].includes(candidate.connection.state) &&
        candidate.measurement?.syncState === "synced" &&
        candidate.measurement?.appliedMode === "CAP" &&
        candidate.usbStream?.mode === "DEBUG" &&
        Number(candidate.usbStream?.dataEvery) > 1,
      90_000,
      "serial bootstrap and DEBUG stream state"
    );
    if (snapshot.usbStream?.mode !== "DEBUG" || Number(snapshot.usbStream?.dataEvery) <= 1) {
      throw new Error(`Serial default USB stream was not DEBUG/decimated: ${JSON.stringify(snapshot.usbStream)}`);
    }
    result.observations.push({ action: "connectedDebug", snapshot: compactSnapshot(snapshot), usbStream: snapshot.usbStream });
    result.observations.push(await observeSparseDebugRun(ctx, config.minimumRunMs));
    result.observations.push(await exerciseRawLogAndStatus(ctx, "serial"));
    result.observations.push(await forceUncappedFirmwarePipeline(ctx));

    result.observations.push(await setUsbStreamViaGui(ctx, "FULL"));
    snapshot = await waitForSnapshot(ctx, isCompleteFreshCapAnyRows, 60_000, "complete fresh CAP frame after USBSTREAM=FULL");
    if (snapshot.frame.rows !== 8) {
      await selectRows(ctx, 8);
      snapshot = await waitForSnapshot(ctx, isCompleteFreshCap, 30_000, "ROWS=8 CAP setup for serial HIL");
    }
    result.observations.push({ action: "connectedFull", snapshot: compactSnapshot(snapshot), cellHealth: cellHealth(snapshot) });
    result.observations.push(await exerciseCellInspection(ctx, "CAP", 0, 4));
    await screenshot(ctx, "HIL_S01_serial_cap_full.png");

    const fullRecording = await runFullRateRecording(ctx);
    result.observations.push(fullRecording);
    report.recording.status = "PASS";
    report.recording.observations.push(fullRecording);

    for (const rows of [1, 2, 3, 4, 5, 6, 7, 8]) {
      await selectRows(ctx, rows);
      let rowSnapshot = await waitForSnapshot(ctx, (candidate) => candidate.frame.rows === rows && activeCellsFresh(candidate) === rows * 8, 25_000, `ROWS=${rows} fresh frame`);
      if (rowSnapshot.commands?.pendingRows !== null && rowSnapshot.commands?.pendingRows !== undefined) {
        rowSnapshot = await waitForSnapshot(
          ctx,
          (candidate) =>
            candidate.frame.rows === rows &&
            activeCellsFresh(candidate) === rows * 8 &&
            (candidate.commands?.pendingRows === null || candidate.commands?.pendingRows === undefined),
          10_000,
          `ROWS=${rows} RAPP transaction completion`
        );
      }
      result.observations.push({ action: "rows", rows, snapshot: compactSnapshot(rowSnapshot), cellHealth: cellHealth(rowSnapshot), commands: rowSnapshot.commands || {} });
    }
    await screenshot(ctx, "HIL_S02_serial_rows_1_through_8.png");

    const modeQuery = await sendGuiCommand(ctx, "MODE?", "MODE");
    const stateQuery = await sendGuiCommand(ctx, "STATE?", "MODE");
    result.observations.push({ action: "commandPanel", modeQuery, stateQuery });

    const transitionStart = Date.now();
    await page.getByTestId("measurement-mode-control").getByRole("button", { name: "RES", exact: true }).click();
    const resSnapshot = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.measurement.appliedMode === "RES" &&
        candidate.matrix.quantity === "resistance" &&
        candidate.frame.rows === 8 &&
        candidate.frame.valid &&
        activeCellsFresh(candidate) === 64,
      30_000,
      "serial RES MAPP and fully fresh frame"
    );
    const transactionLogs = logsSince(resSnapshot, transitionStart, ["MACK", "MAPP"]);
    if (!transactionLogs.some((row) => row.tag === "MACK") || !transactionLogs.some((row) => row.tag === "MAPP")) {
      throw new Error(`Serial RES transaction did not expose both MACK and MAPP: ${JSON.stringify(transactionLogs)}`);
    }
    result.observations.push({ action: "modeToRes", transitionLogs, snapshot: compactSnapshot(resSnapshot), cellHealth: cellHealth(resSnapshot) });
    result.observations.push(await exerciseCellInspection(ctx, "RES", 0, 4));
    await screenshot(ctx, "HIL_S03_serial_res.png");
    result.observations.push(
      await observeSustainedRun(ctx, "serial RES", config.minimumRunMs, (candidate) => candidate.measurement.appliedMode === "RES" && candidate.matrix.quantity === "resistance" && activeCellsFresh(candidate) === 64)
    );

    result.observations.push(await setGlobalMode(ctx, "VOLT"));
    result.observations.push(await exerciseCellInspection(ctx, "VOLT", 0, 4));
    await screenshot(ctx, "HIL_S04_serial_volt.png");
    result.observations.push(await observeSustainedRun(ctx, "serial VOLT", config.minimumRunMs, (candidate) => isCompleteFreshMode(candidate, "VOLT")));

    const mixedTransition = await applyRowProfile(ctx, "RVRCCVVR");
    result.observations.push(mixedTransition);
    await screenshot(ctx, "HIL_S05_serial_mixed_rvrccvvr.png");
    const serialMixedRun = await observeSustainedRun(ctx, "serial mixed RVRCCVVR", config.minimumRunMs, (candidate) => isCompleteFreshMixed(candidate, "RVRCCVVR"));
    result.observations.push(serialMixedRun);
    report.mixed.observations.push({ transport: "serial", transition: mixedTransition, sustainedRun: serialMixedRun });
    await selectRows(ctx, 1);
    const mixedRowsOne = await waitForSnapshot(ctx, (candidate) => candidate.frame.rows === 1 && isCompleteFreshMixed(candidate, "RVRCCVVR"), 30_000, "serial ROWS=1 mixed frame with trailing N profile");
    result.observations.push({ action: "mixedRowsOne", snapshot: compactSnapshot(mixedRowsOne), cellHealth: cellHealth(mixedRowsOne) });
    await selectRows(ctx, 8);
    await waitForSnapshot(ctx, (candidate) => candidate.frame.rows === 8 && isCompleteFreshMixed(candidate, "RVRCCVVR"), 30_000, "serial mixed ROWS=8 restore");
    report.mixed.status = "PASS";

    result.observations.push(await setGlobalMode(ctx, "CAP"));
    await screenshot(ctx, "HIL_S06_serial_cap_return.png");

    await page.getByRole("button", { name: "Disconnect", exact: true }).click();
    await waitForSnapshot(ctx, (candidate) => candidate.connection.state === "disconnected", 15_000, "serial disconnect");
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    const reconnected = await waitForSnapshot(ctx, (candidate) => isCompleteFreshCap(candidate) && candidate.connection.generation > firstGeneration, 40_000, "serial reconnect with new generation");
    result.observations.push({ action: "reconnect", firstGeneration, newGeneration: reconnected.connection.generation, snapshot: compactSnapshot(reconnected) });
    await screenshot(ctx, "HIL_S07_serial_reconnect.png");
    await wait(5_000);

    const finalSnapshot = await backendStatus(ctx);
    const diagnosticsAfter = finalSnapshot.diagnostics;
    const crcDelta = numeric(diagnosticsAfter.crcFailures) - numeric(diagnosticsBefore.crcFailures);
    const parserRejectDelta = numeric(diagnosticsAfter.parserRejects) - numeric(diagnosticsBefore.parserRejects);
    result.observations.push({ action: "diagnostics", crcDelta, parserRejectDelta, before: diagnosticsBefore, after: diagnosticsAfter });
    result.observations.push(assertNoParserCorruption(diagnosticsBefore, diagnosticsAfter, "Serial acceptance"));
    if (report.electron.consoleErrors.length || report.electron.pageErrors.length) {
      throw new Error(`GUI errors observed: ${JSON.stringify(report.electron)}`);
    }
    result.status = "PASS";
  } catch (error) {
    result.status = "FAIL";
    result.errors.push(errorText(error));
    await probeSerialWithoutCap(ctx, result);
    result.diagnosticExport = await exportDiagnosticSession(ctx, "hardware_gui_hil_serial_failure_session.zip");
    result.failureEvidence = await collectFailureEvidence(ctx, "serial", error);
    await screenshot(ctx, "HIL_S99_serial_failure.png");
  } finally {
    await restoreCapIfPossible(ctx);
    await disconnectIfConnected(ctx);
  }
}

export async function runSerialWireProbe(ctx) {
  const { page, config, report } = ctx;
  const result = report.serial;
  const capturedParserErrors = new Map();
  try {
    const discoveredPorts = await discoverSerialPorts(ctx, "serial wire-probe port refresh");
    if (!discoveredPorts.some((port) => port.toUpperCase() === config.serialPort.toUpperCase())) {
      result.status = "BLOCKED";
      result.errors.push(`Wire probe did not find ${config.serialPort}`);
      return;
    }
    await page.getByPlaceholder("Enter or select a serial port").fill(config.serialPort);
    await page.locator(".modePanel input[type='number']").first().fill("115200");
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    await waitForSnapshot(
      ctx,
      (candidate) => candidate.bootstrap?.state === "SYNCED" && candidate.measurement?.syncState === "synced" && candidate.usbStream?.mode === "DEBUG",
      90_000,
      "serial wire-probe bootstrap"
    );
    result.observations.push(await forceUncappedFirmwarePipeline(ctx));
    result.observations.push(await setUsbStreamViaGui(ctx, "FULL"));
    await waitForSnapshot(ctx, isCompleteFreshCapAnyRows, 60_000, "serial wire-probe FULL CAP");
    const performanceStart = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
    const first = performanceStart.snapshot;
    const startedAt = new Date().toISOString();
    const started = Date.now();
    let last = first;
    while (Date.now() - started < config.wireProbeMs) {
      await wait(Math.min(1_000, config.wireProbeMs - (Date.now() - started)));
      last = await backendStatus(ctx);
      if (!["connected", "streaming"].includes(last.connection?.state) || last.connection?.mode !== "serial" || last.usbStream?.mode !== "FULL") {
        throw new Error(`Serial wire probe lost FULL streaming state: ${JSON.stringify(compactSnapshot(last))}`);
      }
      for (const row of last.logs?.rows || []) {
        if (row.tag === "PARSER") {
          capturedParserErrors.set(`${row.timestamp}:${row.rawText}`, compactLog(row));
        }
      }
    }
    const performanceEnd = await sendCausalPerformanceSnapshot(ctx, "Serial FULL wire probe");
    last = performanceEnd.snapshot;
    for (const row of last.logs?.rows || []) {
      if (row.tag === "PARSER") {
        capturedParserErrors.set(`${row.timestamp}:${row.rawText}`, compactLog(row));
      }
    }
    result.diagnosticExport = await exportDiagnosticSession(ctx, "hardware_gui_hil_serial_wire_session.zip");
    result.observations.push({
      action: "serialWireProbe",
      startedAt,
      finishedAt: new Date().toISOString(),
      elapsedMs: Date.now() - started,
      firmwarePerformance: { before: performanceStart.response, after: performanceEnd.response },
      causalWindow: causalPerformanceWindow(performanceStart.response, performanceEnd, "Serial FULL wire probe"),
      parserErrors: [...capturedParserErrors.values()],
      startDiagnostics: first.diagnostics,
      endDiagnostics: last.diagnostics,
      parserEvidence: assertNoParserCorruption(first.diagnostics, last.diagnostics, "Serial FULL wire probe"),
      sequenceEvidence: assertNoUnexplainedSequenceLoss(first.diagnostics, last.diagnostics, "Serial FULL wire probe")
    });
    result.status = "PASS";
  } catch (error) {
    result.status = "FAIL";
    result.errors.push(errorText(error));
    result.capturedParserErrors = [...capturedParserErrors.values()];
    result.diagnosticExport = result.diagnosticExport || (await exportDiagnosticSession(ctx, "hardware_gui_hil_serial_wire_failure_session.zip"));
    result.failureEvidence = await collectFailureEvidence(ctx, "serial-wire", error);
    await screenshot(ctx, "HIL_SW99_serial_wire_failure.png");
  } finally {
    await disconnectIfConnected(ctx);
  }
}

export async function runSerialSwitchingAcceptance(ctx) {
  const { config, report } = ctx;
  const result = report.switching;
  const transitions = [];
  try {
    let snapshot = await connectSerialForPhase(ctx, "Serial switching");
    if (snapshot === null) {
      result.status = "BLOCKED";
      result.errors.push(`GUI serial refresh did not find ${config.serialPort}`);
      return;
    }
    if (Number(snapshot.frame?.rows) !== 8) {
      await selectRows(ctx, 8);
      snapshot = await waitForSnapshot(ctx, (candidate) => Number(candidate.frame?.rows) === 8 && activeCellsFresh(candidate) === 64, 45_000, "Serial switching ROWS=8 precondition");
    }
    result.observations.push(await forceUncappedFirmwarePipeline(ctx));
    result.observations.push(await setUsbStreamViaGui(ctx, "FULL"));
    const performanceStart = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
    if (performanceStart.snapshot.measurement?.appliedMode === "CAP") {
      transitions.push({ cycle: 0, precondition: true, ...(await setGlobalMode(ctx, "RES")) });
    }
    try {
      await waitForSnapshot(ctx, resistanceFixtureAnchorsInRange, 30_000, "stable resistance fixture anchors");
      const fixture = await verifyResistanceFixture(ctx);
      report.resistanceFixture.status = "PASS";
      report.resistanceFixture.observations.push(fixture);
      result.observations.push(fixture);
    } catch (error) {
      const fixtureFailure = {
        action: "resistanceFixture",
        status: "FAIL",
        error: errorText(error),
        snapshot: compactSnapshot(await backendStatus(ctx))
      };
      report.resistanceFixture.status = "FAIL";
      report.resistanceFixture.errors.push(errorText(error));
      report.resistanceFixture.observations.push(fixtureFailure);
      result.observations.push(fixtureFailure);
    }
    for (let cycle = 1; cycle <= config.switchingCycles; cycle += 1) {
      transitions.push({ cycle, ...(await setGlobalMode(ctx, "CAP")) });
      transitions.push({ cycle, ...(await setGlobalMode(ctx, "RES")) });
      transitions.push({ cycle, ...(await setGlobalMode(ctx, "VOLT")) });
      transitions.push({ cycle, ...(await applyRowProfile(ctx, "RVRCCVVR")) });
      transitions.push({ cycle, ...(await applyRowProfile(ctx, "CCCCCCCC")) });
      transitions.push({ cycle, ...(await applyRowProfile(ctx, "RRRRRRRR")) });
      transitions.push({ cycle, ...(await applyRowProfile(ctx, "VVVVVVVV")) });
    }
    const performanceEnd = await sendCausalPerformanceSnapshot(ctx, "Serial 10-cycle switching");
    const parserEvidence = assertNoParserCorruption(performanceStart.snapshot.diagnostics, performanceEnd.snapshot.diagnostics, "Serial 10-cycle switching");
    const sequenceEvidence = assertNoUnexplainedSequenceLoss(performanceStart.snapshot.diagnostics, performanceEnd.snapshot.diagnostics, "Serial 10-cycle switching");
    result.observations.push({
      action: "serialSwitchingStress",
      cycles: config.switchingCycles,
      requiredTransactions: config.switchingCycles * 7,
      actualTransactions: transitions.filter((item) => !item.precondition).length,
      transitions,
      firmwarePerformance: { before: performanceStart.response, after: performanceEnd.response },
      causalWindow: causalPerformanceWindow(performanceStart.response, performanceEnd, "Serial 10-cycle switching"),
      parserEvidence,
      sequenceEvidence
    });
    await screenshot(ctx, "HIL_T01_serial_10_cycle_switching.png");
    result.status = "PASS";
  } catch (error) {
    result.status = "FAIL";
    result.observations.push({ action: "partialSerialSwitching", completedTransitions: transitions.length, transitions });
    result.errors.push(errorText(error));
    result.failureEvidence = await collectFailureEvidence(ctx, "serial-switching", error);
    await screenshot(ctx, "HIL_T99_serial_switching_failure.png");
  } finally {
    await restoreCapIfPossible(ctx);
    await disconnectIfConnected(ctx);
  }
}
