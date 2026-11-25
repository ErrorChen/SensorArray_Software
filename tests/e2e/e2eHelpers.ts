import path from "node:path";

import { expect, type ElectronApplication, type Page } from "@playwright/test";

import type { BackendSnapshotPayload } from "../../frontend/api/types";

export async function openApp(page: Page): Promise<void> {
  expect(page.url()).toMatch(/^file:\/\/\/.+\/dist\/index\.html\?backendUrl=/);
  await expect(page.getByTestId("measurement-mode-control")).toBeVisible();
  await expect(page.locator(".socketState")).toHaveText("connected");
}

export async function hasOuterPageOverflow(page: Page): Promise<boolean> {
  return page.evaluate(
    () =>
      document.documentElement.scrollHeight > window.innerHeight + 1 ||
      document.documentElement.scrollWidth > window.innerWidth + 1 ||
      document.body.scrollHeight > window.innerHeight + 1 ||
      document.body.scrollWidth > window.innerWidth + 1
  );
}

export async function resizeElectronWindow(
  electronApp: ElectronApplication | null,
  width: number,
  height: number
): Promise<void> {
  if (!electronApp) {
    throw new Error("Electron application is not running");
  }
  await electronApp.evaluate(
    ({ BrowserWindow }, requestedSize) => {
      const window = BrowserWindow.getAllWindows()[0];
      if (!window) {
        throw new Error("Electron BrowserWindow is unavailable");
      }
      window.setSize(requestedSize.width, requestedSize.height);
    },
    { width, height }
  );
  await expect
    .poll(
      async () =>
        electronApp.evaluate(({ BrowserWindow }) => {
          const bounds = BrowserWindow.getAllWindows()[0]?.getBounds();
          return bounds ? `${bounds.width}x${bounds.height}` : "missing";
        }),
      { timeout: 5_000 }
    )
    .toBe(`${width}x${height}`);
}

export async function startReplay(page: Page, backendUrl: string, replayPath: string): Promise<void> {
  const opened = await page.request.post(`${backendUrl}/api/replay/open`, { data: { path: replayPath, speed: 1 } });
  expect(opened.ok(), await opened.text()).toBeTruthy();
  const started = await page.request.post(`${backendUrl}/api/replay/start`, { data: {} });
  expect(started.ok(), await started.text()).toBeTruthy();
}

export async function backendStatus(page: Page, backendUrl: string): Promise<BackendSnapshotPayload> {
  const response = await page.request.get(`${backendUrl}/api/status`);
  expect(response.ok(), await response.text()).toBeTruthy();
  return (await response.json()) as BackendSnapshotPayload;
}

export async function waitForStatus(
  page: Page,
  backendUrl: string,
  predicate: (status: BackendSnapshotPayload) => boolean
): Promise<void> {
  await expect
    .poll(async () => predicate(await backendStatus(page, backendUrl)), {
      timeout: 15_000,
      intervals: [50, 100, 200]
    })
    .toBe(true);
}

