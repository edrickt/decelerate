# decelerate — correctness audit and fixes (2026-12-01)

> **Status: fixed in 1.5.2.** The findings below were reported, fixed in this working tree, and
> verified with the project's real compiler and its probes. Two prior audits
> (`docs/audits/2026-11-12-code-quality-audit.md`, `2026-11-24-code-quality-audit.md`) were
> report-only; this one carries the fixes.

## Baseline

| | |
|---|---|
| Repository | `/Users/etm1air/Files/Github/decelerate` |
| Commit audited | `9329287` on `main` ("Release 1.5.1: audit remediation (1.5.1)"), tree clean at audit start |
| Fixes released in | 1.5.2, tag `v1.5.2` (`336a97f`) |
| Build | `./Scripts/build.sh` (Debug) and `./Scripts/build.sh Release` → exit 0. Only `xcodebuild: WARNING: Using the first of multiple matching destinations`; no `warning:` lines. Whole-module `swiftc -parse-as-library -typecheck` over all 18 Swift files → 0 errors, 0 warnings |
| Test target | **None.** `xcodebuild -list` reports one target, two configurations, one scheme, no XCTest files |
| LOC in scope | 4,331 Swift lines under `Decelerate/` (18 files), plus `Scripts/` and `Tools/Probe/` |
| Live session | macOS 26 on Apple silicon. The app's stored settings at audit time: trackpad 25.3 % / 1.797×, mouse 20.2 % / 1.503×, mouse scroll 0 % / 1.503× inverted, mouse absent from the HID event system. The audit launched and quit the app to exercise the quit path and `verify-applied.py`; the parameters were identical before and after (`check-state.py` diff empty) |

## Scope and method

Read in full: `AGENTS.md`, `docs/agents/codebase-map.md` (its `Don't read` set respected: no
`build/`, `build-ui/`, `dist/`, `Tools/Probe/bin/`, `Tools/Probe/out/`), `README.md`, both prior
audits, every file under `Decelerate/App`, `Decelerate/Core`, `Decelerate/UI` (18 Swift files),
`Scripts/build.sh`, `Scripts/install.sh`, `Scripts/windowshot.swift`,
`Tools/Probe/verify-applied.py`, `check-state.py`, `filterlog.sh`, `Tools/Probe/build.sh`,
`Tools/Probe/README.md`, `Tools/Probe/PointerAccelerationController.swift`, and the mechanism
sections of `Notes/acceleration-research.md` and `Notes/acceleration-amount-research.md`.

Verification is build + manual run + the probes, as for the prior audits. The runtime checks were
all run on this machine; the two states that need different hardware are called out as such.

## Fixed

