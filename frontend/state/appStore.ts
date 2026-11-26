import type { BackendSnapshotPayload, SelectionSnapshot } from "../api/types";
import { appliedMeasurementMode, measurementQuantity, quantityForMode } from "./measurement";

export function selectionTitle(selection: Partial<SelectionSnapshot> | undefined): string {
  if (!selection) {
    return "S1 Primary FDC D1-D4";
  }
  if (selection.title) {
    return selection.title;
  }
  const rowLabel = selection.rowLabel ?? `S${(selection.rowIndex ?? 0) + 1}`;
  const group = selection.fdcGroup ?? "primary";
  const label = group === "primary" ? "Primary FDC" : "Secondary FDC";
  const start = selection.detectorStart ?? (group === "primary" ? 1 : 5);
  const end = selection.detectorEnd ?? (group === "primary" ? 4 : 8);
  return `${rowLabel} ${label} D${start}-D${end}`;
}

export function cellLabel(rowIndex: number, colIndex: number): string {
  return `S${rowIndex + 1}D${colIndex + 1}`;
}

export function selectedCells(selection: SelectionSnapshot | undefined): Set<string> {
  return new Set(selection?.cells ?? []);
}

export function snapshotForDisplay(
  incoming: BackendSnapshotPayload,
  currentVisual: BackendSnapshotPayload | null
): BackendSnapshotPayload {
  if (!currentVisual) {
    return incoming;
  }
  const connState = (incoming.connection?.state ?? "disconnected").toLowerCase();
  if (!sameProvenance(incoming, currentVisual)) {
    return incoming;
  }
  if (!incoming.frame.valid && (["disconnected", "connecting", "reconnecting"].includes(connState) || Boolean(incoming.frame.quarantinedReason))) {
    return incoming;
  }
  if (incoming.display.pauseDisplay) {
    return frozenVisualWithCurrentStatus(incoming, currentVisual);
  }
  if (!measurementMatrixIsCurrent(incoming, currentVisual)) {
    return frozenVisualWithCurrentStatus(incoming, currentVisual);
  }
  return incoming;
}

export function measurementMatrixIsCurrent(incoming: BackendSnapshotPayload, currentVisual: BackendSnapshotPayload | null): boolean {
  const sameSessionContext = !currentVisual || sameProvenance(incoming, currentVisual);
  const authority = incoming.configAuthority ?? incoming.measurement?.configAuthority;
  if (authority?.known && incoming.frame.valid && incoming.frame.firmwareSession) {
    if (incoming.frame.firmwareSession !== authority.sessionId) {
      return false;
    }
    if (typeof incoming.frame.configRevision === "number" && typeof authority.revision === "number" && incoming.frame.configRevision !== authority.revision) {
      return false;
    }
  }
  if (incoming.frame.layout === "MIXED") {
    const profile = incoming.measurement?.rowProfile;
    if (
      typeof profile?.generation === "number" &&
      typeof incoming.frame.profileGeneration === "number" &&
      incoming.frame.profileGeneration !== profile.generation
    ) {
      return false;
    }
    if (
      typeof profile?.requestId === "number" &&
      typeof incoming.frame.profileRequestId === "number" &&
      incoming.frame.profileRequestId !== profile.requestId
    ) {
      return false;
    }
    if (
      typeof profile?.frameSeq === "number" &&
      typeof incoming.frame.seq === "number" &&
      incoming.frame.seq < profile.frameSeq
    ) {
      return false;
    }
    const currentGeneration = currentVisual?.frame.profileGeneration;
    if (
      sameSessionContext &&
      currentVisual?.frame.layout === "MIXED" &&
      typeof currentGeneration === "number" &&
      typeof incoming.frame.profileGeneration === "number" &&
      incoming.frame.profileGeneration < currentGeneration
    ) {
      return false;
    }
    return true;
  }
  const profileAuthority = homogeneousProfileAuthority(incoming);
  const appliedMode = profileAuthority?.mode ?? appliedMeasurementMode(incoming);
  if (measurementQuantity(incoming) !== quantityForMode(appliedMode)) {
    return false;
  }
  if (profileAuthority) {
    if (
      typeof profileAuthority.generation === "number" &&
      typeof incoming.frame.profileGeneration === "number" &&
      incoming.frame.profileGeneration !== profileAuthority.generation
    ) {
      return false;
    }
    if (
      typeof profileAuthority.requestId === "number" &&
      typeof incoming.frame.profileRequestId === "number" &&
      incoming.frame.profileRequestId !== profileAuthority.requestId
    ) {
      return false;
    }
  }
  if (appliedMode === "CAP") {
    // CAP frame gen/rid belongs to ROWS, not to the MODE transaction.  The
    // MAPP/CONFIG sequence is the only authoritative mode boundary for CAP.
    const boundarySeq = authority?.appliedFrameBoundary ?? profileAuthority?.frameSeq ?? incoming.measurement?.frameSeq;
    if (typeof boundarySeq === "number" && typeof incoming.frame.seq === "number" && incoming.frame.seq < boundarySeq) {
      return false;
    }
    const currentSeq = currentVisual?.frame.seq;
    return !(
      sameSessionContext &&
      currentVisual &&
      effectiveHomogeneousMode(currentVisual) === "CAP" &&
      typeof currentSeq === "number" &&
      typeof incoming.frame.seq === "number" &&
      incoming.frame.seq < currentSeq
    );
  }
  const appliedGeneration = authority?.modeGeneration ?? profileAuthority?.generation ?? incoming.measurement?.generation;
  const matrixGeneration = incoming.frame.modeGeneration ?? incoming.matrix.generation;
  if (typeof appliedGeneration === "number" && typeof matrixGeneration === "number" && matrixGeneration !== appliedGeneration) {
    return false;
  }
  const currentGeneration = currentVisual?.frame.modeGeneration ?? currentVisual?.matrix.generation;
  if (
    sameSessionContext &&
    currentVisual &&
    effectiveHomogeneousMode(currentVisual) === appliedMode &&
    typeof currentGeneration === "number" &&
    typeof matrixGeneration === "number" &&
    matrixGeneration < currentGeneration
  ) {
    return false;
  }
  return true;
}

