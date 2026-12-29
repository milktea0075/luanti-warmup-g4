"""Read-only G4 audit export. Local evidence only, no raw commands or player data."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys

import r6

TW = timezone(timedelta(hours=8))
INSTANCE = re.compile(r"i-[0-9a-f]{17}")
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}")
HOST = ("StopInstances", "RebootInstances", "StartInstances", "TerminateInstances")
SOURCES = {"ec2.amazonaws.com": HOST + r6.CHANGES, "s3.amazonaws.com": r6.DELETE,
           "sns.amazonaws.com": ("DeleteTopic",),
           "monitoring.amazonaws.com": ("DeleteAlarms", "DisableAlarmActions", "EnableAlarmActions"),
           "cloudtrail.amazonaws.com": ("StopLogging",),
           "ssm.amazonaws.com": ("SendCommand", "StartSession")}
COLUMNS = ("time_tw", "event_id", "api", "result", "resource", "role_ref", "session_machine",
           "round", "team", "operator_to_review", "attribution", "assignment_ref", "login_ref",
           "request_ref", "command_ref", "version_ref")


def parse_time(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Time zone required")
    return dt.astimezone(TW)


def safe(value):
    return value if isinstance(value, str) and TOKEN.fullmatch(value) else ""


def roster(path):
    rows = []
    if not path:
        return rows
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            for k in ("round", "team", "operator", "assignment_ref", "login_ref"):
                if r[k] and not safe(r[k]):
                    raise ValueError(f"Use a code for {k}")
            r["start"] = parse_time(r["issued_at"])
            r["end"] = parse_time(r["returned_at"])
            if (not INSTANCE.fullmatch(r["instance"]) or r["end"] <= r["start"]
                    or not r["round"] or r["round"].lower() == "demo"):
                raise ValueError("Invalid handover or example row")
            rows.append(r)
    return rows


def assignment(rows, machine, when):
    # Preserve conflicts across rounds. Never infer a team from a tag or session suffix.
    active = [r for r in rows if machine and r["instance"] == machine and r["start"] <= when < r["end"]]
    if len(active) != 1:
        return {"attribution": "OVERLAP" if active else "UNVERIFIED"}
    r = active[0]
    if not r["assignment_ref"] or not r["team"]:
        return {"attribution": "UNVERIFIED"}
    out = dict(round=r["round"], team=r["team"], assignment_ref=r["assignment_ref"],
               attribution="ASSIGNED_ONLY")
    if r["login_ref"] and r["operator"]:
        out.update(login_ref=r["login_ref"], operator_to_review=r["operator"],
                   attribution="REVIEW_LOGIN")
    return out


def resource(e, c):
    src = e.get("eventSource")
    name = e.get("eventName")
    if (e.get("awsRegion") != r6.REGION or name not in SOURCES.get(src, ())
            or e.get("recipientAccountId") != c["account"]):
        return None
    p = e.get("requestParameters") or {}
    if not isinstance(p, dict):
        return None
    if name in r6.CHANGES:
        wrapped = p.get("ModifySecurityGroupRulesRequest")
        nested = wrapped.get("GroupId") if isinstance(wrapped, dict) else None
        return "game-sg" if c["group"] in (p.get("groupId"), nested) else None
    if name == "DeleteTopic":
        arn = f"arn:aws:sns:{r6.REGION}:{c['account']}:{r6.TOPIC}"
        return "alarms-topic" if p.get("topicArn") == arn else None
    if src == "monitoring.amazonaws.com":
        names = p.get("alarmNames")
        if isinstance(names, dict):
            names = names.get("member")
        if isinstance(names, list) and any(isinstance(a, str) and a.startswith("luanti-g4-")
                                           for a in names):
            return "g4-alarm"
        return None
    if name == "StopLogging":
        arn = f"arn:aws:cloudtrail:{r6.REGION}:{c['account']}:trail/{r6.TRAIL}"
        return "g4-trail" if p.get("name") in (r6.TRAIL, arn) else None
    if name in r6.DELETE:
        if p.get("bucketName") != c["bucket"] or e.get("eventCategory") != "Data":
            return None
        key = p.get("key", "")
        if name == "DeleteObjects":
            return "batch-review"
        if key == "world/world.tar.gz":
            return "world"
        return "test" if key.startswith("test/") else "other-object"
    if name in HOST:
        ids = [i.get("instanceId") for i in (p.get("instancesSet") or {}).get("items", [])]
        return "server" if c["instance"] in ids else None
    if name == "StartSession":
        return "server" if p.get("target") == c["instance"] else None
    ids = list(p.get("instanceIds") or [])
    for target in p.get("targets") or []:
        if target.get("key") in {"InstanceIds", "instanceIds"}:
            ids.extend(target.get("values", []))
    return "server" if c["instance"] in ids else None


def records(events, c, rows, start, end):
    result = {}
    for e in events:
        target = resource(e, c)
        if not target:
            continue
        when = parse_time(e["eventTime"])
        if not start <= when < end:
            continue
        eid = safe(e.get("eventID"))
        if not eid:
            raise ValueError("Missing eventID")
        who = e.get("userIdentity") or {}
        issuer = (who.get("sessionContext") or {}).get("sessionIssuer") or {}
        suffix = str(who.get("principalId") or "").rsplit(":", 1)[-1]
        machine = suffix if who.get("type") == "AssumedRole" and INSTANCE.fullmatch(suffix) else ""
        cmd = (e.get("responseElements") or {}).get("command") or {}
        v = (e.get("requestParameters") or {}).get("versionId")
        line = dict(time_tw=when.isoformat(), event_id=eid, api=e["eventName"],
                    result="API_ERROR" if e.get("errorCode") or e.get("errorMessage") else "REQUEST_ONLY",
                    resource=target, role_ref=safe(issuer.get("userName")), session_machine=machine,
                    request_ref=safe(e.get("requestID")), command_ref=safe(cmd.get("commandId")),
                    version_ref=safe(v) if not v or safe(v) else "SEE_ORIGINAL",
                    **assignment(rows, machine, when))
        if eid in result and result[eid] != line:
            raise ValueError("Conflicting eventID")
        result[eid] = line
    return sorted(result.values(), key=lambda r: (parse_time(r["time_tw"]), r["event_id"]))


def fetch(logs, start, end):
    # Widen the log timestamp window for delayed delivery, then filter on eventTime.
    lower = int((start - timedelta(minutes=15)).timestamp() * 1000)
    upper = int((end + timedelta(minutes=30)).timestamp() * 1000)
    names = [name for group in SOURCES.values() for name in group]
    expr = "{ " + " || ".join(f'($.eventName = "{name}")' for name in names) + " }"
    for entry in r6.pages(logs, "filter_log_events", "events", logGroupName=r6.AUDIT,
                          startTime=lower, endTime=upper, filterPattern=expr):
        yield json.loads(entry["message"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", default=r6.CFG)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--roster")
    p.add_argument("--out", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--cloud", action="store_true")
    group.add_argument("--input", help="Local CloudTrail JSON with Records[]")
    args = p.parse_args()
    start, end = map(parse_time, (args.start, args.end))
    if not timedelta(0) < end - start <= timedelta(hours=8):
        raise ValueError("Choose a positive window of at most eight hours")
    dest = Path(args.out).resolve()
    if dest.parent != Path(".private").resolve() or dest.suffix != ".csv" or dest.exists():
        raise ValueError("Use a fresh CSV under .private")
    c = r6.config(args.config)
    checkout = roster(args.roster)
    if args.cloud:
        data = fetch(r6.connect(c)("logs"), start, end)
    else:
        data = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))["Records"]
    lines = records(data, c, checkout, start, end)
    if not lines:
        sys.exit("REVIEW: no matching records. Check source, window, delivery and filters.")
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    with dest.open("x", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(lines)
    print(f"{len(lines)} unique API events. Review raw evidence before assigning people or impact.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("STOP " + type(exc).__name__ + " · check inputs, access and output path")
