import { writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { isCompleteFreshCap } from "./hilSnapshots.mjs";

const defaultArtifactRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "..",
  "..",
  "validation_artifacts",
  "hardware"
);

function resolveArtifactRoot(ctx) {
  return ctx?.config?.artifactRoot || defaultArtifactRoot;
}

export async function backendStatus(ctx) {
  const response = await ctx.page.request.get(`${ctx.backendUrl}/api/status`);
  if (!response.ok()) {
    throw new Error(`GET /api/status failed: ${response.status()} ${await response.text()}`);
  }
  return response.json();
}

export async function safeStatus(ctx) {
  try {
    return await backendStatus(ctx);
  } catch {
    return null;
  }
}

export async function waitForSnapshot(ctx, predicate, timeoutMs, label) {
  let last;
  await poll(async () => {
    last = await backendStatus(ctx);
    return predicate(last);
  }, timeoutMs, label);
  return last;
}

export async function poll(action, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  let lastError;
  while (Date.now() < deadline) {
    try {
      if (await action()) {
        return;
      }
    } catch (error) {
      lastError = error;
    }
    await wait(200);
  }
  throw new Error(`Timed out waiting for ${label}${lastError ? `: ${errorText(lastError)}` : ""}`);
}

export function wait(milliseconds) {
  return new Promise((resolve) => setTimeout(resolve, Math.max(0, milliseconds)));
}

export async function screenshot(ctx, name) {
  try {
    await ctx.page.screenshot({ path: path.join(resolveArtifactRoot(ctx), name) });
  } catch {
    // Evidence collection should not hide the primary hardware failure.
  }
}

export async function exportDiagnosticSession(ctx, name) {
  try {
    const response = await ctx.page.request.get(`${ctx.backendUrl}/api/export/session?format=zip`);
    if (!response.ok()) {
      return { ok: false, error: `${response.status()} ${await response.text()}` };
    }
    const outputPath = path.join(resolveArtifactRoot(ctx), name);
    writeFileSync(outputPath, await response.body());
    return { ok: true, path: outputPath };
  } catch (error) {
    return { ok: false, error: errorText(error) };
  }
}

export async function rendererMemorySample(ctx) {
  try {
    return await ctx.electronApp.evaluate(async ({ app, BrowserWindow }) => {
      const rendererPid = BrowserWindow.getAllWindows()[0]?.webContents.getOSProcessId();
      if (!rendererPid) {
        return null;
      }
      return app.getAppMetrics().find((metric) => metric.pid === rendererPid)?.memory ?? null;
    });
  } catch {
    return null;
  }
}

export async function minimizeAndRestoreWindow(ctx) {
  await ctx.electronApp.evaluate(async ({ BrowserWindow }) => {
    BrowserWindow.getAllWindows()[0]?.minimize();
  });
  await wait(20);
  await ctx.electronApp.evaluate(async ({ BrowserWindow }) => {
    const window = BrowserWindow.getAllWindows()[0];
    window?.restore();
    window?.show();
  });
  await wait(20);
}

export async function presentationDiagnostics(ctx) {
  await ctx.page.getByRole("tab", { name: "Advanced" }).click();
  const group = ctx.page.locator(".advancedPanel .controlGroup").filter({
    has: ctx.page.locator(".panelHeader.small", { hasText: "Presentation Diagnostics" })
  });
  const text = ((await group.textContent()) || "").replace(/\s+/g, " ").trim();
  const match = text.match(/charts (\d+) · resize observers (\d+).*WebSocket client\/server (\d+)\/(\d+)/);
  if (!match) {
    throw new Error(`Could not parse presentation diagnostics: ${text}`);
  }
  return { text, counts: match.slice(1).join("/") };
}

export async function disconnectIfConnected(ctx) {
  try {
    const snapshot = await backendStatus(ctx);
    if (["connected", "streaming", "connecting", "reconnecting"].includes(snapshot.connection.state)) {
      const disconnect = ctx.page.getByRole("button", { name: "Disconnect", exact: true });
      if (await disconnect.count()) {
        await disconnect.click({ timeout: 5_000 });
      } else {
        await ctx.page.request.post(`${ctx.backendUrl}/api/transport/disconnect`, { data: {} });
      }
      await waitForSnapshot(ctx, (candidate) => candidate.connection.state === "disconnected", 15_000, "disconnect cleanup");
    }
  } catch {
    // Best-effort cleanup. The concrete failure was already captured above.
  }
}

export async function restoreCapIfPossible(ctx) {
  try {
    const snapshot = await backendStatus(ctx);
    if (
      !["connected", "streaming"].includes(snapshot.connection.state) ||
      (snapshot.measurement.appliedMode === "CAP" && snapshot.matrix.quantity === "capacitance")
    ) {
      return;
    }
    const button = ctx.page.getByTestId("measurement-mode-control").getByRole("button", { name: "CAP", exact: true });
    if (await button.isEnabled()) {
      await button.click();
      await waitForSnapshot(ctx, isCompleteFreshCap, 30_000, "best-effort CAP restore");
    }
  } catch {
    // The primary HIL error and final snapshot retain the failure evidence.
  }
}

export function cssEscape(value) {
  return value.replaceAll("\\", "\\\\").replaceAll('"', '\\"');
}

export function numeric(value) {
  const number = Number(value);
  return Number.isFinite(number) ? number : 0;
}

export function errorText(error) {
  return error instanceof Error ? `${error.name}: ${error.message}` : String(error);
}
