"""Run one foreground R2/R4 mutation under the existing shared key. Never wrap a daemon."""
import argparse
import os
import subprocess
import sys

import maintenance as m
import r6


def run_job(gate, actor, role, job, command, runner=subprocess.run):
    roles = {"recover":"R2", "backup":"R4", "tnt":"R4"}
    m.need(roles.get(job) == role and role in ("R2","R4"), "role mismatch")
    m.need(command and os.path.isabs(command[0]), "absolute executable required")
    def run():
        runner(command, check=True, shell=False)
    gate.normal("G4-ref-"+job, role, actor, run)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",default=r6.CFG)
    p.add_argument("--role",required=True,choices=["R2","R4"])
    p.add_argument("--job",required=True,choices=["recover","backup","tnt"])
    p.add_argument("--command",nargs=argparse.REMAINDER,required=True)
    a=p.parse_args()
    c=r6.config(a.config)
    m.need(c["account"].endswith("3895"),"course account only")
    m.check_host(c["instance"])
    client=r6.connect(c)
    actor=client("sts").get_caller_identity()["UserId"]
    gate=m.Gate(client("dynamodb"))
    run_job(gate,actor,a.role,a.job,a.command)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit("STOP: "+type(exc).__name__+"; check shared key and job status with R1 before retry")
