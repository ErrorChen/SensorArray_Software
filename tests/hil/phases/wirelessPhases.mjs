import { execFile as execFileCallback } from "node:child_process";
import { promisify } from "node:util";

import { assertNoParserCorruption, assertReconnectBoundaryIntegrity } from "../hilAssertions.mjs";
import { backendStatus, cssEscape, disconnectIfConnected, errorText, numeric, poll, screenshot, wait, waitForSnapshot } from "../hilClient.mjs";
import {
  applyRowProfile,
  clickTransport,
  exerciseCellInspection,
  exerciseRawLogAndStatus,
  selectRows,
  sendGuiCommand,
  setGlobalMode,
  setRowsWithEvidence
} from "../hilGuiActions.mjs";
import {
  activeCellsFresh,
  cellHealth,
  collectFailureEvidence,
  compactSnapshot,
  isCompleteFreshCap,
  isCompleteFreshCapAnyRows,
  isCompleteFreshMixed,
  isCompleteFreshMode,
  matchesMeasurementState,
  recentLogs
} from "../hilSnapshots.mjs";
import { evaluateBatteryLastGood, observeSustainedRun } from "../hilSustainedRuns.mjs";

const execFile = promisify(execFileCallback);

export async function runBleAcceptance(ctx) {
  const { page, config, report } = ctx;
  const result = report.ble;
  let stabilityAttempted = false;
  let voltageAttempted = false;
  try {
    await clickTransport(ctx, "Bluetooth LE");
    const scanStartedAt = Date.now();
    await page.getByRole("button", { name: "Scan", exact: true }).click();
    await poll(async () => {
      const label = await page.getByRole("button", { name: /Scan/ }).textContent();
      return !label?.includes("Scanning");
    }, 30_000, "BLE GUI scan");
    const scanSnapshot = await backendStatus(ctx);
    result.observations.push({ action: "scan", durationMs: Date.now() - scanStartedAt, state: scanSnapshot.discovery.bleState, devices: scanSnapshot.discovery.bleResults });
    await screenshot(ctx, "HIL_B01_ble_scan.png");

    const candidates = scanSnapshot.discovery.bleResults.filter((device) => device.address && (device.verified || /^CscArray_/i.test(device.name || "")));
    if (!candidates.length) {
      result.status = "BLOCKED";
      result.errors.push("BLE adapter scan completed through the GUI, but no verified/name-matched SensorArray device was visible.");
      return;
    }
    const selected = candidates.find((device) => device.verified) || candidates[0];
    const deviceSelect = page.locator(".modePanel select").first();
    if ((await deviceSelect.locator(`option[value="${cssEscape(selected.address)}"]`).count()) === 0) {
      const advanced = page.getByLabel("Advanced devices");
      if (await advanced.count()) {
        await advanced.check();
      }
    }
    await deviceSelect.selectOption(selected.address);
    result.observations.push({ action: "selectedDevice", device: selected });
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    const connected = await waitForSnapshot(ctx, (candidate) => candidate.connection.mode === "ble" && candidate.connection.state === "streaming", 35_000, "BLE streaming");
    const firstGeneration = connected.connection.generation;
    let initialCap = await waitForSnapshot(ctx, isCompleteFreshCapAnyRows, 45_000, "BLE complete fresh CAP frame");
    if (initialCap.frame.rows !== 8) {
      await selectRows(ctx, 8);
      initialCap = await waitForSnapshot(ctx, isCompleteFreshCap, 30_000, "ROWS=8 CAP setup for BLE HIL");
    }
    result.observations.push({ action: "connected", snapshot: compactSnapshot(initialCap), cellHealth: cellHealth(initialCap), gatt: recentLogs(initialCap, ["Transport"], 8) });
    result.observations.push(await exerciseCellInspection(ctx, "CAP", 0, 4));
    await screenshot(ctx, "HIL_B02_ble_cap.png");
    if (config.requestedPhase === "ble-reconnect") {
      result.observations.push(await runBleUnexpectedReconnectStress(ctx, selected.address, 30, "rows"));
      const finalReconnect = await backendStatus(ctx);
      result.observations.push(assertNoParserCorruption(initialCap.diagnostics, finalReconnect.diagnostics, "BLE reconnect-only phase"));
      result.observations.push(assertReconnectBoundaryIntegrity(initialCap.diagnostics, finalReconnect.diagnostics, 30));
      result.status = "PASS";
      await screenshot(ctx, "HIL_B06_ble_reconnect.png");
      return;
    }
    if (config.requestedPhase === "mixed") {
      result.observations.push({ action: "phase", phase: "mixed", note: "CAP attach is only the prerequisite for an independent mixed/profile HIL run." });
      await runMixedAcceptance(ctx, result);
      const finalMixedPhase = await backendStatus(ctx);
      result.observations.push(assertNoParserCorruption(initialCap.diagnostics, finalMixedPhase.diagnostics, "BLE mixed phase"));
      result.status = "PASS";
      return;
    }
    stabilityAttempted = true;
    const capStability = await observeSustainedRun(ctx, "BLE CAP", config.minimumRunMs, isCompleteFreshCap);
    result.observations.push(capStability);
    report.stability.observations.push(capStability);
    result.observations.push(await exerciseRawLogAndStatus(ctx, "ble"));

    result.observations.push({ action: "ff10Ff11StateQuery", response: await sendGuiCommand(ctx, "STATE?", "MODE") });

    for (const rows of [1, 8]) {
      await selectRows(ctx, rows);
      const rowFrame = await waitForSnapshot(ctx, (candidate) => candidate.frame.rows === rows && activeCellsFresh(candidate) === rows * 8, 30_000, `BLE ROWS=${rows} physical frame`);
      result.observations.push({ action: "bleRows", rows, snapshot: compactSnapshot(rowFrame), commands: rowFrame.commands, cellHealth: cellHealth(rowFrame) });
    }
    await screenshot(ctx, "HIL_B03_ble_rows.png");

    // The current firmware contract publishes MACK over FF11 (ctrl) and the
    // terminal MAPP over FF30 (log). Data frames never complete a transaction.
    result.observations.push(await setGlobalMode(ctx, "RES"));
    await screenshot(ctx, "HIL_B04_ble_res_applied.png");
    const resStability = await observeSustainedRun(ctx, "BLE RES", config.minimumRunMs, (candidate) => isCompleteFreshMode(candidate, "RES"));
    result.observations.push(resStability);
    report.stability.observations.push(resStability);

    result.observations.push(await setGlobalMode(ctx, "CAP"));
    await screenshot(ctx, "HIL_B05_ble_cap_return.png");

    voltageAttempted = true;
    result.observations.push(await setGlobalMode(ctx, "VOLT"));
    const voltSnapshot = await backendStatus(ctx);
    if ((await page.getByLabel("Measured AVDD to GND").count()) || (await page.getByLabel("Measured AVSS to GND").count())) {
      throw new Error("Production GUI still exposed AVDD/AVSS inputs during BLE VOLT acceptance");
    }
    const rail = voltSnapshot.measurement?.railTelemetry;
    if (!rail?.valid || rail.fresh !== true || typeof rail.railSpanUv !== "number" || rail.source !== "internal_monitor") {
      report.rail.status = "FAIL";
      report.rail.errors.push(`Internal read-only rail telemetry unavailable in VOLT: ${JSON.stringify(rail)}`);
      throw new Error(report.rail.errors.at(-1));
    }
    report.rail.status = "PASS";
    report.rail.observations.push({ snapshot: rail, avddInputs: 0, avssInputs: 0 });
    await screenshot(ctx, "HIL_B06_ble_volt_rail_readonly.png");
    const voltStability = await observeSustainedRun(ctx, "BLE VOLT", config.minimumRunMs, (candidate) => isCompleteFreshMode(candidate, "VOLT"));
    result.observations.push(voltStability);
    report.stability.observations.push(voltStability);
    report.voltage.status = "PASS";

    await runMixedAcceptance(ctx, result);
    report.stability.status = "PASS";

    result.observations.push(await runBleUnexpectedReconnectStress(ctx, selected.address, 30));

    const beforeManualReconnect = await backendStatus(ctx);
    await page.getByRole("button", { name: "Disconnect", exact: true }).click();
    await waitForSnapshot(ctx, (candidate) => candidate.connection.state === "disconnected", 20_000, "BLE disconnect");
    await page.getByRole("button", { name: "Connect", exact: true }).click();
    const reconnected = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.connection.mode === "ble" &&
        candidate.connection.state === "streaming" &&
        candidate.connection.generation > firstGeneration &&
        candidate.bootstrap?.state === "SYNCED" &&
        Number(candidate.device?.bootId) === Number(beforeManualReconnect.device?.bootId),
      60_000,
      "BLE manual stop/start reconnect and same-boot bootstrap"
    );
    const reconnectedFrame = await waitForSnapshot(ctx, (candidate) => matchesMeasurementState(candidate, beforeManualReconnect), 45_000, "BLE authoritative measurement state after manual reconnect");
    await wait(5_000);
    const finalBle = await backendStatus(ctx);
    result.observations.push(assertNoParserCorruption(initialCap.diagnostics, finalBle.diagnostics, "BLE full acceptance"));
    result.observations.push({
      action: "reconnect",
      firstGeneration,
      newGeneration: reconnected.connection.generation,
      sameBoot: Number(finalBle.device?.bootId) === Number(beforeManualReconnect.device?.bootId),
      snapshot: compactSnapshot(reconnectedFrame),
      diagnostics: finalBle.diagnostics,
      transportEvidence: recentLogs(finalBle, ["Transport", "BLE_RX50", "BLE_FRAG50", "PROTO50"], 30)
    });
    await screenshot(ctx, "HIL_B06_ble_reconnect.png");

    if (result.status === "NOT_RUN") {
      result.status = "PASS";
    }
  } catch (error) {
    if (voltageAttempted && report.voltage.status !== "PASS") {
      report.voltage.status = "FAIL";
      report.voltage.reason = `VOLT/internal-monitor acceptance did not complete: ${errorText(error)}`;
    }
    if (voltageAttempted && report.rail.status === "NOT_RUN") {
      report.rail.status = "FAIL";
      report.rail.errors.push(`Internal rail acceptance did not complete after MODE=VOLT was attempted: ${errorText(error)}`);
    }
    if (report.stability.status === "NOT_RUN" && stabilityAttempted) {
      report.stability.status = "FAIL";
      report.stability.errors.push(
        `${report.stability.observations.length ? "Only part of" : "The first state in"} the required BLE stability matrix completed: ${errorText(error)}`
      );
    }
    result.status = result.observations.length ? "FAIL" : "BLOCKED";
    result.errors.push(errorText(error));
    result.failureEvidence = await collectFailureEvidence(ctx, "ble", error);
    await screenshot(ctx, "HIL_B99_ble_failure.png");
  } finally {
    await disconnectIfConnected(ctx);
  }
}

