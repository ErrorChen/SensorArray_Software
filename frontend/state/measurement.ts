import type {
  BackendSnapshotPayload,
  MatrixSnapshot,
  MeasurementMode,
  MeasurementQuantity,
  MeasurementTransitionState
} from "../api/types";

export type CellMeasurementState = {
  value: number | null;
  rawFixed: number | null;
  valid: boolean;
  fresh: boolean;
  expected: boolean;
  acquired: boolean;
  acquisitionKnown: boolean;
  quality: "usable" | "invalid" | "not_expected" | "not_acquired" | "stale" | "acquisition_unknown";
  error: boolean;
  errorCode: number | null;
  errorReason: string | null;
  pga: number | null;
  pgaBypass: boolean;
};

const modeQuantity: Record<MeasurementMode, MeasurementQuantity> = {
  CAP: "capacitance",
  VOLT: "voltage",
  RES: "resistance"
};

const quantityLabels: Record<MeasurementQuantity, string> = {
  capacitance: "Capacitance",
  voltage: "Voltage",
  resistance: "Resistance"
};

export function appliedMeasurementMode(snapshot: BackendSnapshotPayload | null | undefined): MeasurementMode {
  const quantity = snapshot?.matrix?.quantity;
  const homogeneousQuantity = quantity === "capacitance" || quantity === "voltage" || quantity === "resistance" ? quantity : undefined;
  return snapshot?.measurement?.appliedMode ?? modeFromQuantity(homogeneousQuantity) ?? "CAP";
}

export function pendingMeasurementMode(snapshot: BackendSnapshotPayload | null | undefined): MeasurementMode | null {
  return snapshot?.measurement?.pendingMode ?? null;
}

export function measurementQuantity(snapshot: BackendSnapshotPayload | null | undefined): MeasurementQuantity {
  const quantity = snapshot?.matrix?.quantity;
  return quantity === "capacitance" || quantity === "voltage" || quantity === "resistance"
    ? quantity
    : modeQuantity[modeForRow(snapshot, 0)];
}

export function quantityForMode(mode: MeasurementMode): MeasurementQuantity {
  return modeQuantity[mode];
}

export function quantityLabel(quantity: MeasurementQuantity): string {
  return quantityLabels[quantity];
}

export function isCapacitanceMode(snapshot: BackendSnapshotPayload | null | undefined): boolean {
  const rowModes = snapshot?.frame?.rowModes ?? snapshot?.matrix?.modeByRow ?? snapshot?.measurement?.rowProfile?.appliedModes;
  if (Array.isArray(rowModes) && rowModes.length) {
    const activeRows = Math.max(1, Math.min(8, Math.trunc(snapshot?.frame?.rows ?? 8)));
    return rowModes.slice(0, activeRows).includes("CAP");
  }
  return appliedMeasurementMode(snapshot) === "CAP";
}

export function modeForRow(snapshot: BackendSnapshotPayload | null | undefined, row: number): MeasurementMode {
  return snapshot?.matrix?.modeByRow?.[row]
    ?? snapshot?.frame?.rowModes?.[row]
    ?? snapshot?.measurement?.rowProfile?.appliedModes?.[row]
    ?? appliedMeasurementMode(snapshot);
}

export function quantityForRow(snapshot: BackendSnapshotPayload | null | undefined, row: number): MeasurementQuantity {
  return quantityForMode(modeForRow(snapshot, row));
}

export function unitForRow(snapshot: BackendSnapshotPayload, row: number): string {
  const mode = modeForRow(snapshot, row);
  if (mode === "CAP" && snapshot.display.displayMode === "delta_percent") {
    return "%";
  }
  if (mode === "VOLT" && snapshot.display.voltageReference === "rail_normalized") {
    return "%";
  }
  const unit = snapshot.matrix.unitByRow?.[row]
    ?? (mode === "CAP" ? "pF" : mode === "VOLT" ? "V" : "ohm");
  return unit === "ohm" ? "\u03A9" : unit;
}

export function isTransitionPending(state: MeasurementTransitionState | undefined): boolean {
  return state === "requested" || state === "accepted" || state === "configuring_rail";
}

