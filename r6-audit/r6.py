"""G4 T16-T19. Print a plan or check existing resources. No AWS mutations."""
import argparse
import json
import re
import sys
import time
from pathlib import Path

REGION = "ap-southeast-2"
GAME = "/luanti-g4/server-debug"
AUDIT = "/aws/cloudtrail/luanti-g4"
TRAIL = "luanti-g4-audit"
TOPIC = "luanti-g4-alarms"
ALARM = "luanti-g4-sg-change"
GATE = "luanti-g4-r6-firewall-mode"
GUARD = "luanti-g4-r6-resilience-guard"
JOIN = r'%^\d{4}-\d{2}-\d{2}\s\d{2}:\d{2}:\d{2}:\sACTION\[Server\]:\s[a-zA-Z0-9_-]+\s\[[0-9A-Fa-f:.]+\]\sjoins\sgame\.\sList\sof\splayers:%'
CHANGES = ("RevokeSecurityGroupIngress", "AuthorizeSecurityGroupIngress", "ModifySecurityGroupRules")
DELETE = ("DeleteObject", "DeleteObjects")
FILE = "/opt/luanti/data/.minetest/debug.txt"
CFG = ".private/course.json"


def config(path=CFG):
    c = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    for k, pattern in (("account", r"[0-9]{12}"), ("instance", "i-[a-f0-9]{17}"),
                       ("group", "sg-[a-f0-9]{17}")):
        if not re.fullmatch(pattern, str(c.get(k, ""))) or not isinstance(c[k], str):
            raise ValueError("Check course.json field " + k)
    c["bucket"] = "luanti-g4-backup-" + c["account"]
    return c


def connect(c):
    import boto3
    session = boto3.Session(region_name=REGION)
    if session.client("sts").get_caller_identity()["Account"] != c["account"]:
        raise ValueError("Wrong account. Stopped before project reads.")
    return session.client


def pages(client, method, key, **kw):
    for page in client.get_paginator(method).paginate(**kw):
        yield from page.get(key, [])


def group_paths(sg):
    return [{"groupId": [sg]}, {"ModifySecurityGroupRulesRequest": {"GroupId": [sg]}}]


def definitions(sg, bucket):
    conditions = " || ".join(f'($.eventName = "{v}")' for v in CHANGES)
    pattern = ('{ ($.eventSource = "ec2.amazonaws.com") && '
               f'($.awsRegion = "{REGION}") && (($.requestParameters.groupId = "{sg}") || '
               f'($.requestParameters.ModifySecurityGroupRulesRequest.GroupId = "{sg}")) '
               '&& (' + conditions + ') && ($.errorCode NOT EXISTS) }')

    def metric(group, name, expr, dimensionless_metric):
        return dict(logGroupName=group, filterName=name, filterPattern=expr,
                    metricTransformations=[dict(metricNamespace="Luanti/G4",
                                                metricName=dimensionless_metric,
                                                metricValue="1", unit="Count")])

    return {
        "T16_compare_with_R5_only": dict(file_path=FILE, log_group_name=GAME,
                                        log_stream_name="{instance_id}/debug.txt", retention_in_days=7),
        "T17": metric(GAME, "G4PlayerJoins", JOIN, "PlayerJoins"),
        "T18": metric(AUDIT, "G4GameSGChanges", pattern, "SecurityGroupChange"),
        "T19_merge_only_do_not_replace": {"Name": "G4 R6 T19 backup object deletions",
            "FieldSelectors": [
                {"Field": "eventCategory", "Equals": ["Data"]},
                {"Field": "resources.type", "Equals": ["AWS::S3::Object"]},
                {"Field": "resources.ARN", "StartsWith": [f"arn:aws:s3:::{bucket}/"]},
                {"Field": "eventName", "Equals": list(DELETE)}]}}


