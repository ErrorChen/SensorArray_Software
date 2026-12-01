# Joint hardware and desktop GUI validation, 30 November–1 December 2026

Firmware release source: `c243a8af614d81d4f254b5d9b22f3cfc6c5eaaa6`; actual tested ELF SHA-256: `f4df12cb58d788380e75c7ba5456ead5447e9f0e52de4fdb563b2674c70b5f79`. Host checkout base: `bbc5479`, with the recording/export/rail-guard working-tree changes. See [scientific recording and export](scientific-recording-and-export.md) for the actual GUI export/import pilot and cold-start guard.

**Result: 62/64 strict independent PASS; 2 REVIEW; 0 without a complete archive.** Verified PASS archives contain 1,212,527 accepted frames and 0 internal sequence gaps. Across all 64 selected recordings (including REVIEW), 1,325,353 frames were received, 365.89 MiB of gzip frame data stored, and 8.38 hours of measured acquisition intervals accumulated. All selected recordings have distinct acquisition windows; no interrupted or wrong-mode attempt is counted as PASS.

Abbreviations: A = previous 30 November candidate, before cold-start guard; B = 1 December repaired candidate; C = supplemental GUI runner on same repaired candidate; D = capacity diagnostic repeat on the same repaired candidate. Rows 1/8: A 20 min, B/C/D 10 min; rows 2–7: A 10 min, B/C/D 5 min. Device/host intervals derive from the first and last archived frame, not GUI timer. Sequence-span FPS is only an inference from observed sequence progression, not an independent physical-capture counter.