export function transitionDescription(snapshot: BackendSnapshotPayload | null | undefined): string {
  const measurement = snapshot?.measurement;
  if (!measurement) {
    return `Applied: ${appliedMeasurementMode(snapshot)}`;
  }
  const request = measurement.requestId === null ? "" : ` #${measurement.requestId}`;
  if (measurement.transitionState === "configuring_rail") {
    return `Configuring measured voltage rails${request}`;
  }
  if (measurement.transitionState === "requested") {
    return `Requesting ${measurement.pendingMode ?? measurement.appliedMode}${request}`;
  }
  if (measurement.transitionState === "accepted") {
    return `Waiting for firmware apply (MAPP${request})`;
  }
  if (measurement.transitionState === "timeout") {
    return `Mode transition timed out${request}`;
  }
  if (measurement.transitionState === "outcome_unknown") {
    return `Command outcome unknown; awaiting CONFIG? resync${request}`;
  }
  if (measurement.transitionState === "resync_required") {
    return `Authoritative device resync required${request}`;
  }
  if (measurement.transitionState === "not_sent") {
    return measurement.error || "Command was not sent";
  }
  if (measurement.transitionState === "resync_confirmed") {
    return `Applied: ${measurement.appliedMode} (resynced)`;
  }
  if (measurement.transitionState === "error") {
    return measurement.error || `Mode transition failed${request}`;
  }
  return `Applied: ${measurement.appliedMode}`;
}

export function cellMeasurementState(matrix: MatrixSnapshot, row: number, col: number): CellMeasurementState {
  const rawDisplay = Array.isArray(matrix.displayValues)
    ? matrix.displayValues[row]?.[col]
    : matrix.values?.[row]?.[col];
  const value = finiteOrNull(rawDisplay);
  const legacyValid = matrix.validMask?.[row]?.[col];
  const valid = matrix.valid?.[row]?.[col] ?? legacyValid ?? false;
  const fresh = matrix.fresh?.[row]?.[col] ?? false;
  const acquisitionKnown = matrix.acquisitionMasksKnown === true;
  const expected = matrix.expected?.[row]?.[col] ?? false;
  const acquired = matrix.acquired?.[row]?.[col] ?? false;
  const error = Boolean(matrix.error?.[row]?.[col]);
  const errorCode = finiteIntegerOrNull(matrix.errorCodes?.[row]?.[col]);
  const providedReason = matrix.errorReasons?.[row]?.[col];
  // Acquisition state answers a different question from electrical/data
  // validity.  A firmware Xhh token is acquired but invalid; a cell omitted
  // by the acquisition mask is NOT_ACQUIRED even though its value/valid bit
  // is necessarily empty.  Keep these states visually and scientifically
  // distinct.
  const quality = acquisitionKnown && !expected
    ? "not_expected"
    : acquisitionKnown && !acquired
      ? "not_acquired"
      : !acquisitionKnown
        ? "acquisition_unknown"
        : !valid || error
          ? "invalid"
          : !fresh
            ? "stale"
            : "usable";
  return {
    value,
    rawFixed: finiteOrNull(matrix.rawFixed?.[row]?.[col]),
    valid,
    fresh,
    expected,
    acquired,
    acquisitionKnown,
    quality,
    error,
    errorCode,
    errorReason: errorReason(errorCode, providedReason),
    pga: finiteNonNegativeOrNull(matrix.pga?.[row]?.[col]),
    pgaBypass: Boolean(matrix.pgaBypass?.[row]?.[col])
  };
}

export function isCellDisplayable(cell: CellMeasurementState): boolean {
  const acquired = !cell.acquisitionKnown || (cell.expected && cell.acquired);
  return cell.valid && cell.fresh && acquired && !cell.error && typeof cell.value === "number" && Number.isFinite(cell.value);
}

export function matrixDisplayUnit(snapshot: BackendSnapshotPayload): string {
  if (measurementQuantity(snapshot) === "capacitance" && snapshot.display.displayMode === "delta_percent") {
    return "%";
  }
  if (measurementQuantity(snapshot) === "voltage" && snapshot.display.voltageReference === "rail_normalized") {
    return "%";
  }
  return snapshot.matrix.unit === "ohm" ? "\u03A9" : snapshot.matrix.unit;
}

export function formatMeasurementValue(
  value: number | null | undefined,
  quantity: MeasurementQuantity,
  options: { compact?: boolean; percent?: boolean } = {}
): string {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return "NA";
  }
  if (options.percent) {
    return `${formatNumber(value, options.compact ? 2 : 3)} %`;
  }
  if (quantity === "voltage") {
    return formatEngineering(value, [
      { threshold: 1, multiplier: 1, unit: "V" },
      { threshold: 1e-3, multiplier: 1e3, unit: "mV" },
      { threshold: 0, multiplier: 1e6, unit: "\u00B5V" }
    ], options.compact);
  }
  if (quantity === "resistance") {
    const absolute = Math.abs(value);
    if (absolute >= 1e6) {
      return `${formatNumber(value / 1e6, options.compact ? 2 : 3)} M\u03A9`;
    }
    if (absolute >= 1e3) {
      return `${formatNumber(value / 1e3, options.compact ? 2 : 3)} k\u03A9`;
    }
    if (absolute > 0 && absolute < 1) {
      return `${formatNumber(value * 1e3, options.compact ? 1 : 3)} m\u03A9`;
    }
    return `${formatNumber(value, options.compact ? 2 : 3)} \u03A9`;
  }
  return `${formatNumber(value, options.compact ? 2 : 3)} pF`;
}