def samples(sg):
    header = "2026-12-24 06:00:00: ACTION[Server]: "
    lines = ["R6 [192.0.2.7] joins game. List of players: R6",
             "P-3 [2001:db8::10] joins game. List of players: P-3",
             "R6 leaves game. List of players:", "R6 times out. List of players:",
             "CHAT: <R6> R6 [192.0.2.7] joins game. List of players: R6",
             "R6 joins game. List of players: R6", "R6 [192.0.2.7] failed login."]
    base = dict(eventSource="ec2.amazonaws.com", awsRegion=REGION,
                requestParameters={"groupId": sg}, eventName=CHANGES[0])
    modify = dict(base, eventName="ModifySecurityGroupRules")
    nested = dict(modify, requestParameters={"ModifySecurityGroupRulesRequest": {"GroupId": sg}})
    events = [base, dict(base, eventName="AuthorizeSecurityGroupIngress"), nested, modify,
        dict(nested, errorCode="AccessDenied"),
        dict(modify, requestParameters={"ModifySecurityGroupRulesRequest": {"GroupId": "sg-other"}}),
        dict(base, errorCode="AccessDenied"),
        dict(base, requestParameters={"groupId": "sg-other"}),
        dict(base, awsRegion="us-east-1"), dict(base, eventName="DescribeSecurityGroups")]
    return {"T17": ([header + s for s in lines], [1, 2]),
            "T18": ([json.dumps(e) for e in events], [1, 2, 3, 4])}


def metric_ok(logs, desired, replay):
    filters = list(pages(logs, "describe_metric_filters", "metricFilters",
                         logGroupName=desired["logGroupName"]))
    wanted = desired["metricTransformations"][0]
    matches = [(f, m) for f in filters for m in f.get("metricTransformations", [])
               if m["metricName"] == wanted["metricName"]
               and m["metricNamespace"] == wanted["metricNamespace"]]
    if len(matches) != 1:
        return False
    f, m = matches[0]
    if (f["filterName"] != desired["filterName"] or m.get("dimensions")
            or m.get("metricValue") != "1" or f.get("applyOnTransformedLogs")
            or m.get("unit", "None") not in ("Count", "None")):
        return False
    lines, want = replay
    hits = logs.test_metric_filter(filterPattern=f["filterPattern"], logEventMessages=lines)
    return sorted(x["eventNumber"] for x in hits["matches"]) == want


def selectors_ok(selectors, bucket):
    """Only bless the reviewed narrow shape. Other effective selectors need review."""
    management = data = False
    for s in selectors:
        fields = s.get("FieldSelectors", [])
        by_name = {i["Field"]: i for i in fields}
        if len(fields) != len(by_name):
            continue

        def exactly(name, *expected, op="Equals"):
            f = by_name.get(name, {})
            return set(f) == {"Field", op} and set(f[op]) == set(expected)

        if exactly("eventCategory", "Management") and set(by_name) <= {"eventCategory", "readOnly"}:
            management |= "readOnly" not in by_name or exactly("readOnly", "false")
        if (set(by_name) <= {"eventCategory", "eventName", "resources.type", "resources.ARN", "readOnly"}
                and exactly("eventCategory", "Data") and exactly("eventName", *DELETE)
                and exactly("resources.type", "AWS::S3::Object")
                and exactly("resources.ARN", f"arn:aws:s3:::{bucket}/", op="StartsWith")
                and ("readOnly" not in by_name or exactly("readOnly", "false"))):
            data = True
    return management, data


def alarm_ok(alarm, arn):
    required = dict(Namespace="Luanti/G4", MetricName="SecurityGroupChange",
                    ActionsEnabled=True, Statistic="Sum", Period=60, EvaluationPeriods=1,
                    ComparisonOperator="GreaterThanOrEqualToThreshold", Threshold=1)
    return (all(alarm.get(k) == v for k, v in required.items())
            and not alarm.get("Dimensions") and alarm.get("AlarmActions") == [arn]
            and alarm.get("StateValue") == "OK")


def instance_ok(ec2, c):
    rows = ec2.describe_instances(InstanceIds=[c["instance"]])["Reservations"]
    game = rows[0]["Instances"][0]
    tags = {t["Key"]: t["Value"] for t in game.get("Tags", [])}
    return (game["InstanceId"] == c["instance"] and game["State"]["Name"] == "running"
            and tags.get("Name") == "luanti-g4-server" and tags.get("Project") == "luanti-warmup"
            and [s["GroupId"] for s in game["SecurityGroups"]] == [c["group"]])


def traffic_ok(ec2, c):
    rules = list(pages(ec2, "describe_security_group_rules", "SecurityGroupRules",
                       Filters=[{"Name": "group-id", "Values": [c["group"]]}]))
    ingress = [r for r in rules if not r["IsEgress"]]
    return len(ingress) == 1 and all(ingress[0].get(k) == v for k, v in
        dict(IpProtocol="udp", FromPort=30000, ToPort=30000, CidrIpv4="0.0.0.0/0").items())


