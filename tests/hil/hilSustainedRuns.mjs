import { assertNoParserCorruption, assertNoUnexplainedSequenceLoss, causalPerformanceWindow } from "./hilAssertions.mjs";
import { backendStatus, errorText, numeric, rendererMemorySample, screenshot, wait, waitForSnapshot } from "./hilClient.mjs";
import { sendCausalPerformanceSnapshot, sendGuiCommandWithSnapshot } from "./hilGuiActions.mjs";
import {
  activeCellsFresh,
  activeCellsValid,
  compactSnapshot,
  compactStallEvidence,
  isCompleteFreshCap,
  isCompleteFreshCapAnyRows,
  isCurrentAuthoritativeFrame,
  logsSince
} from "./hilSnapshots.mjs";

export async function observeSustainedRun(ctx, label, durationMs, predicate) {
  // PERF is cumulative. A snapshot on each side lets the backend reconcile
  // non-fresh frames in the unfinished SF50 window before judging sequence
  // integrity.
  const performanceStart = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
  const performanceBefore = performanceStart.response;
  const startedAt = new Date().toISOString();
  const started = Date.now();
  const first = performanceStart.snapshot;
  const revisions = new Set([first.frame.revision]);
  const sequences = new Set([first.frame.seq]);
  let minimumValid = activeCellsValid(first);
  let minimumFresh = activeCellsFresh(first);
  let last = first;
  let lastProgressRevision = Number(first.frame?.revision);
  let lastProgressAt = Date.now();
  const memorySamples = [await rendererMemorySample(ctx)];
  while (Date.now() - started < durationMs) {
    await wait(Math.min(1_000, durationMs - (Date.now() - started)));
    last = await backendStatus(ctx);
    if (!predicate(last)) {
      throw new Error(`${label} violated sustained-run predicate at ${new Date().toISOString()}: ${JSON.stringify(compactSnapshot(last))}`);
    }
    const fatalLogs = logsSince(last, started, ["MFAULT", "APP_FATAL", "ADSFAULT"]);
    if (fatalLogs.length) {
      throw new Error(`${label} observed a firmware runtime fault: ${JSON.stringify(fatalLogs.at(-1))}`);
    }
    const currentRevision = Number(last.frame?.revision);
    if (Number.isFinite(currentRevision) && currentRevision > lastProgressRevision) {
      lastProgressRevision = currentRevision;
      lastProgressAt = Date.now();
    } else if (Date.now() - lastProgressAt > 10_000) {
      throw new Error(
        `${label} frame stream stalled for more than 10 seconds at revision ${lastProgressRevision}: ${JSON.stringify(compactStallEvidence(last))}`
      );
    }
    revisions.add(last.frame.revision);
    sequences.add(last.frame.seq);
    minimumValid = Math.min(minimumValid, activeCellsValid(last));
    minimumFresh = Math.min(minimumFresh, activeCellsFresh(last));
    memorySamples.push(await rendererMemorySample(ctx));
  }
  const performanceEnd = await sendCausalPerformanceSnapshot(ctx, label);
  const performanceAfter = performanceEnd.response;
  last = performanceEnd.snapshot;
  if (last.frame.revision <= first.frame.revision || sequences.size < 2) {
    throw new Error(`${label} did not continuously update frames`);
  }
  const parserEvidence = assertNoParserCorruption(first.diagnostics, last.diagnostics, label);
  const sequenceEvidence = assertNoUnexplainedSequenceLoss(first.diagnostics, last.diagnostics, label);
  const validMemory = memorySamples.filter(
    (sample) => sample !== null && Number.isFinite(Number(sample.workingSetSize))
  );
  if (validMemory.length < 2) {
    throw new Error(`${label} could not obtain two renderer working-set samples`);
  }
  const memoryEvidence = validMemory.length
    ? {
        startWorkingSetKb: validMemory[0].workingSetSize,
        endWorkingSetKb: validMemory.at(-1).workingSetSize,
        maximumWorkingSetKb: Math.max(...validMemory.map((sample) => sample.workingSetSize)),
        growthKb: validMemory.at(-1).workingSetSize - validMemory[0].workingSetSize,
        samples: validMemory.length
      }
    : { unavailable: true };
  // A 256 MiB increase over one two-minute window is conservative enough to
  // tolerate ECharts/V8 warm-up while still detecting obvious runaway churn.
  if (!("unavailable" in memoryEvidence) && memoryEvidence.growthKb > 256 * 1024) {
    throw new Error(`${label} renderer working-set growth was unbounded: ${JSON.stringify(memoryEvidence)}`);
  }
  return {
    action: "sustainedRun",
    label,
    startedAt,
    finishedAt: new Date().toISOString(),
    elapsedMs: Date.now() - started,
    startRevision: first.frame.revision,
    endRevision: last.frame.revision,
    startSeq: first.frame.seq,
    endSeq: last.frame.seq,
    observedRevisionCount: revisions.size,
    observedSequenceCount: sequences.size,
    minimumValid,
    minimumFresh,
    firmwarePerformance: { before: performanceBefore, after: performanceAfter },
    causalWindow: causalPerformanceWindow(performanceBefore, performanceEnd, label),
    memoryEvidence,
    parserEvidence,
    sequenceEvidence,
    startDiagnostics: first.diagnostics,
    endDiagnostics: last.diagnostics
  };
}

