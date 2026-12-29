"""Shared G4 outage coordination. Fail closed. Never steal a stale lock."""
import argparse
from pathlib import Path
import json
import re
import secrets
import subprocess
import sys
import time

import r6

TABLE = "luanti-g4-world-maintenance"
WORLD = "G4-world"
NEXT = {"hold": ("HELD", "READY", "R2"),
        "restore": ("READY", "RESTORED", "R4"),
        "verify": ("RESTORED", "CHECKED", "R6"),
        "resume": ("CHECKED", "RESUMED", "R2")}


def need(ok, reason):
    if not ok:
        raise ValueError(reason)


def strings(d):
    return {k: {"S": str(v)} for k, v in d.items()}


class Gate:
    def __init__(self, db, key=WORLD):
        self.db = db
        self.key = strings({"Resource": key})

    def read(self):
        item = self.db.get_item(TableName=TABLE, Key=self.key, ConsistentRead=True).get("Item")
        if item is None:
            return None
        return {k: v["S"] for k, v in item.items()}

    def acquire(self, ticket, actor, role="R1", state="HELD"):
        need(re.fullmatch("[A-Za-z0-9_-]{3,48}", ticket), "invalid incident")
        need((role, state) in {("R1","HELD"),("R2","SHORT"),("R3","SHORT"),("R4","SHORT")}, "role")
        token = secrets.token_hex(16)
        row = dict(Ticket=ticket, Epoch=token, Stage=state, Owner=actor,
                   Updated=int(time.time()), LastRole=role)
        self.db.put_item(TableName=TABLE, Item={**self.key, **strings(row)},
                         ConditionExpression="attribute_not_exists(#r)",
                         ExpressionAttributeNames={"#r": "Resource"})
        return token

    def change(self, token, ticket, old, new, role, actor):
        cond = "#e=:e AND #s=:s AND #t=:t"
        names = {"#e":"Epoch","#s":"Stage","#t":"Ticket"}
        vals = {":e":token,":s":old,":t":ticket}
        if new is None:
            need((old,role) in {("RESUMED","R1"),("SHORT","R2"),("SHORT","R3"),
                               ("SHORT","R4"),("HELD","R1")}, "release denied")
            cond += " AND #o=:o"
            names["#o"] = "Owner"
            vals[":o"] = actor
            self.db.delete_item(TableName=TABLE, Key=self.key, ConditionExpression=cond,
                                ExpressionAttributeNames=names, ExpressionAttributeValues=strings(vals))
        else:
            names.update({"#u":"Updated","#a":"LastActor","#r":"LastRole"})
            vals.update({":new":new,":u":int(time.time()),":a":actor,":r":role})
            self.db.update_item(TableName=TABLE, Key=self.key, ConditionExpression=cond,
                ExpressionAttributeNames=names, ExpressionAttributeValues=strings(vals),
                UpdateExpression="SET #s=:new,#u=:u,#a=:a,#r=:r")

    def step(self, mode, token, ticket, role, actor, run):
        old, final, required = NEXT[mode]
        need(role == required, "wrong role")
        busy = "RUNNING_" + mode
        self.change(token, ticket, old, busy, role, actor)
        try:
            run()
        except BaseException:
            self.change(token, ticket, busy, "REVIEW_" + mode, role, actor)
            raise
        self.change(token, ticket, busy, final, role, actor)

    def normal(self, ticket, role, actor, run):
        # No read-then-run race. Hold the same key for this whole synchronous action.
        token = self.acquire(ticket, actor, role, "SHORT")
        run()  # uncertain result deliberately leaves SHORT in place
        self.change(token, ticket, "SHORT", None, role, actor)


def execute(command):
    need(command and command[0], "synchronous foreground command required")
    subprocess.run(command, check=True, shell=False)