export function numericDiagnostic(status: BackendSnapshotPayload, key: string): number {
  const value = status.diagnostics[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

export function usableActiveCells(status: BackendSnapshotPayload): number {
  let usable = 0;
  const rows = Math.max(1, Math.min(8, Math.trunc(status.frame.rows)));
  for (let row = 0; row < rows; row += 1) {
    for (let col = 0; col < 8; col += 1) {
      const value = status.matrix.displayValues?.[row]?.[col];
      if (
        status.matrix.valid?.[row]?.[col] &&
        status.matrix.fresh?.[row]?.[col] &&
        !status.matrix.error?.[row]?.[col] &&
        typeof value === "number" &&
        Number.isFinite(value)
      ) {
        usable += 1;
      }
    }
  }
  return usable;
}

export async function sampleHeatmapCellColours(
  page: Page,
  row: number,
  col: number,
  rows: number
): Promise<Array<[number, number, number, number]>> {
  return page.locator(".heatmapCanvas").evaluate((host, coordinates) => {
    const canvases = Array.from(host.querySelectorAll("canvas"));
    const canvas = canvases.at(-1);
    const context = canvas?.getContext("2d");
    if (!canvas || !context || canvas.clientWidth <= 0 || canvas.clientHeight <= 0) {
      return [];
    }
    const gridWidth = canvas.clientWidth - 64 - 28;
    const gridHeight = canvas.clientHeight - 28 - 72;
    const cellWidth = gridWidth / 8;
    const cellHeight = gridHeight / coordinates.rows;
    const scaleX = canvas.width / canvas.clientWidth;
    const scaleY = canvas.height / canvas.clientHeight;
    const fractions = [[0.2, 0.2], [0.75, 0.2], [0.2, 0.75], [0.75, 0.75]];
    return fractions.map(([xFraction, yFraction]) => {
      const x = (64 + (coordinates.col + xFraction) * cellWidth) * scaleX;
      const y = (28 + (coordinates.row + yFraction) * cellHeight) * scaleY;
      return Array.from(context.getImageData(Math.floor(x), Math.floor(y), 1, 1).data) as [number, number, number, number];
    });
  }, { row, col, rows });
}

export function isRedDominant([red, green, blue, alpha]: [number, number, number, number]): boolean {
  return alpha > 0 && red > green + 30 && red > blue + 30;
}

export async function hoverHeatmapCell(page: Page, backendUrl: string, row: number, col: number): Promise<void> {
  // The selected-cell scatter overlay is intentionally silent and can cover
  // the underlying heatmap series. Move selection to the opposite FDC group
  // before hovering so Electron receives the real heatmap tooltip event.
  const selectionCell = `S${row + 1}D${col < 4 ? 5 : 1}`;
  const selected = await page.request.post(`${backendUrl}/api/selection`, { data: { cell: selectionCell } });
  expect(selected.ok(), await selected.text()).toBeTruthy();
  await expect
    .poll(async () => (await backendStatus(page, backendUrl)).selection.cells.includes(selectionCell), {
      timeout: 5_000,
      intervals: [50, 100, 200]
    })
    .toBe(true);
  await expect(page.locator(".trendPanel .panelHeader").first()).toContainText(col < 4 ? "D5-D8" : "D1-D4");
  const heatmap = page.locator(".heatmapCanvas");
  const box = await requiredBox(heatmap);
  const gridWidth = box.width - 64 - 28;
  const status = await backendStatus(page, backendUrl);
  const rows = Math.max(1, Math.min(8, status.frame.rows));
  const gridHeight = box.height - 28 - 72;
  const x = box.x + 64 + ((col + 0.5) * gridWidth) / 8;
  const y = box.y + 28 + ((row + 0.5) * gridHeight) / rows;
  await page.mouse.move(x, y);
}

export async function hoverInvalidHeatmapCell(page: Page, row: number, col: number): Promise<void> {
  const cell = `S${row + 1}D${col + 1}`;
  const target = page.getByRole("button", { name: `${cell} measurement diagnostics`, exact: true });
  await expect(target).toBeAttached();
  await target.hover();
}

export async function requiredBox(locator: ReturnType<Page["locator"]>): Promise<{ x: number; y: number; width: number; height: number }> {
  const box = await locator.boundingBox();
  if (!box) {
    throw new Error(`element has no visible bounding box: ${await locator.evaluate((element) => element.className)}`);
  }
  return box;
}

export async function dragSplitter(page: Page, splitter: ReturnType<Page["locator"]>, deltaX: number): Promise<void> {
  const box = await requiredBox(splitter);
  const x = box.x + box.width / 2;
  const y = box.y + box.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x + deltaX, y, { steps: 5 });
  await page.mouse.up();
}

export async function saveScreenshot(page: Page, screenshotRoot: string, name: string): Promise<void> {
  await page.screenshot({ path: path.join(screenshotRoot, name) });
}

export function watchFatalErrors(page: Page): string[] {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error") {
      errors.push(`console: ${message.text()}`);
    }
  });
  return errors;
}
