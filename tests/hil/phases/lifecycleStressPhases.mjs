import { assertNoParserCorruption, assertNoUnexplainedSequenceLoss, causalPerformanceWindow, deferredCommandEvidence, hasDeferredCommand } from "../hilAssertions.mjs";
import {
  backendStatus,
  disconnectIfConnected,
  errorText,
  minimizeAndRestoreWindow,
  numeric,
  presentationDiagnostics,
  rendererMemorySample,
  restoreCapIfPossible,
  safeStatus,
  screenshot,
  wait,
  waitForSnapshot
} from "../hilClient.mjs";
import {
  applyRowProfile,
  connectSerialForPhase,
  forceUncappedFirmwarePipeline,
  selectRows,
  sendCausalPerformanceSnapshot,
  sendGuiCommand,
  sendGuiCommandWithSnapshot,
  setGlobalMode,
  setUsbStreamViaGui
} from "../hilGuiActions.mjs";
import { collectFailureEvidence, compactSnapshot, compactText, isCompleteFreshCap, isCompleteFreshMode } from "../hilSnapshots.mjs";

export async function runSerialLifecycleAcceptance(ctx) {
  const { page, config, report } = ctx;
  const lifecycle = report.deviceLifecycle;
  const fdc = report.fdcIsolation;
  try {
    let snapshot = await connectSerialForPhase(ctx, "lifecycle", true);
    if (snapshot === null) {
      lifecycle.status = "BLOCKED";
      fdc.status = "BLOCKED";
      const reason = `GUI serial refresh did not find ${config.serialPort}`;
      lifecycle.errors.push(reason);
      fdc.errors.push(reason);
      return;
    }
    const attachedBootId = Number(snapshot.device?.bootId);
    if (snapshot.measurement?.syncState !== "synced") {
      const restartStarted = Date.now();
      const attachedConnectionGeneration = Number(snapshot.connection?.connectionGeneration || 0);
      await page.getByRole("tab", { name: "Advanced" }).click();
      page.once("dialog", (dialog) => void dialog.accept());
      await page.getByRole("button", { name: "Restart", exact: true }).click();
      const restarted = await waitForSnapshot(
        ctx,
        (candidate) =>
          candidate.bootstrap?.state === "SYNCED" &&
          candidate.measurement?.syncState === "synced" &&
          Number(candidate.device?.bootId) !== attachedBootId &&
          Number(candidate.connection?.connectionGeneration || 0) > attachedConnectionGeneration &&
          isCompleteFreshCap(candidate),
        150_000,
        "restart recovery from pre-existing degraded device state"
      );
      lifecycle.observations.push({
        action: "preExistingDegradedRestartRecovery",
        oldBootId: attachedBootId,
        newBootId: restarted.device?.bootId,
        restartEvidence: deferredCommandEvidence(restarted, restartStarted, "RACK", "RAPP", "RESTART"),
        snapshot: compactSnapshot(restarted)
      });
      snapshot = restarted;
    }
    const initialBootId = Number(snapshot.device?.bootId);
    if (!Number.isInteger(initialBootId)) {
      throw new Error(`Lifecycle HIL requires an authoritative bootId: ${JSON.stringify(snapshot.device)}`);
    }
    lifecycle.observations.push({ action: "bootstrap", snapshot: compactSnapshot(snapshot) });

    const recoverStarted = Date.now();
    await page.getByRole("tab", { name: "Advanced" }).click();
    const advancedAuthorityText = (await page.locator(".advancedPanel").textContent()) || "";
    const expectedCalibrationLabel = snapshot.calibration?.valid ? "Calibrated" : "Uncalibrated/default";
    for (const expectedText of [
      `boot ${initialBootId}`,
      `READY ${String(snapshot.device?.ready)}`,
      `protocol ${String(snapshot.device?.protocol?.version ?? "unknown")}`,
      `build ${String(snapshot.device?.build?.project ?? "unknown")}`,
      expectedCalibrationLabel
    ]) {
      if (!advancedAuthorityText.includes(expectedText)) {
        throw new Error(`Advanced device authority omitted ${expectedText}: ${compactText(advancedAuthorityText, 1_200)}`);
      }
    }
    lifecycle.observations.push({
      action: "advancedAuthority",
      protocol: snapshot.device?.protocol,
      build: snapshot.device?.build,
      calibration: snapshot.calibration,
      expectedCalibrationLabel
    });
    await page.getByRole("button", { name: "Recover", exact: true }).click();
    const recovered = await waitForSnapshot(
      ctx,
      (candidate) => hasDeferredCommand(candidate, recoverStarted, "RACK", "RAPP", "RECOVER", ["applied", "safe"]),
      45_000,
      "RECOVER RACK/RAPP applied"
    );
    const recoverEvidence = deferredCommandEvidence(recovered, recoverStarted, "RACK", "RAPP", "RECOVER");
    lifecycle.observations.push({ action: "recover", ...recoverEvidence, snapshot: compactSnapshot(recovered) });

    snapshot = await backendStatus(ctx);
    if (snapshot.measurement?.appliedMode !== "VOLT") {
      lifecycle.observations.push(await setGlobalMode(ctx, "VOLT"));
    }
    const voltageSnapshot = await waitForSnapshot(
      ctx,
      (candidate) =>
        isCompleteFreshMode(candidate, "VOLT") &&
        candidate.rail?.valid === true &&
        candidate.rail?.fresh === true &&
        Number.isFinite(Number(candidate.rail?.avddUv)) &&
        Number.isFinite(Number(candidate.rail?.avssUv)) &&
        Number.isFinite(Number(candidate.rail?.spanUv)) &&
        candidate.voltage?.derivedValid === true &&
        candidate.voltage?.railBootMatchesFrame === true,
      60_000,
      "fresh same-boot rail and VSS-derived voltage"
    );
    const editableRailInputs = await page.locator("input").evaluateAll((inputs) =>
      inputs.filter((input) =>
        /AVDD|AVSS/i.test([input.getAttribute("name"), input.getAttribute("placeholder"), input.getAttribute("aria-label")].filter(Boolean).join(" "))
      ).length
    );
    if (editableRailInputs !== 0) {
      throw new Error(`Production GUI exposed ${editableRailInputs} editable AVDD/AVSS inputs`);
    }
    report.rail.status = "PASS";
    report.rail.observations.push({
      action: "serialInternalRail",
      rail: voltageSnapshot.rail,
      voltage: voltageSnapshot.voltage,
      editableRailInputs
    });
    snapshot = voltageSnapshot;
    if (snapshot.measurement?.rowProfile?.appliedModes?.join("") !== "RRRRRRRR") {
      lifecycle.observations.push(await applyRowProfile(ctx, "RRRRRRRR"));
    }
    snapshot = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.measurement?.appliedMode === "RES" &&
        candidate.measurement?.rowProfile?.appliedModes?.join("") === "RESRESRESRESRESRESRESRES" &&
        isCompleteFreshMode(candidate, "RES"),
      45_000,
      "homogeneous RES precondition for FDC isolation"
    );

    const fdcStarted = Date.now();
    await page.getByRole("tab", { name: "Advanced" }).click();
    await page.getByRole("button", { name: "Enable", exact: true }).click();
    const isolated = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.fdcIsolation?.sd === "high" &&
        candidate.fdcIsolation?.verified === true &&
        candidate.fdcIsolation?.restartRequired === true &&
        hasDeferredCommand(candidate, fdcStarted, "FACK", "FAPP", "FDCISO", ["applied"]),
      45_000,
      "FDCISO FACK/FAPP and restart-required state"
    );
    const fdcApplyEvidence = deferredCommandEvidence(isolated, fdcStarted, "FACK", "FAPP", "FDCISO");
    const disableGuarded = await page.getByRole("button", { name: "Disable", exact: true }).isDisabled();
    await page.getByRole("tab", { name: "Setup" }).click();
    const capGuarded = await page.getByTestId("measurement-mode-control").getByRole("button", { name: "CAP", exact: true }).isDisabled();
    if (!disableGuarded || !capGuarded) {
      throw new Error(`FDC restart-required UI guards were incomplete: disable=${disableGuarded}, CAP=${capGuarded}`);
    }
    fdc.observations.push({ action: "enable", ...fdcApplyEvidence, state: isolated.fdcIsolation, capGuarded, disableGuarded });
    await screenshot(ctx, "HIL_L01_fdc_restart_required.png");

    const offResponse = await sendGuiCommand(ctx, "FDCISO=OFF", "FERR");
    if (offResponse.parsedFields?.reason !== "restart_required" || offResponse.parsedFields?.restartRequired !== "1") {
      throw new Error(`FDCISO=OFF did not return the expected restart_required FERR: ${JSON.stringify(offResponse)}`);
    }
    fdc.observations.push({ action: "offRejectedOnce", response: offResponse });

    const restartStarted = Date.now();
    const connectionGenerationBefore = Number(isolated.connection?.connectionGeneration || 0);
    await page.getByRole("tab", { name: "Advanced" }).click();
    page.once("dialog", (dialog) => void dialog.accept());
    await page.getByRole("button", { name: "Restart", exact: true }).click();
    const restarting = await waitForSnapshot(
      ctx,
      (candidate) => hasDeferredCommand(candidate, restartStarted, "RACK", "RAPP", "RESTART", ["restarting"]),
      30_000,
      "RESTART RACK/RAPP restarting"
    );
    const restartEvidence = deferredCommandEvidence(restarting, restartStarted, "RACK", "RAPP", "RESTART");
    lifecycle.observations.push({ action: "restartAccepted", ...restartEvidence, snapshot: compactSnapshot(restarting) });

    const rebooted = await waitForSnapshot(
      ctx,
      (candidate) =>
        Number(candidate.device?.bootId) !== initialBootId &&
        Number(candidate.connection?.connectionGeneration) > connectionGenerationBefore &&
        candidate.bootstrap?.state === "SYNCED" &&
        candidate.measurement?.syncState === "synced" &&
        candidate.fdcIsolation?.sd === "low" &&
        candidate.fdcIsolation?.restartRequired === false &&
        isCompleteFreshCap(candidate),
      150_000,
      "automatic Serial reconnect and bootstrap after RESTART"
    );
    const lifecycleEvent = [...(rebooted.device?.lifecycleEvents || [])].reverse().find(
      (event) => event.kind === "DEVICE_REBOOT" && Number(event.newBootId) === Number(rebooted.device?.bootId)
    );
    const latestCommand = rebooted.commands?.latestCommand;
    if (!lifecycleEvent?.expected || lifecycleEvent.resetCategory !== "manual_restart") {
      throw new Error(`RESTART reboot was not classified as expected/manual: ${JSON.stringify(lifecycleEvent)}`);
    }
    if (latestCommand?.commandType !== "restart" || latestCommand?.state !== "COMPLETED_AFTER_REBOOT") {
      throw new Error(`RESTART transaction did not complete after new boot: ${JSON.stringify(latestCommand)}`);
    }
    lifecycle.observations.push({
      action: "restartRecovered",
      oldBootId: initialBootId,
      newBootId: rebooted.device.bootId,
      oldConnectionGeneration: connectionGenerationBefore,
      newConnectionGeneration: rebooted.connection.connectionGeneration,
      lifecycleEvent,
      latestCommand,
      snapshot: compactSnapshot(rebooted)
    });
    fdc.observations.push({ action: "restartCleared", state: rebooted.fdcIsolation, capAvailable: true });
    await screenshot(ctx, "HIL_L02_restart_recovered_cap.png");
    lifecycle.status = "PASS";
    fdc.status = "PASS";
  } catch (error) {
    lifecycle.status = "FAIL";
    fdc.status = fdc.observations.length ? "FAIL" : "BLOCKED";
    lifecycle.errors.push(errorText(error));
    fdc.errors.push(errorText(error));
    lifecycle.failureEvidence = await collectFailureEvidence(ctx, "lifecycle", error);
    await screenshot(ctx, "HIL_L99_lifecycle_failure.png");
  } finally {
    const recovery = await ensureFdcRestartRecovered(ctx);
    if (recovery) {
      fdc.observations.push(recovery);
    }
    await disconnectIfConnected(ctx);
  }
}

