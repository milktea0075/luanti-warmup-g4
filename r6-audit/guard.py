"""R3/R6 interlock for the existing G4 recovery controller. Never arms it."""
import argparse
import json
import sys

import r6

PREFIX = "luanti-g4-r6-resilience-"


def read_gate(ssm):
    p = ssm.get_parameter(Name=r6.GATE, WithDecryption=False)["Parameter"]
    if p["Name"] != r6.GATE or p["Type"] != "String" or p["Value"] not in {"paused", "armed"}:
        raise ValueError("Unknown control")
    return p


def pause(ssm, confirmed):
    """Only change the existing mode to paused. Never write on an unknown state."""
    if not confirmed:
        raise ValueError("Explicit pause confirmation required")
    current = read_gate(ssm)
    if current["Value"] == "armed":
        saved = ssm.put_parameter(Name=r6.GATE, Value="paused", Type="String",
                                  AllowedPattern="^(armed|paused)$", Overwrite=True)
        if saved["Version"] <= current["Version"]:
            raise ValueError("Review control version")
        version = saved["Version"]
    else:
        version = current["Version"]
    after = read_gate(ssm)
    if after["Value"] != "paused" or after["Version"] != version:
        raise ValueError("Pause not verified")
    return version


def binding(c, client):
    fn = client("lambda").get_function_configuration(FunctionName=r6.GUARD)
    env = fn["Environment"]["Variables"]
    expected = dict(ACCOUNT=c["account"], GAME=c["instance"], GROUP=c["group"],
                    CONTROL=r6.GATE, MODE="active")
    if fn.get("State") != "Active" or any(env.get(k) != v for k, v in expected.items()):
        return False
    inst = client("ec2").describe_instances(InstanceIds=[c["instance"]])["Reservations"][0]["Instances"][0]
    nics = inst.get("NetworkInterfaces", [])
    rule = json.loads(env["BASELINE"])
    # The old course baseline is only a comparison. Never expand a tighter rule.
    return (inst["VpcId"] == env["VPC"] and len(nics) == 1
            and nics[0]["NetworkInterfaceId"] == env["NIC"]
            and set(rule) == {"IpProtocol", "FromPort", "ToPort", "IpRanges"}
            and rule["IpProtocol"] == "udp" and rule["FromPort"] == rule["ToPort"] == 30000
            and [r["CidrIp"] for r in rule["IpRanges"]] == ["0.0.0.0/0"])


def event_pattern(group):
    """Readiness reference only. No put_rule or automatic enable."""
    return {
        "source": ["aws.ec2"],
        "detail-type": ["AWS API Call via CloudTrail"],
        "detail": {
            "eventSource": ["ec2.amazonaws.com"],
            "eventName": ["RevokeSecurityGroupIngress", "ModifySecurityGroupRules"],
            "requestParameters": {"$or": r6.group_paths(group)},
            "errorCode": [{"exists": False}],
        },
    }


def rule_ok(c, events, kind):
    name = PREFIX + kind
    rule = events.describe_rule(Name=name)
    arn = f"arn:aws:lambda:{r6.REGION}:{c['account']}:function:{r6.GUARD}"
    targets = list(r6.pages(events, "list_targets_by_rule", "Targets", Rule=name))
    if rule["State"] != "ENABLED" or [t["Arn"] for t in targets] != [arn]:
        return False
    if kind == "tick":
        return rule.get("ScheduleExpression") == "rate(1 minute)"
    pattern = json.loads(rule["EventPattern"])
    target = event_pattern(c["group"])
    # Conservative check for our reviewed form. Never accept an unscoped OR.
    def normalize(value):
        if isinstance(value, list):
            return sorted((normalize(item) for item in value), key=lambda x: json.dumps(x, sort_keys=True))
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        return value
    return json.dumps(normalize(pattern), sort_keys=True) == json.dumps(normalize(target), sort_keys=True)



def probes(c, client):
    yield "舊 Guard 帳號、主機、網卡、SG、控制參數與 UDP 基準", lambda: binding(c, client)
    yield "Guard 有明確且非零的保留並行數", lambda: (
        client("lambda").get_function_concurrency(FunctionName=r6.GUARD)
        .get("ReservedConcurrentExecutions", 0) > 0)
    for kind in ("revoke", "tick"):
        yield f"Guard {kind} 觸發與目標", lambda k=kind: rule_ok(c, client("events"), k)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["status", "pause", "before-arm"])
    p.add_argument("--config", default=r6.CFG)
    p.add_argument("--confirm-pause", action="store_true")
    args = p.parse_args()
    c = r6.config(args.config)
    client = r6.connect(c)
    ssm = client("ssm")
    if args.mode == "pause":
        if not args.confirm_pause or not binding(c, client):
            sys.exit("STOP · confirm pause and check guard binding with R3")
        print("SSM paused, version", pause(ssm, True), "· R3 must still check in-flight operations")
        return 0
    before = read_gate(ssm)
    print("SSM", before["Value"], "version", before["Version"])
    n = r6.review(probes(c, client))
    if args.mode == "before-arm":
        n += r6.review(r6.checks(c, client))
        after = read_gate(ssm)
        if (before["Value"] != "paused" or after["Value"] != "paused"
                or before["Version"] != after["Version"]):
            sys.exit("STOP · control is not stably paused")
        print("HOLD" if n else "MANUAL REVIEW · verify R1/R3 approval and independent isolation test")
    print("No change to AWS. No automatic resume.")
    return 1 if n else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit("UNKNOWN " + type(exc).__name__ + " · check actual control with R3 before proceeding")
