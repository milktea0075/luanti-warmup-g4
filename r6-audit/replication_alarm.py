"""Check G4 replication and the one failure alarm. Writes require --apply."""
import argparse
import copy
import json

import r6
from restore_check import require

ALARM = "luanti-g4-world-replication-failed"
RULE = "G4-world-only"
OBJECT = "world/world.tar.gz"


def plan(account, cfg):
    src = "luanti-g4-backup-" + account
    dst = "luanti-g4-world-vault-" + account + "-syd"
    updated = copy.deepcopy(cfg)
    require(len(updated["Rules"]) == 1, "review additional rules")
    rule = updated["Rules"][0]
    require(rule["ID"] == RULE and rule["Status"] == "Enabled" and
            rule["Filter"] == {"Prefix": OBJECT} and
            rule["DeleteMarkerReplication"]["Status"] == "Disabled" and
            rule["Destination"]["Bucket"] == "arn:aws:s3:::" + dst, "review replication")
    rule["Destination"].setdefault("Metrics", {})["Status"] = "Enabled"
    topic = f"arn:aws:sns:{r6.REGION}:{account}:{r6.TOPIC}"
    dimensions = {"SourceBucket":src,"DestinationBucket":dst,"RuleId":RULE}
    spec = dict(AlarmName=ALARM, ActionsEnabled=True, AlarmActions=[topic],
                AlarmDescription="G4 R4/R6: S3 world replication failure. Check source version and vault. Do not overwrite the world.",
                Namespace="AWS/S3", MetricName="OperationsFailedReplication",
                Dimensions=[{"Name":n,"Value":v} for n,v in dimensions.items()],
                Period=60, Statistic="Sum", Threshold=1, EvaluationPeriods=1, DatapointsToAlarm=1,
                ComparisonOperator="GreaterThanOrEqualToThreshold", TreatMissingData="notBreaching")
    return updated, spec


def same(alarm, spec):
    def dims(item):
        return sorted((d["Name"],d["Value"]) for d in item["Dimensions"])
    return (not alarm.get("OKActions") and not alarm.get("InsufficientDataActions")
            and dims(alarm)==dims(spec) and not alarm.get("Unit")
            and all(alarm.get(n)==v for n,v in spec.items() if n!="Dimensions"))


def reconcile(c, client, apply=False):
    s3, cw = client("s3"), client("cloudwatch")
    args = dict(Bucket=c["bucket"],ExpectedBucketOwner=c["account"])
    def get():
        return s3.get_bucket_replication(**args)["ReplicationConfiguration"]
    def find():
        found = cw.describe_alarms(AlarmNames=[ALARM])
        require(not found.get("CompositeAlarms"), "alarm name conflict")
        return found["MetricAlarms"]
    old = get()
    new, spec = plan(c["account"],old)
    arn = spec["AlarmActions"][0]
    attrs = client("sns").get_topic_attributes(TopicArn=arn)["Attributes"]
    require(attrs["TopicArn"]==arn and int(attrs["SubscriptionsConfirmed"])>0, "check SNS")
    alerts = find()
    if apply:
        require(not alerts or same(alerts[0],spec), "existing alarm differs")
        if new != old:
            require(get()==old, "replication changed")
            s3.put_bucket_replication(**args,ReplicationConfiguration=new)
        if not alerts:
            require(not find(), "concurrent alarm creation")
            cw.put_metric_alarm(**spec)
        alerts = find()
    result = dict(metrics=get()==new, alarm=bool(alerts and same(alerts[0],spec)),
                  state=alerts[0]["StateValue"] if alerts else "MISSING")
    print(json.dumps(result))
    return result["metrics"] and result["alarm"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config",default=r6.CFG)
    p.add_argument("--apply",action="store_true")
    opts = p.parse_args()
    cfg = r6.config(opts.config)
    require(cfg["account"].endswith("3895"),"course account only")
    raise SystemExit(0 if reconcile(cfg,r6.connect(cfg),opts.apply) else 1)
