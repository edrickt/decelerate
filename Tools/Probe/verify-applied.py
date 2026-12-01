#!/usr/bin/env python3
"""Read-only proof that Decelerate's curves are attached to the live HID services.

Why this exists
---------------
A pointer/scroll curve is written per HID *service* (`UserPointerAccelCurvesKey`)
and cached by that service's filter instance. macOS replaces pointer services
without telling anyone: the built-in trackpad gets a new one on every wake from
idle, sleep/wake does it for every device, and WindowServer re-creates them after
a session change. A replacement drops the curve, the HID parameters stay exactly
as Decelerate wrote them, and the pointer silently reverts to macOS acceleration
while the app still reports the settings as applied. The property cannot be read
back, so the only ground truth is Apple's own filter log in WindowServer.

This script compares what the app should have installed (its stored preferences)
with the live services and the filter log. It is the regression check for the
"deceleration and speed stopped working" class of bug; run it after touching the
apply path, the HID layer, or the wake/attach/watchdog triggers.

Usage
-----
    python3 Tools/Probe/verify-applied.py                # last 180 minutes
    python3 Tools/Probe/verify-applied.py --minutes 30   # shorter log window
    python3 Tools/Probe/verify-applied.py --verbose
    python3 Tools/Probe/verify-applied.py --self-test    # offline check of the verdicts

Exit codes
----------
    0  every shaping class is attached to the live services
    1  a class is shaping but the live service has no curve (the bug); this wins
       over an inconclusive class, so a real failure is never masked
    2  inconclusive: no log evidence for a live service, or preferences/probe
       are missing

Read-only: it never writes HID state. Build the probe first with
`./Tools/Probe/build.sh`.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
from collections.abc import Callable

# Reads one live HID parameter by key, or None when it cannot be read.
ParamReader = Callable[[str], "int | None"]

DOMAIN = "com.decelerate.app"
PROBE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "hidprobe")

INIT_RE = re.compile(r"\[(\d+)\] Acceleration key:HID\w+ value:-?\d+ apply:no client:\(null\)")
# A written curve renders as `value:(` followed by the array contents; clearing it
# (restore, or back to native) writes an empty array, rendered as
# `value:(\n) apply:yes`. The two must be told apart, otherwise a cleared curve
# looks attached.
INSTALL_RES = {
    "pointer": re.compile(r"\[(\d+)\] Acceleration key:UserPointerAccelCurvesKey value:\(\s*\{"),
    "scroll": re.compile(r"\[(\d+)\] Acceleration key:UserScrollAccelCurvesKey value:\(\s*\{"),
}
CLEAR_RES = {
    "pointer": re.compile(r"\[(\d+)\] Acceleration key:UserPointerAccelCurvesKey value:\(\s*\)"),
    "scroll": re.compile(r"\[(\d+)\] Acceleration key:UserScrollAccelCurvesKey value:\(\s*\)"),
}

# Parameter keys each class shapes (mirrors AccelerationController).
POINTER_KEYS = {
    "trackpad": ["HIDTrackpadAcceleration"],
    "mouse": ["HIDMouseAcceleration", "HIDPointerAcceleration"],
}
SCROLL_KEYS = {
    "trackpad": ["HIDTrackpadScrollAcceleration"],
    "mouse": ["HIDMouseScrollAcceleration"],
}
FALLBACK_ORIGINALS = {
    "HIDTrackpadAcceleration": 131_072,
    "HIDMouseAcceleration": 45_056,
    "HIDPointerAcceleration": 45_056,
    "HIDTrackpadScrollAcceleration": 20_480,
    "HIDMouseScrollAcceleration": 20_480,
}
# Must mirror `CategoryPreferences()` in Decelerate/Core/PointerSettings.swift. The
# app does not write `pointer.*` until the user moves a slider, so a fresh install
# has no stored preference at all and these defaults are what is actually applied.
CATEGORY_DEFAULTS = {
    "amount": 0.5,
    "speed": 1.5,
    "scroll_amount": 1.0,
    "scroll_speed": 1.0,
    "invert": False,
}


def run(command: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True)


def exported_preferences() -> dict:
    """The app's preferences, with the JSON payloads decoded."""
    result = run(["defaults", "export", DOMAIN, "-"])
    if result.returncode != 0 or not result.stdout:
        return {}
    try:
        raw = plistlib.loads(result.stdout.encode("utf-8", "surrogateescape"))
    except Exception:
        return {}
    preferences = {}
    for key, value in raw.items():
        if isinstance(value, (bytes, bytearray)):
            decoded = decode_preference_payload(value)
            if decoded is None:
                continue
            value = decoded
        preferences[key] = value
    return preferences


