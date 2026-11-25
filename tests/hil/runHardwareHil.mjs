import { mkdirSync, writeFileSync } from "node:fs";
import path from "node:path";
import process from "node:process";

import { _electron as electron } from "@playwright/test";

import { errorText, safeStatus } from "./hilClient.mjs";
import { createHilReport, hasFailingStatus, openGui, parseHilConfig } from "./hilConfig.mjs";
import { compactSnapshot } from "./hilSnapshots.mjs";
import { runGuiStressAcceptance, runSerialLifecycleAcceptance } from "./phases/lifecycleStressPhases.mjs";
import { runSerialAcceptance, runSerialSwitchingAcceptance, runSerialWireProbe } from "./phases/serialPhases.mjs";
import { runBleAcceptance, runWifiSmoke } from "./phases/wirelessPhases.mjs";

const config = parseHilConfig();
mkdirSync(config.artifactRoot, { recursive: true });
const report = createHilReport(config);

const environment = {};
for (const [key, value] of Object.entries(process.env)) {
  if (typeof value === "string") {
    environment[key] = value;
  }
}
delete environment.ELECTRON_RUN_AS_NODE;
delete environment.SENSORARRAY_FRONTEND_URL;
const platformArgs = [];
if (process.platform === "linux" && !environment.DISPLAY && environment.WAYLAND_DISPLAY) {
  environment.ELECTRON_OZONE_PLATFORM_HINT = environment.ELECTRON_OZONE_PLATFORM_HINT || "auto";
  platformArgs.push("--ozone-platform=wayland");
}

const electronApp = await electron.launch({
  args: [...platformArgs, path.join(config.repoRoot, "dist-electron", "main.js")],
  cwd: config.repoRoot,
  env: environment
});
const page = await electronApp.firstWindow();
const ctx = { config, report, electronApp, page, backendUrl: "" };

page.on("console", (message) => {
  if (message.type() === "error") {
    report.electron.consoleErrors.push(message.text());
  }
});
page.on("pageerror", (error) => report.electron.pageErrors.push(error.message));

try {
  await openGui(ctx);
  const { requestedPhase } = config;
  if (requestedPhase === "serial-wire") {
    await runSerialWireProbe(ctx);
  } else if (["all", "serial"].includes(requestedPhase)) {
    await runSerialAcceptance(ctx);
  } else if (requestedPhase === "lifecycle") {
    await runSerialLifecycleAcceptance(ctx);
  } else if (requestedPhase === "gui-stress") {
    await runGuiStressAcceptance(ctx);
  } else if (requestedPhase === "serial-switching") {
    await runSerialSwitchingAcceptance(ctx);
  }
  if (["all", "ble", "ble-reconnect", "mixed"].includes(requestedPhase)) {
    await runBleAcceptance(ctx);
  }
  if (["all", "wifi"].includes(requestedPhase)) {
    await runWifiSmoke(ctx);
  }
} catch (error) {
  report.fatalError = errorText(error);
} finally {
  report.finishedAt = new Date().toISOString();
  const finalStatus = await safeStatus(ctx);
  if (finalStatus) {
    report.finalSnapshot = compactSnapshot(finalStatus);
  }
  const reportName = config.requestedPhase === "all" ? "hardware_gui_hil.json" : `hardware_gui_hil_${config.requestedPhase}.json`;
  writeFileSync(path.join(config.artifactRoot, reportName), JSON.stringify(report, null, 2), "utf8");
  await electronApp.close();
}

if (hasFailingStatus(report)) {
  process.exitCode = 1;
}