| # | Defect | Where (before the fix) | Fix |
|---|---|---|---|
| A1 | The applied-state watchdog created a fresh `IOHIDEventSystemClient` and enumerated every 2 s whenever the last accepted apply shaped no services (no pointer device attached, or every class native), and again every 2 s after the retry window closed on a failing apply. That is a ~100 ms main-thread stall per tick, indefinitely. | `Core/AccelerationController.swift` `verifyAppliedServices`, `shapedServicesStillPresent` | The gate switches on the shaped fingerprint: a non-empty set keeps the cheap IORegistry check, an empty set re-enumerates only on the scheduled 60 s sweep, and `nil` (no accepted apply yet) waits out `watchdogFailureBackoff` (30 s) so the retry series owns the repair. App activation (`reason != nil`) still forces one check. A `watchdog: enumerating (shaped=…)` debug line makes the decision observable. |
| A2 | A restore read "the event system enumerated no services" as "nothing to clear". With a shaped fingerprint that is the dead-client state, not a Mac without devices: a cached user curve could survive quit, the app reported success, and the persisted snapshot that could repair it was deleted. | `Core/AccelerationController.swift` `restoreSystemState` | An empty enumeration with a non-empty `appliedFingerprint` marks the restore rejected (and logs it), so the snapshot and last-written marks are kept for the next launch. The parameter writes still run. |
| A3 | When no trustworthy original existed the app wrote a hard-coded guess (2.0 / 0.6875 / 0.3125) instead of the live value it had just read. A tracking speed outside 0.125…3.0 (set by a script, a managed profile or a backup restore) was overwritten, then "restored" as the guess on quit. | `Core/AccelerationController.swift` `init`, `originalValue`, `scrollOriginalValue`, `captureOriginalsIfNeeded`, `captureScrollOriginalsIfNeeded` | Two validation levels: persisted snapshots keep the strict `isPlausibleOriginal` window (the v1.2 corruption came from stored data), a *live* read is accepted from 512 up (`isUsableLiveOriginal`). Live reads outrank the fallback in both resolution functions, and `init` no longer seeds the fallback. The guess survives only when the parameter cannot be read, is 0, or holds the negative sentinel. |
| A4 | A stored `invertScroll` of `true` for the trackpad was honored even though only the mouse card offers the toggle: trackpad scrolling was inverted with no UI to undo it. | `Core/AccelerationController.swift` `applyScroll`, `Core/PreferencesStore.swift` `load` | `applyScroll` only inverts for `.mouse`, and `load` normalizes the trackpad value to `false` (the stored blob is left untouched). |
| B1 | In the regression probe, a confirmed FAIL was overwritten by any later "unknown" verdict, so exit 2 (inconclusive) masked the silent-revert bug the probe exists to detect. | `Tools/Probe/verify-applied.py` verdict loop | `verdict_for(statuses)` gives fail strict precedence over unknown, which dominates nothing. When the probe was first changed, a numeric `max()` reproduced the same bug — the new `--self-test` caught it. |
| B2 | The probe defaulted missing class preferences to 1.0/1.0, but `CategoryPreferences` defaults to 0.5/1.5 and the app only writes `pointer.*` once a slider moves. A default install was reported as "nothing is being shaped: Decelerate is at macOS defaults" and exited 0 while the app was shaping 50 % at 1.5×. | `Tools/Probe/verify-applied.py` `categories` | `CATEGORY_DEFAULTS` mirrors `CategoryPreferences()` and points at `Decelerate/Core/PointerSettings.swift` as the source of truth. |
| B3 | The probe reported FAIL for the documented table-only Speed limitation, and INCONCLUSIVE for table-only devices whose services predate the log window even though the scaled index proves the shaping. | `Tools/Probe/verify-applied.py` `check_pointer` | The table route is checked before the log-history verdict, requires `live < base` (the app only scales down), and reports `ok` with "Speed is inert at 100% (documented)" when nothing was scaled but the amount is native and the speed is not 1×. `check_pointer`/`check_scroll` take an injectable `param_reader`; `--self-test` exercises the verdict precedence and table-route cases offline. |
| C1 | Dead or unreachable code, and a wrong formula in a doc comment. | `serviceSummary`, `PreferencesStore.onboardingDone`, an unreachable `classServices.isEmpty` check in the 0 % branch of `performApply`, the `gain(v)` formula in `AccelerationCurveBuilder` | Deleted the dead members and the unreachable check; corrected the formula to `GL + (GP·v)² + (GC·v)³ + (GQ·v)⁴` with a note on why the speed factors differ per coefficient. |
| C2 | `Tools/Probe/PointerAccelerationController.swift` was presented as a drop-in controller, stated that "Decelerate uses negative values instead", and was typechecked by `Tools/Probe/build.sh` — all while the shipping app never writes the sentinel. | that file's header, `Tools/Probe/README.md`, `Notes/acceleration-research.md` §1 | Header rewritten as an explicit HISTORICAL reference to the parameter-connect layer, with pointers to `Notes/acceleration-amount-research.md` §13 and the real controller. The README row and the research note now say the same. |

## Checked and clean

- **Curve math.** The blend and speed scaling in `AccelerationCurveBuilder` match the derivation
  in `Notes/acceleration-amount-research.md` §4/§12: `GL' = 1 + f(GL−1)`, `GP' = √f·GP`,
  `GC' = ∛f·GC`, `GQ' = ⁴√f·GQ`, then `s, √s, ∛s, ⁴√s`, which makes `gain'(v) = s·gain(v)`
  exactly. `f ≤ 0.005` becomes the constant-gain curve on purpose.
- **Write ordering.** Parameters are written before the per-service curve in `performApply` (all
  four branches) and in `applyScroll`, which keeps a parameter write from dropping a freshly
  cached curve. `clearOverrides` is never called on a service about to receive a curve.