def checks(c, client):
    names = definitions(c["group"], c["bucket"])
    replay = samples(c["group"])
    account = c["account"]
    arn = f"arn:aws:sns:{REGION}:{account}:{TOPIC}"
    logs = client("logs")
    ct = client("cloudtrail")
    ec2 = client("ec2")

    def log_ok(group):
        return any(g["logGroupName"] == group and g.get("logGroupClass", "STANDARD") == "STANDARD"
                   for g in pages(logs, "describe_log_groups", "logGroups", logGroupNamePrefix=group))

    def recent():
        name = c["instance"] + "/debug.txt"
        now = int(time.time() * 1000)
        streams = pages(logs, "describe_log_streams", "logStreams",
                        logGroupName=GAME, logStreamNamePrefix=name)
        return any(i["logStreamName"] == name and
                   0 <= now - i.get("lastIngestionTime", 0) <= 900000 for i in streams)

    def trail():
        t = ct.get_trail(Name=TRAIL)["Trail"]
        status = ct.get_trail_status(Name=t["TrailARN"])
        return (t.get("CloudWatchLogsLogGroupArn", "").removesuffix(":*") ==
                f"arn:aws:logs:{REGION}:{account}:log-group:{AUDIT}"
                and t.get("HomeRegion") == REGION and status.get("IsLogging")
                and not status.get("LatestCloudWatchLogsDeliveryError")
                and not status.get("LatestDeliveryError"))

    def scopes(n):
        selectors = ct.get_event_selectors(TrailName=TRAIL).get("AdvancedEventSelectors", [])
        return selectors_ok(selectors, c["bucket"])[n]

    def notifications():
        attr = client("sns").get_topic_attributes(TopicArn=arn)["Attributes"]
        return (attr.get("TopicArn") == arn and int(attr.get("SubscriptionsConfirmed", "0")) > 0
                and int(attr.get("SubscriptionsPending", "-1")) == 0)

    def alarm():
        rows = client("cloudwatch").describe_alarms(AlarmNames=[ALARM])["MetricAlarms"]
        return len(rows) == 1 and alarm_ok(rows[0], arn)

    yield "R2 主機運行、標籤、SG 綁定", lambda: instance_ok(ec2, c)
    yield "R3 與既有公開遊戲基準相符（若已收緊請人工核准，不自動放寬）", lambda: traffic_ok(ec2, c)
    yield "T16 Standard 遊戲群組", lambda: log_ok(GAME)
    yield "T16 指定串流近 15 分鐘有收件時間（可能延遲）", recent
    yield "T17 加入指標與 7 筆合成樣本", lambda: metric_ok(logs, names["T17"], replay["T17"])
    yield "T18 Standard 稽核群組", lambda: log_ok(AUDIT)
    yield "T18 Trail 啟用及投遞設定", trail
    yield "T18 管理寫入選取器", lambda: scopes(0)
    yield "T18 兩種群組欄位與 10 筆合成樣本", lambda: metric_ok(logs, names["T18"], replay["T18"])
    yield "T18 告警動作、門檻與目的地", alarm
    yield "T18 SNS 有已確認訂閱且無待確認", notifications
    yield "T19 本組備份桶的兩種刪除 API", lambda: scopes(1)
    yield "T19 版本控制", lambda: client("s3").get_bucket_versioning(
        Bucket=c["bucket"], ExpectedBucketOwner=account).get("Status") == "Enabled"


def review(items):
    failures = 0
    for label, probe in items:
        try:
            ok = bool(probe())
            state = "MATCH" if ok else "REVIEW"
        except Exception as exc:
            ok = False
            state = "UNKNOWN/" + type(exc).__name__
        print(f"{state:26s} {label}")
        failures += int(not ok)
    return failures


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["plan", "check"])
    p.add_argument("--config", default=CFG)
    p.add_argument("--pattern", choices=["T17", "T18"], help="Print the unescaped console filter (plan only)")
    args = p.parse_args()
    if args.mode != "plan" and args.pattern:
        p.error("--pattern requires plan")
    if args.mode == "plan" and not Path(args.config).exists():
        data = definitions("<GAME_SG_ID>", "<BACKUP_BUCKET>")
    else:
        c = config(args.config)
        if args.mode == "check":
            count = review(checks(c, connect(c)))
            print(f"{count} 項待查。仍須實測玩家進出、收信、還原與獨立覆核。")
            return 1 if count else 0
        data = definitions(c["group"], c["bucket"])
    print(data[args.pattern]["filterPattern"] if args.pattern else json.dumps(data, indent=2))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        sys.exit("STOP " + type(exc).__name__ + " · check config, boto3 and AWS session")