| Transport | Mode | Rows | Phase | Device s | Host s | Frames | Received FPS | Seq-span FPS | Missing | Gzip MiB | Result |
|---|---|---:|:---:|---:|---:|---:|---:|---:|---:|---:|---|
| serial | CAP | 1 | A | 1206.20 | 1206.16 | 100,825 | 83.59 | 83.59 | 0 | 20.70 | PASS |
| serial | CAP | 2 | A | 605.61 | 605.57 | 29,681 | 49.01 | 49.01 | 0 | 7.53 | PASS |
| serial | CAP | 3 | A | 605.43 | 605.55 | 20,926 | 34.56 | 34.56 | 0 | 6.47 | PASS |
| serial | CAP | 4 | A | 605.52 | 605.57 | 16,215 | 26.78 | 26.78 | 0 | 5.77 | PASS |
| serial | CAP | 5 | A | 606.65 | 606.55 | 13,247 | 21.83 | 21.83 | 0 | 5.19 | PASS |
| serial | CAP | 6 | A | 605.64 | 605.56 | 11,171 | 18.44 | 18.44 | 0 | 4.78 | PASS |
| serial | CAP | 7 | A | 605.68 | 605.59 | 9,670 | 15.96 | 15.96 | 0 | 4.47 | PASS |
| serial | CAP | 8 | A | 1205.00 | 1205.23 | 16,966 | 14.08 | 14.08 | 0 | 8.36 | PASS |
| serial | RES | 1 | A | 1206.28 | 1206.24 | 158,753 | 131.60 | 131.60 | 0 | 29.73 | PASS |
| serial | RES | 2 | A | 606.71 | 606.68 | 52,296 | 86.19 | 86.19 | 0 | 9.27 | PASS |
| serial | RES | 3 | A | 606.55 | 606.52 | 38,813 | 63.99 | 63.99 | 0 | 7.04 | PASS |
| serial | RES | 4 | A | 605.54 | 605.52 | 30,766 | 50.81 | 50.81 | 0 | 5.94 | PASS |
| serial | RES | 5 | A | 605.60 | 605.58 | 25,489 | 42.09 | 42.09 | 0 | 4.97 | PASS |
| serial | RES | 6 | A | 605.68 | 605.59 | 21,733 | 35.88 | 35.88 | 0 | 4.19 | PASS |
| serial | RES | 7 | A | 606.63 | 606.58 | 18,931 | 31.21 | 31.21 | 0 | 3.78 | PASS |
| serial | RES | 8 | A | 1206.43 | 1206.36 | 33,286 | 27.59 | 27.59 | 0 | 6.72 | PASS |
| serial | VOLT | 1 | B | 600.53 | 600.51 | 79,570 | 132.50 | 132.50 | 0 | 19.99 | PASS |
| serial | VOLT | 2 | B | 300.73 | 300.69 | 26,940 | 89.58 | 89.58 | 0 | 8.26 | PASS |
| serial | VOLT | 3 | B | 300.79 | 300.75 | 20,324 | 67.56 | 67.56 | 0 | 7.21 | PASS |
| serial | VOLT | 4 | B | 300.27 | 300.23 | 16,295 | 54.26 | 54.26 | 0 | 6.64 | PASS |
| serial | VOLT | 5 | B | 300.74 | 300.72 | 13,615 | 45.27 | 45.27 | 0 | 6.28 | PASS |
| serial | VOLT | 6 | B | 301.05 | 301.04 | 11,695 | 38.84 | 38.84 | 0 | 5.90 | PASS |
| serial | VOLT | 7 | B | 301.28 | 301.23 | 10,270 | 34.08 | 34.08 | 0 | 5.56 | PASS |
| serial | VOLT | 8 | B | 600.21 | 600.20 | 17,891 | 29.81 | 29.81 | 0 | 10.55 | PASS |
| serial | MIXED | 1 | B | 600.19 | 600.12 | 32,651 | 54.40 | 54.40 | 0 | 7.93 | PASS |
| serial | MIXED | 2 | B | 300.99 | 300.99 | 8,663 | 28.78 | 28.78 | 0 | 2.64 | PASS |
| serial | MIXED | 3 | C | 306.29 | 306.27 | 2,754 | 8.99 | 8.99 | 0 | 0.88 | PASS |
| serial | MIXED | 4 | B | 301.01 | 300.99 | 2,652 | 8.81 | 8.81 | 0 | 1.05 | PASS |
| serial | MIXED | 5 | C | 305.63 | 305.21 | 2,430 | 7.95 | 7.95 | 0 | 1.10 | PASS |
| serial | MIXED | 6 | C | 305.19 | 305.24 | 2,141 | 7.01 | 7.01 | 0 | 0.97 | PASS |
| serial | MIXED | 7 | C | 306.24 | 306.23 | 2,020 | 6.59 | 6.59 | 0 | 1.02 | PASS |
| serial | MIXED | 8 | C | 606.55 | 606.52 | 3,748 | 6.18 | 6.18 | 0 | 2.03 | PASS |
| ble | CAP | 1 | C | 605.73 | 605.71 | 47,768 | 78.86 | 78.86 | 0 | 10.47 | PASS |
| ble | CAP | 2 | C | 306.33 | 306.36 | 14,276 | 46.60 | 46.60 | 0 | 3.84 | PASS |
| ble | CAP | 3 | B | 300.92 | 300.92 | 9,934 | 33.01 | 33.01 | 0 | 3.15 | PASS |
| ble | CAP | 4 | B | 301.08 | 301.08 | 7,753 | 25.75 | 25.75 | 0 | 2.82 | PASS |
| ble | CAP | 5 | B | 300.19 | 300.20 | 6,317 | 21.04 | 21.04 | 0 | 2.53 | PASS |
| ble | CAP | 6 | B | 300.55 | 300.55 | 5,353 | 17.81 | 17.81 | 0 | 2.31 | PASS |
| ble | CAP | 7 | B | 300.92 | 300.91 | 4,646 | 15.44 | 15.44 | 0 | 2.16 | PASS |
| ble | CAP | 8 | B | 600.55 | 600.52 | 8,181 | 13.62 | 13.62 | 0 | 4.01 | PASS |
| ble | RES | 1 | B | 600.77 | 600.74 | 56,870 | 94.66 | 105.64 | 6,598 | 12.63 | REVIEW |
| ble | RES | 2 | C | 306.34 | 306.36 | 22,329 | 72.89 | 72.89 | 0 | 4.53 | PASS |
| ble | RES | 3 | B | 300.86 | 300.85 | 16,897 | 56.16 | 56.16 | 0 | 3.55 | PASS |
| ble | RES | 4 | B | 300.69 | 300.67 | 13,805 | 45.91 | 45.91 | 0 | 3.02 | PASS |
| ble | RES | 5 | B | 300.97 | 300.95 | 11,629 | 38.63 | 38.63 | 0 | 2.53 | PASS |
| ble | RES | 6 | B | 300.94 | 301.05 | 10,041 | 33.36 | 33.36 | 0 | 2.21 | PASS |
| ble | RES | 7 | B | 300.40 | 300.41 | 8,788 | 29.25 | 29.25 | 0 | 1.89 | PASS |
| ble | RES | 8 | B | 601.05 | 601.05 | 15,547 | 25.86 | 25.86 | 0 | 3.38 | PASS |
| ble | VOLT | 1 | B | 601.11 | 601.12 | 55,956 | 93.09 | 105.36 | 7,380 | 15.47 | REVIEW |
| ble | VOLT | 2 | B | 300.68 | 300.67 | 22,019 | 73.23 | 73.23 | 0 | 7.13 | PASS |
| ble | VOLT | 3 | B | 300.87 | 300.84 | 17,497 | 58.15 | 58.15 | 0 | 6.33 | PASS |
| ble | VOLT | 4 | B | 301.10 | 301.09 | 14,489 | 48.12 | 48.12 | 0 | 6.02 | PASS |
| ble | VOLT | 5 | B | 300.75 | 300.73 | 12,046 | 40.05 | 40.05 | 0 | 5.61 | PASS |
| ble | VOLT | 6 | B | 300.74 | 300.72 | 10,505 | 34.93 | 34.93 | 0 | 5.35 | PASS |
| ble | VOLT | 7 | B | 301.02 | 301.03 | 9,312 | 30.93 | 30.93 | 0 | 5.11 | PASS |
| ble | VOLT | 8 | B | 601.24 | 601.22 | 16,443 | 27.35 | 27.35 | 0 | 9.83 | PASS |
| ble | MIXED | 1 | B | 600.47 | 600.46 | 30,889 | 51.44 | 51.44 | 0 | 7.58 | PASS |
| ble | MIXED | 2 | B | 301.04 | 301.03 | 8,319 | 27.63 | 27.63 | 0 | 2.58 | PASS |
| ble | MIXED | 3 | B | 300.91 | 301.01 | 2,703 | 8.98 | 8.98 | 0 | 0.85 | PASS |
| ble | MIXED | 4 | C | 306.19 | 306.19 | 2,526 | 8.25 | 8.25 | 0 | 1.00 | PASS |
| ble | MIXED | 5 | B | 300.53 | 300.58 | 2,289 | 7.61 | 7.61 | 0 | 1.04 | PASS |
| ble | MIXED | 6 | B | 300.42 | 300.43 | 2,105 | 7.00 | 7.00 | 0 | 0.96 | PASS |
| ble | MIXED | 7 | C | 306.24 | 306.25 | 2,006 | 6.55 | 6.55 | 0 | 1.01 | PASS |
| ble | MIXED | 8 | B | 600.43 | 600.34 | 3,688 | 6.14 | 6.14 | 0 | 2.04 | PASS |