def check_host(instance):
    # Do not let an operator's laptop with missing units pass as an inactive server.
    need(Path("/sys/devices/virtual/dmi/id/board_asset_tag").read_text().strip() == instance,
         "wrong EC2 host")
    loaded = subprocess.check_output(["systemctl","show","g4guard.service","-p","LoadState",
                                      "--value"],text=True).strip()
    need(loaded == "loaded", "unknown host guard")


def host_ready(instance):
    check_host(instance)
    for unit in ("g4guard.service", "luanti-tnt-guard.timer", "luanti-tnt-guard.service"):
        out = subprocess.check_output(["systemctl","show",unit,"-p","ActiveState","--value"],
                                      text=True).strip()
        need(out == "inactive", "host automation not confirmed inactive")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["status","acquire","cancel","release","normal",*NEXT])
    p.add_argument("--role", choices=["R1","R2","R3","R4","R6"])
    p.add_argument("--ticket")
    p.add_argument("--epoch")
    p.add_argument("--approved", action="store_true")
    p.add_argument("--stop-guard",action="store_true",
                   help="R2 hold only. Stop active g4guard after the R3 pause and host checks.")
    p.add_argument("--config",default=r6.CFG)
    p.add_argument("--command", nargs=argparse.REMAINDER)
    args = p.parse_args()
    c = r6.config(args.config)
    need(c["account"].endswith("3895"), "course account only")
    client = r6.connect(c)
    gate = Gate(client("dynamodb"))
    actor = client("sts").get_caller_identity()["UserId"]
    need(not args.stop_guard or args.mode=="hold","--stop-guard is for hold only")
    if args.mode == "status":
        row = gate.read()
        print("FREE" if row is None else json.dumps({k:row[k] for k in
              ["Stage","Ticket","Epoch","Updated","LastRole"]}))
        return
    need(args.role and args.ticket and args.approved, "confirm R1 approval and role")
    need(not args.command or args.mode in ("restore","verify","normal"),"unexpected command")
    need(args.mode!="hold" or args.stop_guard, "hold requires --stop-guard for a captured active guard")
    if args.mode == "acquire":
        need(args.role == "R1", "R1 only")
        print("Acquired",gate.acquire(args.ticket,actor))
        return
    if args.mode == "normal":
        need(args.command,"missing command")
        gate.normal(args.ticket,args.role,actor,lambda:execute(args.command))
        return
    need(args.epoch and re.fullmatch(r"[0-9a-f]{32}",args.epoch),"missing lock epoch")
    if args.mode in ("release","cancel"):
        gate.change(args.epoch,args.ticket,"HELD" if args.mode=="cancel" else "RESUMED",
                    None,args.role,actor)
        return

    def do():
        if args.mode == "resume":
            host_ready(c["instance"])
        if args.mode in ("hold","restore"):
            from guard import read_gate
            need(read_gate(client("ssm"))["Value"]=="paused","R3 pause required")
            if args.mode=="hold" and args.stop_guard:
                check_host(c["instance"])
                for unit in ("luanti-tnt-guard.timer","luanti-tnt-guard.service"):
                    need(subprocess.check_output(["systemctl","show",unit,"-p","ActiveState",
                          "--value"],text=True).strip()=="inactive","R4 must pause timer first")
                subprocess.run(["systemctl","is-active","--quiet","g4guard.service"],check=True)
                subprocess.run(["systemctl","stop","g4guard.service"],check=True)
            host_ready(c["instance"])
        if args.mode in ("restore","verify"):
            execute(args.command)
        if args.mode == "restore":
            host_ready(c["instance"])
            need(read_gate(client("ssm"))["Value"]=="paused","pause changed")
        if args.mode=="resume":
            subprocess.run(["systemctl","start","g4guard.service"],check=True)
            subprocess.run(["systemctl","is-active","--quiet","g4guard.service"],check=True)
    if args.mode in ("restore","verify"):
        need(args.command,"missing command")
    gate.step(args.mode,args.epoch,args.ticket,args.role,actor,do)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("STOP " + type(exc).__name__ + " | read status, reconcile with R1, no automatic retry")
