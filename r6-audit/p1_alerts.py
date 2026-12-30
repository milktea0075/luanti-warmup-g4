"""G4. Check two existing alarms. Explicit --enable only, no synthetic alarm or SNS publish."""
import argparse

import r6

NAMES = ("luanti-g4-external-udp-down", "luanti-g4-backup-delete")


def alarms(cw, topic):
    items = cw.describe_alarms(AlarmNames=list(NAMES))["MetricAlarms"]
    if len(items) != len(NAMES) or {a["AlarmName"] for a in items} != set(NAMES):
        raise ValueError("missing alarm")
    if any(a["AlarmActions"] != [topic] or a.get("OKActions") or
           a.get("InsufficientDataActions") for a in items):
        raise ValueError("action mismatch")
    return {a["AlarmName"]: (a["ActionsEnabled"], a["StateValue"]) for a in items}


def check(cw, topic, enable=False):
    state = alarms(cw, topic)
    off = [n for n in NAMES if not state[n][0]]
    if off and enable:
        cw.enable_alarm_actions(AlarmNames=off)
        state = alarms(cw, topic)
    return state


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--config", default=r6.CFG)
    args = parser.parse_args()
    cfg = r6.config(args.config)
    if not cfg["account"].endswith("3895"):
        raise SystemExit("course account only")
    client = r6.connect(cfg)
    topic = f"arn:aws:sns:{r6.REGION}:{cfg['account']}:{r6.TOPIC}"
    state = check(client("cloudwatch"), topic, args.enable)
    for n, (enabled, status) in state.items():
        print(n, "actions enabled" if enabled else "disabled", status)
    raise SystemExit(0 if all(v[0] for v in state.values()) else 1)
