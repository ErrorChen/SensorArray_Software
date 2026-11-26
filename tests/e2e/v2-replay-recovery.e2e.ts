import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { _electron as electron, expect, test, type ElectronApplication, type Page } from "@playwright/test";

import {
  backendStatus,
  openApp,
  saveScreenshot,
  startReplay,
  usableActiveCells,
  waitForStatus,
  watchFatalErrors
} from "./e2eHelpers";

const e2eDirectory = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(e2eDirectory, "..", "..");
const fixtureRoot = path.join(repoRoot, "tests", "fixtures", "config_identity");
const screenshotRoot = path.join(repoRoot, "validation_artifacts", "gui");
const userDataRoot = path.join(repoRoot, "validation_artifacts", "electron-user-data");

let electronApp: ElectronApplication | null = null;
let page: Page;
let backendUrl = "";
let electronUserDataDir = "";
let replayTempDir = "";

test.beforeEach(async () => {
  mkdirSync(screenshotRoot, { recursive: true });
  mkdirSync(userDataRoot, { recursive: true });
  replayTempDir = mkdtempSync(path.join(userDataRoot, "v2-replay-"));
  electronUserDataDir = mkdtempSync(path.join(userDataRoot, "v2-case-"));

  const environment: Record<string, string> = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (typeof value === "string") {
      environment[key] = value;
    }
  }
  delete environment.SENSORARRAY_FRONTEND_URL;
  delete environment.ELECTRON_RUN_AS_NODE;
  const platformArgs: string[] = [];
  if (process.platform === "linux" && !environment.DISPLAY && environment.WAYLAND_DISPLAY) {
    environment.ELECTRON_OZONE_PLATFORM_HINT = environment.ELECTRON_OZONE_PLATFORM_HINT || "auto";
    platformArgs.push("--ozone-platform=wayland");
  }
  electronApp = await electron.launch({
    args: [...platformArgs, `--user-data-dir=${electronUserDataDir}`, path.join(repoRoot, "dist-electron", "main.js")],
    cwd: repoRoot,
    env: environment
  });
  page = await electronApp.firstWindow();
  await expect(page.getByTestId("measurement-mode-control")).toBeVisible({ timeout: 30_000 });
  const bridgeBackendUrl = await page.evaluate(async () => {
    const desktopWindow = globalThis as typeof globalThis & {
      sensorarrayDesktop?: { getBackendUrl?: () => Promise<string> };
    };
    return desktopWindow.sensorarrayDesktop?.getBackendUrl?.();
  });
  expect(bridgeBackendUrl).toMatch(/^http:\/\/127\.0\.0\.1:8(?:8\d\d|9[0-8]\d)$/);
  backendUrl = String(bridgeBackendUrl);
});

test.afterEach(async () => {
  if (electronApp) {
    await electronApp.close();
    electronApp = null;
  }
  backendUrl = "";
  for (const dir of [electronUserDataDir, replayTempDir]) {
    if (dir && path.dirname(dir) === userDataRoot) {
      rmSync(dir, { recursive: true, force: true });
    }
  }
});

test("replays golden v2 CONFIG+CAP and VOLT fixtures through Electron GUI cleanly", async () => {
  const fatalErrors = watchFatalErrors(page);
  await openApp(page);

  const protoLine =
    "PROTO,version=2,wires=ascii,ctrlMax=512,dataMax=2304,channels=CTRL/DATA/LOG/LIFECYCLE," +
    "caps=config_identity_v1/config_query_v1/session64/usb_cdc_data_v1";
  const capConfig = readFileSync(path.join(fixtureRoot, "cap_8.config"), "utf-8").trim();
  const capFrame = readFileSync(path.join(fixtureRoot, "cap_8.frame"), "utf-8").trim();
  const capReplay = path.join(replayTempDir, "v2_cap.txt");
  writeFileSync(capReplay, `${protoLine}\n${capConfig}\n${capFrame}\n`, "utf-8");

  await startReplay(page, backendUrl, capReplay);
  await waitForStatus(
    page,
    backendUrl,
    (s) => s.frame.valid && s.frame.seq === 9198 && s.matrix.mode === "CAP" && s.configAuthority?.revision === 8
  );
  const capStatus = await backendStatus(page, backendUrl);
  expect(capStatus.configAuthority?.known).toBe(true);
  expect(capStatus.frame.firmwareSession).toBe("AABBCCDDEE112233");
  await expect(page.getByTestId("measurement-applied-mode")).toHaveText("CAP");
  await expect(page.locator(".statusBar")).toContainText("rev 8");
  await expect(page.locator(".statusBar")).toContainText("boot 7");
  await saveScreenshot(page, screenshotRoot, "v2-replay-cap.png");

  const voltConfig = readFileSync(path.join(fixtureRoot, "volt_8.config"), "utf-8").trim();
  const voltFrame = readFileSync(path.join(fixtureRoot, "volt_8.frame"), "utf-8").trim();
  const voltReplay = path.join(replayTempDir, "v2_volt.txt");
  writeFileSync(
    voltReplay,
    `${protoLine}\nBOOT,bootId=7,boot=1,reset=poweron\nARL,rv=1,rs=ok,fresh=1,age=0,avdd=2500000,avss=-2500000,span=5000000,src=internal_monitor\n${voltConfig}\n${voltFrame}\n`,
    "utf-8"
  );

  await startReplay(page, backendUrl, voltReplay);
  await waitForStatus(page, backendUrl, (s) => s.frame.valid && s.matrix.mode === "VOLT");
  const initialVolt = await backendStatus(page, backendUrl);
  // Golden volt_8.frame carries rail=0, so vss_relative must not invent derived voltage
  expect(initialVolt.voltage?.derivedValid).toBe(false);
  expect(usableActiveCells(initialVolt)).toBe(0);

  const groundRes = await page.request.post(`${backendUrl}/api/settings/display`, {
    data: { voltageReference: "ground" }
  });
  expect(groundRes.ok(), await groundRes.text()).toBeTruthy();
  await waitForStatus(page, backendUrl, (s) => s.frame.valid && s.matrix.mode === "VOLT" && usableActiveCells(s) === 64);
  await expect(page.getByTestId("measurement-applied-mode")).toHaveText("VOLT");
  await saveScreenshot(page, screenshotRoot, "v2-replay-volt.png");

  expect(fatalErrors).toEqual([]);
});