export async function observeSparseDebugRun(ctx, durationMs) {
  const performanceStart = await sendGuiCommandWithSnapshot(ctx, "PERF?", "PERF");
  const performanceBefore = performanceStart.response;
  const startedAt = new Date().toISOString();
  const started = Date.now();
  const first = performanceStart.snapshot;
  const firstPackets = numeric(first.diagnostics?.transportPackets);
  const firstParserFrames = numeric(first.diagnostics?.parserFrames);
  const revisions = new Set();
  const sequences = new Set();
  let last = first;
  let maximumCaptureFps = numeric(first.rates?.captureFps);
  let authoritativeFrames = 0;
  let lastProgressRevision = Number(first.frame?.revision);
  let lastProgressAt = Date.now();

  while (Date.now() - started < durationMs) {
    await wait(Math.min(1_000, durationMs - (Date.now() - started)));
    last = await backendStatus(ctx);
    if (
      !["connected", "streaming"].includes(last.connection?.state) ||
      last.connection?.mode !== "serial" ||
      last.measurement?.appliedMode !== "CAP" ||
      last.usbStream?.mode !== "DEBUG" ||
      Number(last.usbStream?.dataEvery) <= 1
    ) {
      throw new Error(`serial CAP DEBUG lifecycle/configuration changed: ${JSON.stringify(compactSnapshot(last))}`);
    }
    const fatalLogs = logsSince(last, started, ["MFAULT", "APP_FATAL"]);
    if (fatalLogs.length) {
      throw new Error(`serial CAP DEBUG observed a firmware runtime fault: ${JSON.stringify(fatalLogs.at(-1))}`);
    }
    const currentRevision = Number(last.frame?.revision);
    if (Number.isFinite(currentRevision) && currentRevision > lastProgressRevision) {
      lastProgressRevision = currentRevision;
      lastProgressAt = Date.now();
    } else if (Date.now() - lastProgressAt > 15_000) {
      throw new Error(`serial CAP DEBUG frame stream stalled at revision ${lastProgressRevision}`);
    }
    maximumCaptureFps = Math.max(maximumCaptureFps, numeric(last.rates?.captureFps));
    if (last.frame?.seq !== null && last.frame?.seq !== undefined && isCurrentAuthoritativeFrame(last)) {
      if (!isCompleteFreshCapAnyRows(last)) {
        throw new Error(`serial CAP DEBUG emitted a non-authoritative/incomplete measurement: ${JSON.stringify(compactSnapshot(last))}`);
      }
      authoritativeFrames += 1;
      revisions.add(last.frame.revision);
      sequences.add(last.frame.seq);
    }
  }

  const performanceEnd = await sendCausalPerformanceSnapshot(ctx, "serial CAP DEBUG");
  const performanceAfter = performanceEnd.response;
  last = performanceEnd.snapshot;
  const packetDelta = numeric(last.diagnostics?.transportPackets) - firstPackets;
  const parserFrameDelta = numeric(last.diagnostics?.parserFrames) - firstParserFrames;
  if (packetDelta <= 0 || maximumCaptureFps <= 0 || revisions.size < 2) {
    throw new Error(
      `serial CAP DEBUG produced no continuous transport/capture evidence: packets=${packetDelta}, captureFps=${maximumCaptureFps}, revisions=${revisions.size}`
    );
  }
  const parserEvidence = assertNoParserCorruption(first.diagnostics, last.diagnostics, "serial CAP DEBUG");
  const sequenceEvidence = assertNoUnexplainedSequenceLoss(first.diagnostics, last.diagnostics, "serial CAP DEBUG");
  return {
    action: "sparseDebugRun",
    label: "serial CAP DEBUG",
    startedAt,
    finishedAt: new Date().toISOString(),
    elapsedMs: Date.now() - started,
    configuredDataEvery: first.usbStream?.dataEvery,
    configuredDiagEvery: first.usbStream?.diagEvery,
    transportPacketDelta: packetDelta,
    parserFrameDelta,
    maximumCaptureFps,
    authoritativeSamples: authoritativeFrames,
    observedRevisionCount: revisions.size,
    observedSequenceCount: sequences.size,
    firmwarePerformance: { before: performanceBefore, after: performanceAfter },
    causalWindow: causalPerformanceWindow(performanceBefore, performanceEnd, "serial CAP DEBUG"),
    parserEvidence,
    sequenceEvidence,
    startDiagnostics: first.diagnostics,
    endDiagnostics: last.diagnostics
  };
}