def decode_preference_payload(value: bytes | bytearray) -> dict | None:
    """One stored JSON blob, or None when it is not a readable payload."""
    try:
        decoded = json.loads(bytes(value).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return decoded if isinstance(decoded, dict) else None


def live_services() -> list[dict]:
    if not os.path.exists(PROBE):
        print(f"missing {PROBE}; run ./Tools/Probe/build.sh", file=sys.stderr)
        raise SystemExit(2)
    result = run([PROBE, "pointers"])
    if result.returncode != 0:
        print(result.stderr.strip() or "hidprobe pointers failed", file=sys.stderr)
        raise SystemExit(2)
    services = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 2 or not fields[1].startswith("0x"):
            continue
        services.append({
            "class": fields[0],
            "id": int(fields[1], 16),
            "hex": fields[1],
            "pointer_curves": "curves=yes" in fields,
            "scroll_curves": "scrollcurves=yes" in fields,
        })
    return services


def live_parameter(key: str) -> int | None:
    result = run([PROBE, "param-get", key])
    match = re.search(r"raw=(-?\d+)", result.stdout)
    return int(match.group(1)) if match else None


def filter_events(minutes: int) -> dict[int, dict]:
    """Ordering of the filter's own log entries per service registry ID."""
    result = run([
        "log", "show", "--last", f"{minutes}m",
        # The default style (not --style compact) is the one that prints the
        # filter name; requiring it keeps unrelated ioHID log lines out.
        "--predicate", 'process == "WindowServer" AND subsystem == "com.apple.iohid"',
    ])
    events: dict[int, dict] = {}
    text = result.stdout
    for match in INIT_RE.finditer(text):
        events.setdefault(int(match.group(1)), {})["init"] = match.start()
    for kind in ("pointer", "scroll"):
        for state, pattern in (("installed", INSTALL_RES[kind]), ("cleared", CLEAR_RES[kind])):
            for match in pattern.finditer(text):
                entry = events.setdefault(int(match.group(1)), {})
                previous = entry.get(kind)
                if previous is None or match.start() > previous[0]:
                    entry[kind] = (match.start(), state)
    return events


def categories(preferences: dict) -> dict[str, dict]:
    """Per-class preferences, defaulted the way CategoryPreferences defaults.

    The defaults matter: `AppState` starts from `CategoryPreferences()` and only
    writes a class to UserDefaults when the user changes it, so a fresh install
    has no `pointer.*` key while the app is already shaping 50 % at 1.5x. Using
    1.0/1.0 here made the probe report "nothing is being shaped" for exactly the
    default configuration.
    """
    result = {}
    for pointer_class in ("trackpad", "mouse"):
        stored = preferences.get(f"pointer.{pointer_class}")
        stored = stored if isinstance(stored, dict) else {}
        result[pointer_class] = {
            "amount": float(stored.get("accelerationAmount", CATEGORY_DEFAULTS["amount"])),
            "speed": float(stored.get("speedMultiplier", CATEGORY_DEFAULTS["speed"])),
            "scroll_amount": float(
                stored.get("scrollAccelerationAmount", CATEGORY_DEFAULTS["scroll_amount"])
            ),
            "scroll_speed": float(
                stored.get("scrollSpeedMultiplier", CATEGORY_DEFAULTS["scroll_speed"])
            ),
            "invert": bool(stored.get("invertScroll", CATEGORY_DEFAULTS["invert"])),
        }
    return result


def shapes_pointer(category: dict) -> bool:
    return category["amount"] < 0.995 or abs(category["speed"] - 1.0) >= 0.01


def shapes_scroll(category: dict) -> bool:
    return (
        category["scroll_amount"] < 0.995
        or abs(category["scroll_speed"] - 1.0) >= 0.01
        or category["invert"]
    )


def curve_missing(services: list[dict], events: dict, kind: str) -> tuple[list[dict], bool]:
    """Services with no curve evidence, and whether the log is simply too short."""
    missing, unknown = [], False
    for service in services:
        service_events = events.get(service["id"], {})
        curve = service_events.get(kind)
        init = service_events.get("init")
        if curve is not None:
            offset, state = curve
            if state == "installed" and (init is None or offset > init):
                continue
        elif init is None:
            unknown = True
            continue
        missing.append(service)
    return missing, unknown


def missing_reason(service: dict, events: dict, kind: str) -> str:
    service_events = events.get(service["id"], {})
    curve = service_events.get(kind)
    if curve is not None:
        if curve[1] == "cleared":
            return "curve was cleared (restore or native)"
        return "curve written before this service instance existed"
    return "no curve ever written for this service"


def check_pointer(
    pointer_class: str,
    category: dict,
    services: list[dict],
    events: dict,
    originals: dict,
    param_reader: ParamReader | None = None,
) -> tuple[str, str]:
    param_reader = param_reader or live_parameter
    missing, unknown = curve_missing(services, events, "pointer")
    if not missing and not unknown:
        return "ok", "curve attached to " + ", ".join(s["hex"] for s in services)
    # The table route shapes by scaling the acceleration index instead of
    # installing a curve, and only applies to services without parametric curves.
    # It is checked before the log-history verdict: the scaled index proves the
    # shaping even when no filter log line for this service survived the window.
    if all(service["pointer_curves"] is False for service in services):
        for key in POINTER_KEYS[pointer_class]:
            live = param_reader(key)
            base = originals.get(key, FALLBACK_ORIGINALS.get(key, 0))
            # The app only ever scales the index down, so a value above the base
            # is not evidence of its work.
            if live is not None and base and live < base:
                return "ok", f"index scaled {key}={live} (base {base}): table route"
        # Speed cannot be applied on the table path (the user curve that would
        # carry it would replace the table's own interpolation). The app
        # documents this, so a shaped class with nothing scaled is only a real
        # failure when the acceleration amount asked for a scaled index.
        if category["amount"] >= 0.995 and abs(category["speed"] - 1.0) >= 0.01:
            return "ok", "table-only device: Speed is inert at 100% (documented)"
    if unknown:
        return "unknown", "no filter log history for " + ", ".join(s["hex"] for s in services)
    detail = "; ".join(f"{s['hex']}: {missing_reason(s, events, 'pointer')}" for s in missing)
    return "fail", detail


def check_scroll(
    pointer_class: str,
    category: dict,
    services: list[dict],
    events: dict,
    originals: dict,
    param_reader: ParamReader | None = None,
) -> tuple[str, str]:
    param_reader = param_reader or live_parameter
    missing, unknown = curve_missing(services, events, "scroll")
    if not missing and not unknown:
        return "ok", "scroll curve attached to " + ", ".join(s["hex"] for s in services)
    if unknown:
        return "unknown", "no filter log history for " + ", ".join(s["hex"] for s in services)
    # Mirrors applyScroll: without native scroll curves, a plain amount at 1x
    # with no inversion uses the scaled index instead of a curve.
    table_route = (
        all(service["scroll_curves"] is False for service in services)
        and abs(category["scroll_speed"] - 1.0) < 0.01
        and not category["invert"]
        and category["scroll_amount"] < 0.995
    )
    if table_route:
        for key in SCROLL_KEYS[pointer_class]:
            live = param_reader(key)
            base = originals.get(key, FALLBACK_ORIGINALS.get(key, 0))
            if live is not None and base and live < base:
                return "ok", f"scroll index scaled {key}={live} (base {base})"
    detail = "; ".join(f"{s['hex']}: {missing_reason(s, events, 'scroll')}" for s in missing)
    return "fail", detail


def verdict_for(statuses: list[str]) -> int:
    """Exit code for the per-class verdicts: a real failure is never masked.

    "fail" has to dominate "unknown": reporting INCONCLUSIVE (2) when one class
    definitely lost its shaping is how this check used to hide the silent-revert
    bug it exists to detect. The precedence is explicit rather than a numeric
    maximum, because the exit codes are not ordered (2 > 1, yet 1 is the more
    severe verdict).
    """
    if any(status == "fail" for status in statuses):
        return 1
    if any(status == "unknown" for status in statuses):
        return 2
    return 0


def run_self_test() -> int:
    """Offline assertions over the verdict logic. No HID, log or defaults access.

    The probe is the project's only regression check, so its own decisions need a
    check that does not depend on the machine's live state: the exit-code
    precedence (a confirmed failure must not be masked by an inconclusive class)
    and the table-route interpretation are easy to break while editing.
    """
    failures: list[str] = []

    def expect(name: str, actual: object, expected: object) -> None:
        if actual != expected:
            failures.append(f"{name}: expected {expected!r}, got {actual!r}")

    def service(hex_id: str, pointer_curves: bool = False, scroll_curves: bool = False) -> dict:
        return {
            "class": "mouse",
            "id": int(hex_id, 16),
            "hex": hex_id,
            "pointer_curves": pointer_curves,
            "scroll_curves": scroll_curves,
        }

    def history(hex_id: str, kind: str | None = None, state: str = "installed") -> dict:
        """Log evidence for one service: the init line always, a curve only when asked."""
        entry: dict = {"init": 1}
        if kind is not None:
            entry[kind] = (5, state)
        return {int(hex_id, 16): entry}

    def category(**overrides: object) -> dict:
        result = dict(CATEGORY_DEFAULTS)
        result.update(overrides)
        return result

    def reader(scaled: bool):
        """Live parameter reader keyed by the real key, order-aware like the app."""

        def read(key: str) -> int | None:
            fallback = FALLBACK_ORIGINALS.get(key, 0)
            return fallback // 2 if scaled else fallback

        return read

    # 1. A curve written after the service existed proves the shaping.
    curved = service("0x10", pointer_curves=True)
    expect(
        "attached curve",
        check_pointer(
            "mouse", category(), [curved], history("0x10", kind="pointer"), {}, reader(scaled=False)
        )[0],
        "ok",
    )

    # 2. A fail plus an unrelated unknown is still a failure.
    expect("fail dominates unknown", verdict_for(["fail", "unknown"]), 1)
    expect("fail plus ok", verdict_for(["ok", "fail"]), 1)

    # 3. Only unknown history is inconclusive.
    table_only = service("0x11")
    expect("unknown only", verdict_for(["unknown"]), 2)
    expect(
        "no log history",
        check_pointer("mouse", category(amount=0.5), [table_only], {}, {}, lambda _: None)[0],
        "unknown",
    )

    # 4. Everything attached passes.
    expect("all ok", verdict_for(["ok", "ok"]), 0)
    expect("no classes", verdict_for([]), 0)

    # 5. A table-only device at an intermediate amount must have scaled the index.
    #    No curve is installed on that path, so the log only holds the init line.
    table_history = history("0x11")
    expect(
        "table route scaled",
        check_pointer("mouse", category(amount=0.5), [table_only], table_history, {}, reader(scaled=True))[0],
        "ok",
    )
    expect(
        "table route unscaled",
        check_pointer("mouse", category(amount=0.5), [table_only], table_history, {}, reader(scaled=False))[0],
        "fail",
    )

    # 6. Speed is inert on the table path at 100 %, which the app documents.
    expect(
        "table route inert speed",
        check_pointer(
            "mouse", category(amount=1.0, speed=1.5), [table_only], table_history, {}, reader(scaled=False)
        )[0],
        "ok",
    )

    # 7. Scroll: the table route applies at 1x without inversion, again with no curve.
    expect(
        "scroll table route",
        check_scroll(
            "mouse",
            category(scroll_amount=0.5),
            [table_only],
            history("0x11"),
            {},
            reader(scaled=True),
        )[0],
        "ok",
    )

    # 8. A cleared curve is a failure, not an attached one.
    expect(
        "cleared curve",
        check_pointer(
            "mouse",
            category(),
            [curved],
            history("0x10", kind="pointer", state="cleared"),
            {},
            reader(scaled=False),
        )[0],
        "fail",
    )

    if failures:
        for failure in failures:
            print(f"self-test FAILED: {failure}")
        return 1
    print("self-test: PASS (verdict precedence and table-route cases)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--minutes", type=int, default=180, help="filter log window in minutes (default 180)")
    parser.add_argument("--verbose", action="store_true", help="print per-service log evidence")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="check the verdict and table-route logic offline (no HID/log access)",
    )
    arguments = parser.parse_args()

    if arguments.self_test:
        return run_self_test()

    preferences = exported_preferences()
    if not preferences:
        print(f"no preferences for {DOMAIN}: is the app installed and has it run?", file=sys.stderr)
        return 2
    originals = preferences.get("system.accelerationOriginals")
    originals = originals if isinstance(originals, dict) else {}
    per_class = categories(preferences)

    if not any(shapes_pointer(c) or shapes_scroll(c) for c in per_class.values()):
        print("nothing is being shaped: Decelerate is at macOS defaults")
        return 0

    services = live_services()
    events = filter_events(arguments.minutes)
    app_running = run(["pgrep", "-f", "Decelerate.app/Contents/MacOS/Decelerate"]).returncode == 0

    print(f"live pointer services: {len(services)} | app running: {'yes' if app_running else 'NO'}")
    for service in services:
        print(
            f"  {service['hex']} {service['class']:8s} "
            f"pointer-curves={'yes' if service['pointer_curves'] else 'no '} "
            f"scroll-curves={'yes' if service['scroll_curves'] else 'no '}"
        )

    verdict_statuses: list[str] = []
    for pointer_class in ("trackpad", "mouse"):
        category = per_class[pointer_class]
        class_services = [service for service in services if service["class"] == pointer_class]
        for kind, shaping in (("pointer", shapes_pointer(category)), ("scroll", shapes_scroll(category))):
            if not shaping:
                print(f"{pointer_class} {kind:7s}: skip    set to macOS default")
                continue
            if not class_services:
                print(f"{pointer_class} {kind:7s}: skip    no device of this class attached")
                continue
            if kind == "pointer":
                status, detail = check_pointer(pointer_class, category, class_services, events, originals)
            else:
                status, detail = check_scroll(pointer_class, category, class_services, events, originals)
            print(f"{pointer_class} {kind:7s}: {status.upper():7s} {detail}")
            verdict_statuses.append(status)
            if arguments.verbose:
                for service in class_services:
                    print(f"    {service['hex']}: {events.get(service['id'], {})}")

    verdict = verdict_for(verdict_statuses)

    if verdict == 0:
        print("PASS: every shaped class is attached to the live HID services")
    elif verdict == 1:
        print("FAIL: a shaped class is not attached to its live HID service (the reported bug)")
    else:
        print("INCONCLUSIVE: not enough filter log history; rerun with a larger --minutes")
    if not app_running:
        print("note: the app is not running; installed curves survive until macOS replaces the service")
    return verdict


if __name__ == "__main__":
    sys.exit(main())