export async function ensureFdcRestartRecovered(ctx) {
  const snapshot = await safeStatus(ctx);
  if (!snapshot?.fdcIsolation?.restartRequired || !["connected", "streaming"].includes(snapshot.connection?.state)) {
    return null;
  }
  const oldBootId = Number(snapshot.device?.bootId);
  const response = await ctx.page.request.post(`${ctx.backendUrl}/api/device/restart`, { data: {} });
  if (!response.ok()) {
    throw new Error(`Cleanup RESTART failed: ${response.status()} ${await response.text()}`);
  }
  const recovered = await waitForSnapshot(
    ctx,
    (candidate) =>
      Number(candidate.device?.bootId) !== oldBootId &&
      candidate.bootstrap?.state === "SYNCED" &&
      candidate.fdcIsolation?.restartRequired === false,
    150_000,
    "cleanup restart after FDC isolation"
  );
  return { action: "cleanupRestart", oldBootId, newBootId: recovered.device?.bootId };
}

export async function runGuiStressAcceptance(ctx) {
  const { page, config, report } = ctx;
  const result = report.guiStress;
  let recordingStarted = false;
  try {
    const snapshot = await connectSerialForPhase(ctx, "GUI stress");
    if (snapshot === null) {
      result.status = "BLOCKED";
      result.errors.push(`GUI serial refresh did not find ${config.serialPort}`);
      return;
    }
    if (snapshot.measurement?.appliedMode !== "CAP") {
      await setGlobalMode(ctx, "CAP");
    }
    if (Number(snapshot.frame?.rows) !== 8) {
      await selectRows(ctx, 8);
    }
    await waitForSnapshot(ctx, isCompleteFreshCap, 60_000, "GUI stress CAP ROWS=8 precondition");
    result.observations.push(await forceUncappedFirmwarePipeline(ctx));
    result.observations.push(await setUsbStreamViaGui(ctx, "FULL"));
    const performanceStart = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
    const diagnosticsBefore = performanceStart.snapshot.diagnostics;
    const memoryBefore = await rendererMemorySample(ctx);
    const presentationBefore = await presentationDiagnostics(ctx);

    const startResponse = await page.request.post(`${ctx.backendUrl}/api/recording/start`, {
      data: { directory: config.artifactRoot, allowReducedStream: false }
    });
    const startPayload = await startResponse.json();
    if (!startResponse.ok() || startPayload?.ok !== true) {
      throw new Error(`GUI stress recording start failed: ${startResponse.status()} ${JSON.stringify(startPayload)}`);
    }
    recordingStarted = true;

    const startedAt = new Date().toISOString();
    for (let cycle = 1; cycle <= 100; cycle += 1) {
      for (const tab of ["Advanced", "Setup", "Advanced", "Setup"]) {
        await page.getByRole("tab", { name: tab, exact: true }).click();
      }
      await page.getByRole("button", { name: "Raw Log", exact: true }).click();
      await page.getByRole("button", { name: "Status", exact: true }).click();
      await page.setViewportSize({ width: cycle % 2 ? 1220 : 1460, height: cycle % 3 ? 780 : 920 });
      await minimizeAndRestoreWindow(ctx);
      if (cycle % 10 === 0) {
        const current = await backendStatus(ctx);
        if (!["connected", "streaming"].includes(current.connection?.state)) {
          throw new Error(`GUI stress lost transport at cycle ${cycle}: ${JSON.stringify(current.connection)}`);
        }
      }
    }
    await wait(5_000);
    const performanceEnd = await sendCausalPerformanceSnapshot(ctx, "GUI 100-cycle stress");
    const memoryAfter = await rendererMemorySample(ctx);
    const presentationAfter = await presentationDiagnostics(ctx);
    const stopResponse = await page.request.post(`${ctx.backendUrl}/api/recording/stop`, { data: {} });
    const stopPayload = await stopResponse.json();
    recordingStarted = false;
    const recording = stopPayload?.recording || {};
    if (
      !stopResponse.ok() ||
      numeric(recording.receivedFrames) <= 0 ||
      numeric(recording.writtenFrames) !== numeric(recording.receivedFrames) ||
      numeric(recording.droppedFrames) !== 0
    ) {
      throw new Error(`GUI stress recorder continuity failed: ${JSON.stringify(stopPayload)}`);
    }
    assertNoParserCorruption(diagnosticsBefore, performanceEnd.snapshot.diagnostics, "GUI 100-cycle stress");
    assertNoUnexplainedSequenceLoss(diagnosticsBefore, performanceEnd.snapshot.diagnostics, "GUI 100-cycle stress");
    if (presentationBefore.counts !== presentationAfter.counts || !presentationAfter.text.includes("WebSocket client/server 1/1")) {
      throw new Error(`GUI resources did not plateau: ${JSON.stringify({ presentationBefore, presentationAfter })}`);
    }
    const memoryGrowthKb = numeric(memoryAfter?.workingSetSize) - numeric(memoryBefore?.workingSetSize);
    if (memoryGrowthKb > 256 * 1024) {
      throw new Error(`GUI stress renderer working set grew by ${memoryGrowthKb} KiB`);
    }
    if (report.electron.consoleErrors.length || report.electron.pageErrors.length) {
      throw new Error(`GUI errors observed during stress: ${JSON.stringify(report.electron)}`);
    }
    result.observations.push({
      action: "guiStress",
      startedAt,
      finishedAt: new Date().toISOString(),
      cycles: 100,
      tabSwitches: 400,
      logViewSwitches: 200,
      resizes: 100,
      minimiseRestoreCycles: 100,
      presentationBefore,
      presentationAfter,
      memoryBefore,
      memoryAfter,
      memoryGrowthKb,
      recording,
      causalWindow: causalPerformanceWindow(performanceStart.response, performanceEnd, "GUI 100-cycle stress"),
      parserEvidence: assertNoParserCorruption(diagnosticsBefore, performanceEnd.snapshot.diagnostics, "GUI 100-cycle stress"),
      sequenceEvidence: assertNoUnexplainedSequenceLoss(diagnosticsBefore, performanceEnd.snapshot.diagnostics, "GUI 100-cycle stress")
    });
    await screenshot(ctx, "HIL_G01_gui_100_cycle_stress.png");
    result.status = "PASS";
  } catch (error) {
    result.status = "FAIL";
    result.errors.push(errorText(error));
    result.failureEvidence = await collectFailureEvidence(ctx, "gui-stress", error);
    await screenshot(ctx, "HIL_G99_gui_stress_failure.png");
  } finally {
    if (recordingStarted) {
      try {
        await page.request.post(`${ctx.backendUrl}/api/recording/stop`, { data: {} });
      } catch {
        // Failure evidence above remains authoritative.
      }
    }
    await restoreCapIfPossible(ctx);
    await disconnectIfConnected(ctx);
  }
}
