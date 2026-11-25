import path from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";

import { poll, screenshot } from "./hilClient.mjs";

export const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
export const artifactRoot = path.join(repoRoot, "validation_artifacts", "hardware");

const SUPPORTED_PHASES = new Set([
  "all",
  "serial",
  "serial-wire",
  "serial-switching",
  "lifecycle",
  "gui-stress",
  "ble",
  "ble-reconnect",
  "mixed",
  "wifi"
]);

export function parseHilConfig(argv = process.argv, env = process.env) {
  const serialPort = env.SENSORARRAY_HIL_SERIAL_PORT || "COM12";
  const minimumRunMs = Number(env.SENSORARRAY_HIL_RUN_MS || 120_000);
  const enduranceRunMs = Number(env.SENSORARRAY_HIL_ENDURANCE_MS || 450_000);
  const wireProbeMs = Number(env.SENSORARRAY_HIL_WIRE_PROBE_MS || 120_000);
  const switchingCycles = Number(env.SENSORARRAY_HIL_SWITCH_CYCLES || 10);
  if (!Number.isFinite(minimumRunMs) || minimumRunMs < 120_000) {
    throw new Error(`Hardware stability evidence requires at least 120000 ms, got ${minimumRunMs}`);
  }
  if (!Number.isFinite(enduranceRunMs) || enduranceRunMs < 450_000) {
    throw new Error(`Hardware endurance evidence requires at least 450000 ms (7.5 min), got ${enduranceRunMs}`);
  }
  if (!Number.isFinite(wireProbeMs) || wireProbeMs < 60_000) {
    throw new Error(`Hardware wire diagnostic requires at least 60000 ms, got ${wireProbeMs}`);
  }
  if (!Number.isInteger(switchingCycles) || switchingCycles < 10) {
    throw new Error(`Hardware switching evidence requires at least 10 cycles, got ${switchingCycles}`);
  }
  const requestedPhase = argv.find((argument) => argument.startsWith("--phase="))?.slice("--phase=".length) || "all";
  if (!SUPPORTED_PHASES.has(requestedPhase)) {
    throw new Error(`Unsupported hardware HIL phase: ${requestedPhase}`);
  }
  return {
    serialPort,
    minimumRunMs,
    enduranceRunMs,
    wireProbeMs,
    switchingCycles,
    requestedPhase,
    repoRoot,
    artifactRoot
  };
}

export function createHilReport(config) {
  return {
    schemaVersion: 1,
    startedAt: new Date().toISOString(),
    application: "Electron desktop + Python sidecar",
    firmwareValidationBaseline: "8045e9e9ec9599533c52c15dfcb6002f79fd15f1",
    firmwareIdentityCaveat: "BUILD? reports build metadata, not a cryptographic Git SHA; exact identity comes from the verified flash checkout/process.",
    renderer: "local built renderer (no browser/Vite URL)",
    serialPort: config.serialPort,
    minimumRunMs: config.minimumRunMs,
    enduranceRunMs: config.enduranceRunMs,
    wireProbeMs: config.wireProbeMs,
    switchingCycles: config.switchingCycles,
    requestedPhase: config.requestedPhase,
    headedElectron: true,
    voltage: {
      status: "NOT_RUN",
      reason: "Firmware internal rail telemetry is authoritative; the production GUI has no AVDD/AVSS input dependency."
    },
    rail: { status: "NOT_RUN", observations: [], errors: [] },
    battery: { status: "NOT_RUN", observations: [], errors: [] },
    stability: { status: "NOT_RUN", observations: [], errors: [] },
    switching: { status: "NOT_RUN", observations: [], errors: [] },
    resistanceFixture: { status: "NOT_RUN", observations: [], errors: [] },
    mixed: { status: "NOT_RUN", observations: [], errors: [] },
    recording: { status: "NOT_RUN", observations: [], errors: [] },
    deviceLifecycle: { status: "NOT_RUN", observations: [], errors: [] },
    fdcIsolation: { status: "NOT_RUN", observations: [], errors: [] },
    guiStress: { status: "NOT_RUN", observations: [], errors: [] },
    serial: { status: "NOT_RUN", observations: [], errors: [] },
    ble: { status: "NOT_RUN", observations: [], errors: [] },
    wifi: { status: "NOT_RUN", observations: [], errors: [] },
    electron: { preloadBridgePresent: false, backendUrl: "", consoleErrors: [], pageErrors: [] }
  };
}

export function hasFailingStatus(report) {
  return Boolean(
    report.fatalError ||
      report.serial.status === "FAIL" ||
      report.ble.status === "FAIL" ||
      report.deviceLifecycle.status === "FAIL" ||
      report.fdcIsolation.status === "FAIL" ||
      report.guiStress.status === "FAIL" ||
      report.switching.status === "FAIL" ||
      report.resistanceFixture.status === "FAIL"
  );
}

export async function openGui(ctx) {
  const { page, report } = ctx;
  await page.getByTestId("measurement-mode-control").waitFor({ state: "visible", timeout: 30_000 });
  const rendererUrl = page.url();
  report.electron.rendererUrl = rendererUrl;
  if (!rendererUrl.startsWith("file:")) {
    throw new Error(`Hardware HIL requires Electron's local built renderer, got ${rendererUrl}`);
  }
  const bridge = await page.evaluate(async () => {
    const desktopBridge = globalThis.sensorarrayDesktop;
    return {
      present: Boolean(desktopBridge),
      backendUrl: await desktopBridge?.getBackendUrl?.(),
      runtimeDirectory: await desktopBridge?.getRuntimeDirectory?.()
    };
  });
  if (!bridge.present || typeof bridge.backendUrl !== "string" || !/^http:\/\/127\.0\.0\.1:\d+$/.test(bridge.backendUrl)) {
    throw new Error(`Electron preload/backend bridge is unavailable: ${JSON.stringify(bridge)}`);
  }
  ctx.backendUrl = bridge.backendUrl;
  report.backendUrl = bridge.backendUrl;
  report.electron.preloadBridgePresent = true;
  report.electron.backendUrl = bridge.backendUrl;
  report.electron.runtimeDirectory = bridge.runtimeDirectory || "";
  const health = await page.request.get(`${ctx.backendUrl}/health`);
  if (!health.ok()) {
    throw new Error(`Backend health failed: ${health.status()} ${await health.text()}`);
  }
  await page.locator(".socketState").waitFor({ state: "visible", timeout: 20_000 });
  await poll(async () => (await page.locator(".socketState").textContent())?.trim() === "connected", 20_000, "WebSocket connected");
  await page.getByRole("tab", { name: "Setup" }).click();
  await screenshot(ctx, "HIL_00_gui_boot.png");
}