## Exceptions and supplemental attempts

- **A serial-VOLT-1:** interrupted by the computer power loss before the required duration; not counted.
- **B serial-MIXED-3:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B serial-MIXED-5:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B serial-MIXED-6:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B serial-MIXED-7:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B serial-MIXED-8:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B ble-CAP-1:** 30,879 recorded, 0 internal missing; mode or geometry mismatch.
- **B ble-CAP-2:** 8,313 recorded, 0 internal missing; mode or geometry mismatch.
- **B ble-RES-1:** 56,870 recorded, 6,598 internal missing; BLE missing frames require independent capacity evidence.
- **D ble-RES-1:** 57,424 recorded, 6,537 internal missing; BLE missing frames require independent capacity evidence.
- **B ble-RES-2:** 21,941 recorded, 1 internal missing; BLE missing frames require independent capacity evidence.
- **B ble-VOLT-1:** 55,956 recorded, 7,380 internal missing; BLE missing frames require independent capacity evidence.
- **D ble-VOLT-1:** 56,535 recorded, 7,278 internal missing; BLE missing frames require independent capacity evidence.
- **B ble-MIXED-4:** TimeoutError: locator.click: Timeout 30000ms exceeded.
- **B ble-MIXED-7:** TimeoutError: locator.click: Timeout 30000ms exceeded.

A wrong-mode archive or a pre-recording GUI helper timeout is rejected, even if the GUI appears to have received data. In the original helper, a fresh frame had not necessarily arrived after the ROWS transaction, so it attempted a redundant ROWMODES operation on an already applied profile; the GUI correctly disabled the unchanged Apply button. The original homogeneous predicate could also accept CAP display quantity while the authoritative wire layout still reported MIXED. The supplemental runner required authoritative mode and correct homogeneous layout and did not reapply an already committed profile; it waited for fresh frames instead.