type HomogeneousProfileAuthority = {
  mode: "CAP" | "VOLT" | "RES";
  generation: number | null;
  requestId: number | null;
  frameSeq: number | null;
};

function homogeneousProfileAuthority(snapshot: BackendSnapshotPayload | null): HomogeneousProfileAuthority | null {
  const profile = snapshot?.measurement?.rowProfile;
  const modes = profile?.appliedModes;
  // Firmware 8045e9e9 chooses the legacy versus mixed frame grammar from the
  // complete persisted eight-row profile. Inactive configured rows therefore
  // remain semantically relevant: ROWS=4 + CCCCRVVR is mixed, not CAP.
  const savedModes = Array.isArray(modes) && modes.length === 8 ? modes : [];
  if (savedModes.length !== 8 || savedModes.some((mode) => mode !== savedModes[0])) {
    return null;
  }
  const mode = savedModes[0];
  if (mode !== "CAP" && mode !== "VOLT" && mode !== "RES") {
    return null;
  }
  if (!profile) {
    return null;
  }
  return {
    mode,
    generation: profile.generation,
    requestId: profile.requestId,
    frameSeq: profile.frameSeq
  };
}

function effectiveHomogeneousMode(snapshot: BackendSnapshotPayload | null): "CAP" | "VOLT" | "RES" {
  return homogeneousProfileAuthority(snapshot)?.mode ?? appliedMeasurementMode(snapshot);
}

function sameProvenance(incoming: BackendSnapshotPayload, currentVisual: BackendSnapshotPayload): boolean {
  return (
    incoming.connection.mode === currentVisual.connection.mode &&
    (incoming.connection.connectionGeneration ?? 0) === (currentVisual.connection.connectionGeneration ?? 0) &&
    (incoming.connection.ownerToken ?? "") === (currentVisual.connection.ownerToken ?? "") &&
    (incoming.device?.bootId ?? null) === (currentVisual.device?.bootId ?? null) &&
    (incoming.frame.firmwareSession ?? "") === (currentVisual.frame.firmwareSession ?? "")
  );
}

function frozenVisualWithCurrentStatus(incoming: BackendSnapshotPayload, currentVisual: BackendSnapshotPayload): BackendSnapshotPayload {
  return {
    ...currentVisual,
    transport: incoming.transport,
    connection: incoming.connection,
    device: incoming.device,
    bootstrap: incoming.bootstrap,
    configAuthority: incoming.configAuthority,
    measurement: incoming.measurement,
    adsFaults: incoming.adsFaults,
    previewFrame: incoming.previewFrame,
    logs: incoming.logs,
    discovery: incoming.discovery,
    display: incoming.display,
    commands: incoming.commands,
    diagnostics: incoming.diagnostics,
    battery: incoming.battery,
    ads: incoming.ads,
    rates: incoming.rates,
    rail: incoming.rail,
    voltage: incoming.voltage,
    fdcIsolation: incoming.fdcIsolation,
    usbStream: incoming.usbStream,
    calibration: incoming.calibration,
    performance: incoming.performance,
    recording: incoming.recording
  };
}
