"""R6 local cross-checks. R5 owns the probe. R1 owns closure. No AWS writes."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sys
import time

import l5_core
import l5_log as log
import l5_snapshot as snap
import r6

PRIVATE = Path(__file__).resolve().parent / ".private"
REVIEW = "REVIEW"
ROLES = {
    "game_instance": "R2", "network_interface": "R3", "security_groups": "R3",
    "udp30000_sources": "R3", "world_mount": "R2/R4", "world_id": "R2/R4",
    "container_image": "R2", "backup_versioning": "R4", "monitor_routes": "R5/R6",
    "vpc": "R3", "elastic_ip": "R3", "nacl": "R3", "ingress": "R3", "guard_mode": "R3/R6",
}


def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def epoch(proof, val):
    try:
        return proof.moment(val) if isinstance(val, str) else None
    except (ValueError, OverflowError, OSError):
        return None


def fresh(data, sid, now, proof, limit):
    at = epoch(proof, data.get("at"))
    return data.get("session") == sid and at is not None and 0 <= now - at <= limit


def backup_state(age):
    if age is None or age < 0:
        return "backup_unknown"
    if age > 600:
        return "backup_stale"
    if age > 360:
        return "backup_warning"
    return "recent"


def drift(proof, baseline, config):
    diff = proof.drift(baseline, config)
    for name in snap.EXTRA:
        a, b = baseline.get(name), config.get(name)
        if not all(isinstance(s, str) and s.strip() for s in (a, b)):
            diff["unknown"].append(name)
        elif a != b:
            diff["changed"].append(name)
    return sorted(diff["changed"]), sorted(diff["unknown"])


def blank_forms(path, sid, proof):
    expected = {k: [] if k in proof.ARRAYS else "" for k in (*proof.FIELDS, *snap.EXTRA)}
    guest = {k: expected[k] for k in snap.GUEST}
    checks = dict(docker=None, listening=None, network_ok=None, original_player=None,
                  world_ok=None, progress_ok=None, restore_test=None,
                  primary_monitor=None, independent_monitor=None)
    snap.write_json(path / "baseline.json", dict(session=sid, approval_ref="", config=expected))
    snap.write_json(path / "team.json", dict(session=sid, at="", last_change="", config=guest,
                                             evidence_ref="", **checks))


def correlate(path, sid, proof, now, barrier=None):
    """Report each affected owner. No inference of an outage from missing evidence."""
    base = read(path / "baseline.json")
    cloud, team = read(path / "cloud.json"), read(path / "team.json")
    problems, needs = {}, []
    if not fresh(cloud, sid, now, proof, 150):
        cloud = {}
        problems["cloud_stale"] = ("P2", "R6")
    if not fresh(team, sid, now, proof, 300):
        team = {}
        needs.append("fresh_team_report")
    if (base.get("session") != sid or not isinstance(base.get("approval_ref"), str)
            or not log.CODE.fullmatch(base["approval_ref"])):
        base = {}
        problems["baseline_unverified"] = ("P2", "R1/R6")
    expected = base.get("config")
    actual = cloud.get("config")
    guest = team.get("config")
    config = dict(actual) if isinstance(actual, dict) else {}
    config.update({k: guest.get(k) if isinstance(guest, dict) else None for k in snap.GUEST})
    changed, unknown = drift(proof, expected if isinstance(expected, dict) else {}, config)
    for name in changed:
        problems["drift_" + name] = ("P2", ROLES[name])
    if unknown:
        needs.append("incomplete_settings")
    if cloud.get("unavailable") or any(k not in snap.GUEST for k in unknown):
        problems["cloud_incomplete"] = ("P2", "R6")
    if cloud.get("ec2") is False:
        problems["host_down"] = ("P2", "R2")
    elif cloud.get("ec2") is not True:
        needs.append("host_unknown")
    if config.get("backup_versioning") not in (None, "Enabled"):
        problems["check_versioning"] = ("P2", "R4")
    at = epoch(proof, cloud.get("backup_at"))
    age = None if at is None else now - at
    state = backup_state(age)
    if state != "recent":
        problems[state] = ("P3" if state == "backup_warning" else "P2", "R4")
    owners = {"docker": "R2", "listening": "R2", "network_ok": "R3",
              "original_player": "R2/R3/R5", "world_ok": "R2/R4", "progress_ok": "R4/R5",
              "restore_test": "R4", "primary_monitor": "R5", "independent_monitor": "R5/R6"}
    for field, owner in owners.items():
        if team.get(field) is False:
            problems["failed_" + field] = ("P2", owner)
        elif team.get(field) is not True:
            needs.append(field)
    routes = config.get("monitor_routes")
    if not isinstance(routes, list) or len({v.strip().casefold() for v in routes
                                            if isinstance(v, str) and v.strip()}) < 2:
        needs.append("two_distinct_routes")
    change = epoch(proof, team.get("last_change"))
    if change is not None and barrier is not None:
        change = max(change, barrier)
    if (change is None or change >= now or not team or not cloud
            or change >= min(epoch(proof, team["at"]), epoch(proof, cloud["at"]))):
        needs.append("post_change_evidence")
    ref = team.get("evidence_ref")
    if not isinstance(ref, str) or not log.CODE.fullmatch(ref):
        needs.append("evidence_ref")
    # Refreshing the same healthy readings must not restart observation.
    marker = snap.fingerprint([base, change, ref])
    detail = dict(backup=state, age_seconds=age, changed=changed, unknown=unknown, missing=needs)
    return problems, detail, marker, change


class Observer:
    def __init__(self, core, folder, key, started):
        self.auth, self.probe, self.proof = core
        self.order = self.probe.Continuity()
        self.folder, self.key, self.started = folder, key, started

    def check(self, now, after):
        p, problems, detail = self.probe, {}, {}
        ok, newest = False, None
        try:
            r = p.latest(self.folder, self.key)
            level, signal = p.watch_state(r, now, self.started)
            gap = self.order.check(self.folder, r, now)
            if gap:
                problems[gap] = ("P2", "R5/R6")
            if level != "INFO":
                owner = "R5/R6"
                if signal == "receipt_down":
                    owner = "R2/R3" if level == "P2" else "R5"
                if signal == "receipt_unknown" and r.get("reason") == "host_not_running":
                    owner = "R2/R5"
                problems[signal] = (level, owner)
            seq = r["seq"] if r else 0
            detail.update(receipt=signal, sequence=seq)
            if r is not None:
                newest = r["at"]
                rec = self.proof.recovery(self.folder, after if after is not None and after < now
                                          else min(self.started, now - 1), now, self.key)
                detail.update(recovery=rec["status"], missing_ids=rec["missing_ids"])
                if rec["failed_after_asof"] or rec["ignored_after_asof"]:
                    problems["check_time"] = ("P2", "R5/R6")
                ok = (rec["status"] in ("TWO_FRESH_ONLY", "OBSERVED_60S_ONLY")
                      and not rec["missing_ids"] and not problems and signal == "receipt_up")
        except self.auth.BadSignature:
            problems["bad_signature"] = ("P2", "R5/R6")
        except (OSError, ValueError, KeyError, TypeError, OverflowError, AttributeError, RecursionError):
            problems["invalid_receipt"] = ("P2", "R5/R6")
        return problems, detail, ok, newest


def evaluate(path, db, obs, now, full=True, relay=None):
    sid = obs.folder.name
    # The newest result or release is another lower bound, even with stale paperwork.
    barrier = db.execute("SELECT MAX(at) FROM log WHERE op LIKE 'result:%' OR op='manual:R1'").fetchone()[0]
    if full:
        problems, detail, marker, change = correlate(path, sid, obs.proof, now, barrier)
    else:
        problems, detail, marker, change = {}, {"missing": ["receipt_only"]}, "", None
    signals, watch, ok, latest = obs.check(now, change)
    problems.update(signals)
    detail.update(watch)
    with db:
        db.execute("UPDATE control SET highest=MAX(highest,?)", (obs.order.top,))
    ctrl = db.execute("SELECT * FROM control").fetchone()
    if ctrl["last_tick"] is not None and now < ctrl["last_tick"]:
        problems["clock_error"] = ("P2", "R6")
    if ctrl["held"]:
        detail["missing"].append("manual_hold")
    claims = list(db.execute("SELECT * FROM claim WHERE outcome!='ok'"))
    for row in claims:
        if row["outcome"] == "pending":
            detail["missing"].append("pending_" + row["resource"])
        else:
            problems["locked_" + row["resource"]] = ("P2", row["operator"] + "/R1")
    items = log.alerts(db, now, problems)
    if items:
        # An alert is durable before any notification attempt. Never retry a send blindly.
        print("PHONE READ-BACK", items, flush=True)
        if sys.stdout.isatty():
            print("\a", end="", flush=True)
        delivery = log.notify(items, relay)
        with db:
            for number, kind, _ in items:
                db.execute("UPDATE alarm SET delivery=? WHERE id=?", (delivery, number))
                db.execute("INSERT INTO log VALUES(NULL,?,?,?)",
                           (now, "notify:" + str(number) + ":" + kind, delivery))
        print("delivery", delivery, flush=True)
    ready = log.clear_for_review(db, now, marker, latest, ok and not problems and not detail["missing"])
    return dict(status="HANDOFF_TO_R1" if ready else REVIEW, problems=problems,
                pending_ack=log.pending(db), **detail)


def cycle(minutes, seconds, tick, timer=time.monotonic, sleep=time.sleep):
    end = timer() + minutes * 60
    while timer() < end:
        tick()
        sleep(max(0, min(seconds, end - timer())))


def watch(path, db, args, core):
    auth, probe, _ = core
    root = Path(args.root).resolve()
    folder = root / args.session
    key_file = Path(args.key).resolve()
    if (path.resolve().is_relative_to(root) or root.is_relative_to(path.resolve())
            or folder.resolve().parent != root):
        raise ValueError("Use an independent receipt root")
    auth.keep_key_out_of(key_file, root)
    key = auth.load_key(key_file)
    print("R6 | key fingerprint", auth.fingerprint(key), flush=True)
    print("Manual read-back required. Keep monitoring until the approved end.", flush=True)
    relay = log.mail_setup() if args.send_mail else None
    obs = Observer(core, folder, key, time.time())
    ctrl = db.execute("SELECT * FROM control").fetchone()
    obs.order.top = ctrl["highest"]
    # A new process cannot witness the time between this run and the last one.
    with db:
        db.execute("UPDATE control SET first_ok=NULL,marker=NULL")
    prev = None
    last = 0

    def tick():
        nonlocal prev, last
        stamp = time.time()
        report = evaluate(path, db, obs, stamp, args.full, relay)
        # Keep the display quiet between state changes, but repeat unacknowledged alerts.
        compared = {k: v for k, v in report.items() if k != "age_seconds"}
        if compared != prev or stamp - last >= 60:
            print(probe.timestamp(stamp), json.dumps(report, sort_keys=True), flush=True)
            prev, last = compared, stamp

    cycle(args.minutes, 5, tick)
    print("Monitoring ended. R1 manual review required.")
    if not args.full:
        return int(not prev or bool(prev["pending_ack"] or prev["problems"])
                   or not prev.get("sequence") or bool(prev.get("missing_ids")))
    return int(not prev or prev["status"] == REVIEW)


def poll(path, args):
    c = r6.config(args.config)
    client = r6.connect(c)

    failures = []

    def tick():
        data = snap.collect(c, client, args.session)
        if data["unavailable"]:
            failures.append(data["at"])
        snap.write_json(path / "cloud.json", data)
        print(data["at"], "REVIEW" if data["unavailable"] else "SNAPSHOT_ONLY",
              data["unavailable"], flush=True)
    if args.minutes:
        cycle(args.minutes, 60, tick)
    else:
        tick()
    return int(bool(failures))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="op", required=True)
    for cmd in ("start", "watch", "collect", "status", "ack", "hold", "manual", "claim", "result"):
        sub = commands.add_parser(cmd)
        sub.add_argument("--session", required=True)
        if cmd == "start":
            sub.add_argument("--incident", required=True)
        if cmd in ("collect", "watch"):
            sub.add_argument("--minutes", type=int, default=10 if cmd == "watch" else 0)
        if cmd == "collect":
            sub.add_argument("--config", default=str(PRIVATE / "course.json"))
        if cmd == "watch":
            sub.add_argument("--key", default=str(PRIVATE / "receipt.key"))
            sub.add_argument("--root", required=True)
            sub.add_argument("--full", action="store_true", help="Include cloud and team evidence")
            sub.add_argument("--send-mail", action="store_true", help="Opt in to approved backup mail")
        if cmd in ("ack", "hold", "manual", "claim", "result"):
            sub.add_argument("--ref", required=True)
        if cmd in ("ack", "manual", "claim", "result"):
            sub.add_argument("--by", required=True)
        if cmd == "ack":
            sub.add_argument("--event", required=True, type=int)
        if cmd in ("claim", "result"):
            sub.add_argument("--resource", required=True, choices=log.OWNER)
        if cmd == "result":
            sub.add_argument("--outcome", required=True, choices=["ok", "failed", "unknown"])
    a = parser.parse_args(argv)
    if hasattr(a, "minutes") and not (int(a.op == "watch") <= a.minutes <= 240):
        parser.error("Use 1–240 minutes. collect with 0 takes a single snapshot.")
    sid = log.code(a.session)
    path = PRIVATE / "sessions" / sid
    if a.op == "start":
        _, _, proof = l5_core.load()
        with closing(log.journal(path, sid, a.incident)):
            blank_forms(path, sid, proof)
        print("Local session created. Keep files private. No AWS changes.")
        return 0
    with closing(log.journal(path, sid)) as db:
        if a.op == "collect":
            return poll(path, a)
        if a.op == "watch":
            return watch(path, db, a, l5_core.load())
        if a.op == "status":
            for table in ("control", "claim", "alarm", "log"):
                for row in db.execute("SELECT * FROM " + table):
                    print(table, json.dumps(dict(row), sort_keys=True))
        else:
            log.mutate(db, a.op, time.time(), a.ref, **{
                k: v for k, v in vars(a).items() if k in {"resource", "by", "outcome", "event"}})
            print("Local record only. No AWS change or automatic action.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("STOP | check the timeline and arrange handover")
    except Exception as exc:
        sys.exit("P2 REVIEW | " + type(exc).__name__ + " | check setup and ledger. Call R1/R6.")