export function pgaLabel(pga: number | null | undefined, bypass: boolean): string {
  if (bypass || pga === 0) {
    return "PGA bypass";
  }
  if (typeof pga !== "number" || !Number.isFinite(pga) || pga < 0) {
    return "PGA unavailable";
  }
  return `PGA \u00D7${pga}`;
}

export function formatErrorCode(code: number | null | undefined): string {
  if (typeof code !== "number" || !Number.isInteger(code) || code < 0) {
    return "none";
  }
  return `0x${code.toString(16).toUpperCase().padStart(2, "0")}`;
}

export function errorReason(code: number | null | undefined, provided: string | null | undefined): string | null {
  if (provided && provided.trim()) {
    return provided.trim();
  }
  if (typeof code !== "number" || !Number.isInteger(code) || code < 0) {
    return null;
  }
  const known: Record<number, string> = {
    0x00: "No firmware cell error",
    0x01: "Matrix route error",
    0x02: "ADS SPI error",
    0x03: "ADS DRDY timeout",
    0x04: "Stale measurement",
    0x05: "Reference alarm",
    0x06: "PGA absolute input alarm",
    0x07: "PGA differential input alarm",
    0x08: "ADC saturated",
    0x09: "ADC common-mode violation",
    0x0a: "Rail configuration invalid",
    0x0b: "Reference invalid",
    0x0c: "Resistance divider denominator near zero",
    0x0d: "Open circuit",
    0x0e: "Short circuit",
    0x0f: "Negative resistance",
    0x10: "Measurement out of range",
    0x11: "Measurement overflow",
    0x12: "Unstable measurement",
    0x13: "Autorange failed",
    0x14: "Unsupported measurement",
    0x15: "ADS register readback mismatch"
  };
  if (known[code]) {
    return known[code];
  }
  return `Unknown firmware cell error ${formatErrorCode(code)}`;
}

export function rawFixedLabel(mode: MeasurementMode): string {
  if (mode === "VOLT") {
    return "Raw integer \u00B5V";
  }
  if (mode === "RES") {
    return "Raw integer m\u03A9";
  }
  return "Raw fixed value";
}

function modeFromQuantity(quantity: MeasurementQuantity | undefined): MeasurementMode | null {
  if (quantity === "voltage") {
    return "VOLT";
  }
  if (quantity === "resistance") {
    return "RES";
  }
  if (quantity === "capacitance") {
    return "CAP";
  }
  return null;
}

function finiteOrNull(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function finiteIntegerOrNull(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

function finiteNonNegativeOrNull(value: number | null | undefined): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}

function formatEngineering(
  value: number,
  ranges: Array<{ threshold: number; multiplier: number; unit: string }>,
  compact = false
): string {
  const absolute = Math.abs(value);
  const range = ranges.find((candidate) => absolute >= candidate.threshold) ?? ranges[ranges.length - 1];
  return `${formatNumber(value * range.multiplier, compact ? 2 : 3)} ${range.unit}`;
}

function formatNumber(value: number, digits: number): string {
  if (value === 0) {
    return (0).toFixed(digits);
  }
  return value.toFixed(digits);
}

/** A previously recorded boot or a merely nominal rail must not admit VOLT. */
export function hasCurrentBootVoltageRail(snapshot: BackendSnapshotPayload | null | undefined): boolean {
  if (snapshot?.measurement?.rail?.configured) return true;
  const rail = snapshot?.rail ?? snapshot?.measurement?.railTelemetry;
  const authority = snapshot?.configAuthority ?? snapshot?.measurement?.configAuthority;
  return Boolean(rail?.valid && authority?.known && rail.firmwareSession &&
    rail.firmwareSession === authority.sessionId && rail.bootId != null && rail.bootId === authority.bootId &&
    typeof rail.avddUv === "number" && rail.avddUv > 0 &&
    typeof rail.avssUv === "number" && rail.avssUv < 0 &&
    rail.avddUv - rail.avssUv >= 3_500_000 && rail.avddUv - rail.avssUv <= 6_000_000);
}
