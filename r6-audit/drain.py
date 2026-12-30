"""Wait out existing cloud invocations, then recheck the game host before handoff."""
import argparse
import time

from guard import read_gate
import maintenance as m
import r6


def drain(gate, ssm, ticket, epoch, sleep=time.sleep):
    def confirm():
        item=gate.read()
        m.need(item and (item['Ticket'],item['Epoch'],item['Stage'])==(ticket, epoch, "HELD"),
               "wrong maintenance window")
        p=read_gate(ssm)
        m.need(p["Value"]=="paused","R3 pause not confirmed")
        return p["Version"]
    first=confirm()
    # Both entry points check before writing. Allow already-running 60s/35s handlers to exit.
    sleep(65)
    m.need(first==confirm(),"network control changed")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ticket",required=True)
    p.add_argument("--epoch",required=True)
    p.add_argument("--config",default=r6.CFG)
    args=p.parse_args()
    cfg=r6.config(args.config)
    m.need(cfg['account'].endswith("3895"),"course account only")
    client=r6.connect(cfg)
    drain(m.Gate(client("dynamodb")),client("ssm"),args.ticket,args.epoch)
    print("HELD and paused before/after drain. Verify running jobs and EC2 state with R2/R4.")


if __name__=="__main__":
    main()