Two high-throughput BLE-only windows (RES1/VOLT1) have losses consistent with the previously demonstrated ordinary BLE capacity mechanism, but the GUI collection did not obtain a matching per-sequence device admission/drop ledger. No new host recorder, fragment or CRC loss was detected in those windows. ESP-IDF success on an asynchronous send is not proof of receipt ([ESP-IDF 5.5.5 GATTS API](https://github.com/espressif/esp-idf/blob/v5.5.5/components/bt/host/bluedroid/api/esp_gatts_api.c)); the bounded BLEGAP ledger requires wired control and was not collected during the GUI BLE-only acquisition. Consequently the conditional BLE capacity waiver is not asserted for those individual windows. They remain REVIEW despite a complete duration and readable archive.

## Reproducibility and evidence

Each phase retains GUI screenshots, the progress report, independent replay results, and gzip/event archives locally under the ignored `validation_artifacts/` directory. Raw measurements are not committed. Phase source manifest SHA-256:
- A: `76c3fd2877724d223913506f1c6eccf69a80f569ae38cbf9d4a28fde02cba730` (`dot_joint_final_1130`).
- B: `d65939f67f7e60dc075bdf4e72e8723c2420e91e881fac8b71ad36a5f1c90524` (`dot_joint_repaired_1201`).
- C: `d65939f67f7e60dc075bdf4e72e8723c2420e91e881fac8b71ad36a5f1c90524` (`dot_joint_retests_1201`).
- D: `d65939f67f7e60dc075bdf4e72e8723c2420e91e881fac8b71ad36a5f1c90524` (`dot_joint_capacity_1201`).

The per-frame replay verifies geometry, wire mode, recorded frame count, timestamps, monotonic sequence, quality masks, identity and event history. The renderer memory observations are process working set, not total application memory. The disconnected open RES inputs remain explicit error-coded samples; no numerical value is fabricated.

## Same-run BLE capacity diagnostic repeats and auxiliary checks

Separate phase D, 22:41–23:05 AEDT on 1 December, repeated both high-rate 1-row cases for 10 minutes using the same software and firmware. The GUI queried the actual board via BLE CTRL before and after each recording; the individual query timestamps and raw responses are preserved, and the archive was independently replayed. The session and configuration identity were stable within each individual recording; the BLE diagnostics retained generation 7 and stream 3 across both query brackets.

| Measurement | Received frames | Missing sequence numbers | Missing fraction | Received FPS | Sequence-span FPS | BLEFLOW capacityReject increase | PERF queueDrop increase | Protected queued / locally completed increase |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| RES1 | 57,424 | 6,537 | 10.22% | 94.81 | 105.60 | 5,117 | 1,568 | 699 / 699 |
| VOLT1 | 56,535 | 7,278 | 11.41% | 93.35 | 105.36 | 6,478 | 1,018 | 698 / 698 |

Both repeats retained complete fresh/attempted active cells, stable identities and clean recorder counts; there was no newly detected host fragment/CRC/queue loss. Intentional skip remained zero, the protected local fail, admission-miss, deadline-miss and superseded counters did not increase, and both protected queued and local-complete counts advanced equally. The capacity counters increased in the same operating windows and their magnitude is consistent with the loss. The asynchronous bracketing queries include extra frames outside the recording, and aggregate counters may cover different stages; they are not a one-to-one ledger of individual missing sequence numbers. The original and repeated high-rate windows remain **REVIEW**, rather than disguising a transport limitation as strict lossless success. For gap-free high-rate scientific acquisition use the verified USB path; BLE remains useful for lower-rate configurations and monitoring.

The same GUI runner restored homogeneous CAP8, issued four diagnostic commands via BLE control, disconnected, reconnected, resynchronised the same firmware boot/session, and recovered 64/64 fresh and valid CAP cells. Battery measurements during phase D were 4.080→4.079 V (RES1), 4.076→4.075 V (VOLT1), and 4.076 V before and after reconnect; all were explicitly valid/fresh, with restoration failures unchanged at zero. On returning to CAP8 and reconnecting, BLE capacity rejects stayed at 12,017 and queue drops stayed at 2,715 during the observed reconnect interval. This is a manual reconnect and control/battery smoke verification, not a claim of a new 30-cycle forced-disconnect campaign. Wi-Fi is outside this acceptance scope.

The phase A interrupted VOLT1 was not a completed window and was superseded by B's verified 600 s acquisition. The device was returned to CAP8 and disconnected at 23:05:11 AEDT. No firmware was reflashed.

## Final software regression

- Full Python suite: **375 passed** (including FastAPI TestClient cases; the restricted invocation stalled, then the local unrestricted execution completed in 6.65 s). One pre-existing Starlette/httpx deprecation warning.
- Frontend Vitest: **87 passed** across 14 files; TypeScript/Vite/Electron production build succeeded. Vite reports a non-fatal bundle size warning.
- Renderer working-set ranges across sampled physical matrix windows: A 173.9–210.2 MiB, B 201.9–250.4 MiB, C 177.0–210.4 MiB, D 169.5–200.9 MiB. No uncaught renderer page errors across the four phases. This is not a whole-system RAM benchmark or a claim of indefinite leak freedom.
- The 280-file repaired source manifest matched the final source bytes exactly before the post-test build; the earlier pre-guard candidate and later repaired candidate are not conflated.
- Offline real-Electron/real-backend replay E2E: **22 passed** (1.1 min), including mode transactions, negative VOLT, invalid cells, CRC recovery, dynamic rows 1–8, mixed row units, battery last-good, resize and preload/sidecar. This supplements but does not replace the physical matrix.