export async function runBleUnexpectedReconnectStress(ctx, address, cycles, probe = "mode") {
  const observations = [];
  let snapshot = await backendStatus(ctx);
  const sessionGeneration = Number(snapshot.connection?.generation);
  const bootId = Number(snapshot.device?.bootId);
  if (!Number.isInteger(sessionGeneration) || !Number.isInteger(bootId)) {
    throw new Error(`BLE reconnect stress requires session/boot identity: ${JSON.stringify(compactSnapshot(snapshot))}`);
  }
  for (let cycle = 1; cycle <= cycles; cycle += 1) {
    const connectionGeneration = Number(snapshot.connection?.connectionGeneration);
    const expectedState = snapshot;
    const forced = await execFile("/usr/bin/bluetoothctl", ["disconnect", address], { timeout: 15_000 });
    const streaming = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.connection?.mode === "ble" &&
        candidate.connection?.state === "streaming" &&
        Number(candidate.connection?.generation) === sessionGeneration &&
        Number(candidate.connection?.connectionGeneration) > connectionGeneration,
      60_000,
      `BLE automatic reconnect cycle ${cycle}`
    );
    if (Number(streaming.device?.bootId) !== bootId) {
      throw new Error(`BLE link-only cycle ${cycle} changed bootId ${bootId} -> ${streaming.device?.bootId}`);
    }
    const resynchronised = await waitForSnapshot(
      ctx,
      (candidate) => candidate.bootstrap?.state === "SYNCED" && candidate.measurement?.syncState === "synced" && matchesMeasurementState(candidate, expectedState),
      60_000,
      `BLE same-boot state resynchronisation cycle ${cycle}`
    );
    const controlPath = probe === "rows" ? await setRowsWithEvidence(ctx, cycle % 2 === 1 ? 7 : 8) : await setGlobalMode(ctx, cycle % 2 === 1 ? "CAP" : "RES");
    snapshot = await backendStatus(ctx);
    observations.push({
      cycle,
      forcedDisconnect: { stdout: forced.stdout?.trim() || "", stderr: forced.stderr?.trim() || "" },
      oldConnectionGeneration: connectionGeneration,
      newConnectionGeneration: snapshot.connection?.connectionGeneration,
      sameSessionGeneration: Number(snapshot.connection?.generation) === sessionGeneration,
      sameBoot: Number(snapshot.device?.bootId) === bootId,
      resynchronised: compactSnapshot(resynchronised),
      controlPath
    });
  }
  const final = await backendStatus(ctx);
  const counters = final.diagnostics?.transport?.queueCounters || {};
  for (const key of ["controlDrops", "lifecycleDrops", "faultDrops"]) {
    if (numeric(counters[key]) !== 0) {
      throw new Error(`BLE reconnect stress observed ${key}=${counters[key]}`);
    }
  }
  return {
    action: "automaticReconnectStress",
    probe,
    requestedCycles: cycles,
    completedCycles: observations.length,
    sessionGeneration,
    bootId,
    queueCounters: counters,
    cycles: observations
  };
}