export async function runFullRateRecording(ctx) {
  const startResponse = await ctx.page.request.post(`${ctx.backendUrl}/api/recording/start`, {
    data: { directory: ctx.config.artifactRoot, allowReducedStream: false }
  });
  if (!startResponse.ok()) {
    throw new Error(`FULL recording start failed: ${startResponse.status()} ${await startResponse.text()}`);
  }
  const started = await startResponse.json();
  let run;
  let stopPayload;
  try {
    run = await observeSustainedRun(ctx, "serial CAP FULL recording/endurance", ctx.config.enduranceRunMs, isCompleteFreshCap);
  } finally {
    const stopResponse = await ctx.page.request.post(`${ctx.backendUrl}/api/recording/stop`, { data: {} });
    if (!stopResponse.ok()) {
      throw new Error(`FULL recording stop failed: ${stopResponse.status()} ${await stopResponse.text()}`);
    }
    stopPayload = await stopResponse.json();
  }
  const recording = stopPayload?.recording || {};
  if (
    numeric(recording.receivedFrames) <= 0 ||
    numeric(recording.writtenFrames) !== numeric(recording.receivedFrames) ||
    numeric(recording.droppedFrames) !== 0
  ) {
    throw new Error(`FULL recorder was not lossless: ${JSON.stringify(recording)}`);
  }
  if (numeric(run?.sequenceEvidence?.intentionalDelta) !== 0) {
    throw new Error(`FULL stream was incorrectly classified as intentional DEBUG decimation: ${JSON.stringify(run?.sequenceEvidence)}`);
  }
  return { action: "fullRateRecording", started: started.recording, finished: recording, sustainedRun: run };
}

export async function evaluateBatteryLastGood(ctx) {
  const { report, page } = ctx;
  let snapshot;
  try {
    snapshot = await waitForSnapshot(
      ctx,
      (candidate) =>
        candidate.battery?.latestAttempt?.valid === true &&
        candidate.battery?.latestAttempt?.fresh === true &&
        typeof candidate.battery?.lastGood?.batteryMv === "number",
      30_000,
      "BLE first valid battery last-good"
    );
  } catch (error) {
    report.battery.status = "BLOCKED";
    report.battery.errors.push(`No valid battery telemetry observed: ${errorText(error)}`);
    return;
  }
  const firstMv = snapshot.battery.lastGood.batteryMv;
  report.battery.observations.push({ action: "firstValid", battery: snapshot.battery });
  try {
    const invalid = await waitForSnapshot(
      ctx,
      (candidate) => candidate.battery?.latestAttempt?.valid === false,
      30_000,
      "BLE invalid/stale battery attempt"
    );
    if (invalid.battery?.lastGood?.batteryMv !== firstMv) {
      throw new Error(`Battery last-good changed after invalid attempt: ${firstMv} -> ${invalid.battery?.lastGood?.batteryMv}`);
    }
    const statusText = (await page.locator(".statusItems").textContent()) || "";
    if (!statusText.includes((firstMv / 1000).toFixed(3)) || !statusText.includes("last known")) {
      throw new Error(`StatusBar did not retain last-good battery: ${statusText}`);
    }
    report.battery.status = "PASS";
    report.battery.observations.push({ action: "invalidSticky", battery: invalid.battery, statusText });
    await screenshot(ctx, "HIL_B09_battery_stale.png");
  } catch (error) {
    report.battery.status = "BLOCKED";
    report.battery.errors.push(`Valid battery observed, but no later invalid attempt arrived in the bounded run: ${errorText(error)}`);
  }
}