- **Per-service routing.** A class may hold curve-capable and table-only services at once; the
  decision is per service, the shared parameter is not index-scaled when any service has curves,
  and the trackpad is never index-scaled (`unresolved` retries instead).
- **Snapshot fencing.** `lastWritten` is checked before a live value is adopted, a rejected write
  records the value that is actually live, and `com.apple.*.scaling` outranks the snapshot. Index
  scaling cannot compound across applies.
- **Scroll class isolation.** Services are routed by their own `HIDScrollAccelerationType`, only
  the type-specific parameter key is shaped, and the machine-wide `HIDScrollAcceleration` is
  never written.
- **Concurrency.** `AppState` and `AccelerationController` are `@MainActor`; observer and device
  callbacks bounce through `OnMain`; no HID call is made off the main actor.
- **Preference decoding.** `CategoryPreferences.init(from:)` decodes each field independently and
  clamps every range, so one bad field no longer discards the blob and a future build cannot push
  out-of-range values into the HID path.
- **Quit path.** `prepareForTermination` sets `isTerminating` before teardown, and the restore
  clears the event-system curves before touching the parameter connection.

## Accepted residuals

- **Speed is inert on table-only devices** except at exactly 0 %, where the constant-gain curve is
  installed. Those devices are shaped by scaling the classic acceleration index, and the user
  curve that carries a speed replaces the table interpolation it relies on. Documented in
  `README.md` and `Notes/acceleration-amount-research.md` §13; the UI still shows the Speed
  control for those devices.
- **The hard-coded fallback** remains the last resort when the parameter cannot be read, is 0, or
  holds the negative sentinel. A positive value is required for a user curve to take effect, so it
  cannot simply be skipped; the audit narrowed its use to those three cases.
- **Permission stubs.** `needsPermission`, `refreshPermissionStatus` and `requestPermissionIfNeeded`
  are unused but kept for API stability. There is no TCC permission, event tap or entitlement.
- **No unit-test target.** The probe's `--self-test` covers the verdict logic offline; everything
  else is build + manual run + the probes.

## Verification performed

| Check | Command | Result |
|---|---|---|
| Project build | `./Scripts/build.sh` | `Built dist/Decelerate.app (Debug)` |
| Whole-module typecheck | `swiftc -parse-as-library -typecheck … Decelerate/**/*.swift` | 0 errors, 0 warnings |
| Probe tools | `./Tools/Probe/build.sh` | hidprobe, tapmeasure and the historical reference typecheck |
| Probe logic | `python3 Tools/Probe/verify-applied.py --self-test` | PASS |
| Quit path | `DECELERATE_DEBUG=1 … --quit-after 6`, `check-state.py` before/after | restored; diff empty |
| Live shaping | `python3 Tools/Probe/verify-applied.py` with the app running | `trackpad pointer: OK`, exit 0 |
| Default install (B2) | `pointer.*` keys deleted, app launched | probe checks the shaping instead of reporting "nothing is being shaped" |
| Watchdog cost (A1) | `DECELERATE_DEBUG=1`, 20 s at 50 %/1.5× | 0 `watchdog: enumerating` lines |
| Sweep cadence (A1) | same, 70 s | exactly 1 enumeration (60 s sweep) |
| Startup re-apply | `DECELERATE_DEBUG=1`, 20 s | 3 environment re-applies at launch, then quiet; no loop |

**Not run:** the empty/nil watchdog branches need a Mac with no pointer service (they are the two
other arms of the same `switch`, verified by review); `--restore-defaults` shares
`restoreSystemState()` with the quit path that was verified; a real device replacement was not
staged during the audit (the startup log shows the environment-change path still re-applies).

## Note for diagnostic readers

Do not trust single-file Swift diagnostics from an LSP on this project. It uses a
filesystem-synchronized Xcode group and has no compile database or `xcode-build-server`, so a
per-file SourceKit analysis reports every same-module symbol as missing (`DebugLog`,
`HIDPropertyKey`, `PointerClass`, `HIDCurveKey`, …) on any file that is touched. The authoritative
checks are `./Scripts/build.sh` and the whole-module `swiftc -typecheck` command above; both are
clean.