export async function runMixedAcceptance(ctx, result) {
  const { config, report } = ctx;
  let mixedCoreComplete = false;
  let mixedStabilityStarted = false;
  let switchingStarted = false;
  let batteryEvaluated = false;
  const switchResults = [];
  try {
    const mixedTransition = await applyRowProfile(ctx, "RVRCCVVR");
    result.observations.push(mixedTransition);
    report.mixed.observations.push(mixedTransition);
    await screenshot(ctx, "HIL_B07_ble_mixed_rvrccvvr.png");
    mixedStabilityStarted = true;
    const mixedStability = await observeSustainedRun(ctx, "BLE mixed RVRCCVVR", config.minimumRunMs, (candidate) => isCompleteFreshMixed(candidate, "RVRCCVVR"));
    result.observations.push(mixedStability);
    report.mixed.observations.push(mixedStability);
    report.stability.observations.push(mixedStability);
    // The long-run gate is independent from the subsequent transaction stress.
    // Preserve completed 120-second evidence if a later profile switch fails.
    report.stability.status = "PASS";

    const secondMixed = await applyRowProfile(ctx, "CRVCRVCR");
    result.observations.push(secondMixed);
    report.mixed.observations.push(secondMixed);
    await screenshot(ctx, "HIL_B08_ble_mixed_crvcrvcr.png");
    mixedCoreComplete = true;
    report.mixed.status = "PASS";

    switchingStarted = true;
    for (let cycle = 1; cycle <= config.switchingCycles; cycle += 1) {
      for (const mode of ["CAP", "RES", "CAP", "VOLT", "CAP"]) {
        switchResults.push({ cycle, ...(await setGlobalMode(ctx, mode)) });
      }
      // The required global sequence ends at CAP. Move to RES so the first
      // CCCCCCCC profile is a real GUI Apply, not an unchanged disabled draft.
      switchResults.push({ cycle, precondition: "rowProfileStress", ...(await setGlobalMode(ctx, "RES")) });
      for (const profile of ["CCCCCCCC", "RVRCCVVR", "VVVVVVVV", "CRVCRVCR", "RRRRRRRR"]) {
        switchResults.push({ cycle, ...(await applyRowProfile(ctx, profile)) });
      }
    }
    report.switching.status = "PASS";
    report.switching.observations = switchResults;
    result.observations.push({ action: "switchingStress", cycles: config.switchingCycles, transactions: switchResults.length });
    await evaluateBatteryLastGood(ctx);
    batteryEvaluated = true;
  } catch (error) {
    if (mixedStabilityStarted && report.stability.status !== "PASS") {
      report.stability.status = "FAIL";
      report.stability.errors.push(errorText(error));
    }
    if (!mixedCoreComplete) {
      report.mixed.status = report.mixed.observations.length ? "FAIL" : "BLOCKED";
      report.mixed.errors.push(errorText(error));
    }
    if (switchingStarted) {
      report.switching.status = "FAIL";
      report.switching.observations = switchResults;
      report.switching.errors.push(errorText(error));
    }
    if (!batteryEvaluated && report.battery.status === "NOT_RUN") {
      report.battery.errors.push("Battery last-good acceptance was not reached because an earlier mixed/switching gate failed.");
    }
    throw error;
  }
}

export async function runWifiSmoke(ctx) {
  const { page, report } = ctx;
  const result = report.wifi;
  try {
    await clickTransport(ctx, "Wi-Fi UDP");
    await page.getByRole("button", { name: "Discover", exact: true }).click();
    await poll(async () => {
      const label = await page.getByRole("button", { name: /Discover/ }).textContent();
      return !label?.includes("Discovering");
    }, 20_000, "Wi-Fi GUI discovery");
    const snapshot = await backendStatus(ctx);
    const devices = snapshot.discovery.wifiResults || [];
    result.observations.push({ action: "discover", state: snapshot.discovery.wifiState, devices });
    await screenshot(ctx, "HIL_W01_wifi_discovery.png");
    if (!devices.some((device) => device.confirmed)) {
      result.status = "BLOCKED";
      result.errors.push("GUI Wi-Fi discovery found no confirmed SensorArray AP/UDP control endpoint; no unconfirmed fallback was counted as hardware PASS.");
      return;
    }
    result.status = "PASS";
  } catch (error) {
    result.status = "BLOCKED";
    result.errors.push(errorText(error));
    await screenshot(ctx, "HIL_W99_wifi_failure.png");
  }
}
