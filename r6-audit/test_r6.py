"""No credentials, network or game client. All fixtures are synthetic."""
import json
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import Mock, patch

import guard
import r6
import timeline as tl

ACCT = "000000000000"
GAME = "i-00000000000000000"
NODE = "i-0123456789abcdef0"
C = dict(account=ACCT, instance=GAME, group="sg-00000000000000000", bucket="test-backup")
A = tl.parse_time("2026-12-24T16:00:00+08:00")
B = tl.parse_time("2026-12-24T16:10:00+08:00")
D = tl.parse_time("2026-12-24T16:30:00+08:00")
E = dict(eventID="event-a", eventName="RevokeSecurityGroupIngress",
         eventSource="ec2.amazonaws.com", eventTime="2026-12-24T08:10:00Z",
         awsRegion=r6.REGION, recipientAccountId=ACCT, requestParameters={"groupId": C["group"]},
         userIdentity=dict(type="AssumedRole", principalId="SAMPLE:" + NODE))
R = dict(start=A, end=B, instance=NODE, team="G2", round="W2", operator="P01",
         assignment_ref="R1-A", login_ref="S1")


def events(*entries):
    return tl.records(entries, C, [], A, D)


class Readiness(unittest.TestCase):
    def test_join_syntax(self):
        lines, wanted = r6.samples(C["group"])["T17"]
        self.assertEqual([i for i, s in enumerate(lines, 1) if re.search(r6.JOIN[1:-1], s)], wanted)

    def test_metrics_on_same_stream_not_double_counted(self):
        f = r6.definitions(C["group"], C["bucket"])["T17"]
        api = Mock()
        api.get_paginator.return_value.paginate.return_value = [{"metricFilters": [f, f]}]
        self.assertFalse(r6.metric_ok(api, f, ([], [])))

    def test_wrong_hits(self):
        f = r6.definitions(C["group"], C["bucket"])["T18"]
        api = Mock()
        api.get_paginator.return_value.paginate.return_value = [{"metricFilters": [f]}]
        api.test_metric_filter.return_value = {"matches": [{"eventNumber": 4}]}
        self.assertFalse(r6.metric_ok(api, f, r6.samples(C["group"])["T18"]))

    def test_disabled_actions_even_when_ok(self):
        a = dict(Namespace="Luanti/G4", MetricName="SecurityGroupChange", ActionsEnabled=False,
                 Statistic="Sum", Period=60, EvaluationPeriods=1, Threshold=1, StateValue="OK",
                 ComparisonOperator="GreaterThanOrEqualToThreshold", AlarmActions=["topic"])
        self.assertFalse(r6.alarm_ok(a, "topic"))
        self.assertFalse(r6.alarm_ok(dict(a, ActionsEnabled=True), "other"))
        self.assertTrue(r6.alarm_ok(dict(a, ActionsEnabled=True), "topic"))

    def test_data_selector_needs_both_apis_and_correct_bucket(self):
        data = r6.definitions(C["group"], C["bucket"])["T19_merge_only_do_not_replace"]
        mgmt = {"FieldSelectors": [{"Field": "eventCategory", "Equals": ["Management"]}]}
        self.assertEqual(r6.selectors_ok([mgmt, data], C["bucket"]), (True, True))
        self.assertEqual(r6.selectors_ok([data], "wrong"), (False, False))
        data["FieldSelectors"][-1]["Equals"].pop()
        self.assertEqual(r6.selectors_ok([data], C["bucket"]), (False, False))

    def test_unreviewed_selector(self):
        v = {"FieldSelectors": [{"Field": "eventCategory", "Equals": ["Management"]},
                                {"Field": "readOnly", "Equals": ["true"]}]}
        self.assertFalse(r6.selectors_ok([v], C["bucket"])[0])

    def test_fail_closed_wrong_account(self):
        module = Mock()
        module.Session.return_value.client.return_value.get_caller_identity.return_value = {"Account": "1"}
        with patch.dict("sys.modules", {"boto3": module}), self.assertRaises(ValueError):
            r6.connect(C)
        module.Session.return_value.client.assert_called_once_with("sts")

    def test_templates_rejected(self):
        root = Path(__file__).parent
        with self.assertRaises(ValueError):
            r6.config(root / "course.example.json")
        with self.assertRaises(ValueError):
            tl.roster(root / "roster.example.csv")


class Timeline(unittest.TestCase):
    def test_local_time_and_duplicate(self):
        rows = events(E, E)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["time_tw"], B.isoformat())
        self.assertEqual(rows[0]["attribution"], "UNVERIFIED")

    def test_conflicting_ids(self):
        with self.assertRaises(ValueError):
            events(E, dict(E, errorCode="Denied"))

    def test_wrong_resource_account_region(self):
        for change in [dict(requestParameters={"groupId": "other"}), dict(awsRegion="us-east-1"),
                       dict(recipientAccountId=None), dict(eventSource="ssm.amazonaws.com")]:
            self.assertFalse(events(dict(E, **change)))

    def test_end_exclusive(self):
        self.assertEqual(tl.records([E], C, [], A, B), [])
        with self.assertRaises(ValueError):
            tl.parse_time("2026-12-24T16:00:00")

    def test_handoff(self):
        r2 = dict(R, start=B, end=D, team="G3", operator="P02", login_ref="")
        row = tl.assignment([R, r2], NODE, B)
        self.assertEqual(row["team"], "G3")
        self.assertNotIn("operator_to_review", row)
        self.assertEqual(tl.assignment([R], NODE, A)["attribution"], "REVIEW_LOGIN")

    def test_overlap_no_attribution(self):
        self.assertEqual(tl.assignment([R, R], NODE, A), {"attribution": "OVERLAP"})
        self.assertEqual(tl.assignment([dict(R, assignment_ref="")], NODE, A),
                         {"attribution": "UNVERIFIED"})

    def test_missing_identity(self):
        self.assertFalse(events(dict(E, userIdentity={"type": "IAMUser", "principalId": NODE}))[0]["session_machine"])

    def test_s3_version_not_conflated_with_delete(self):
        e = dict(E, eventCategory="Data", eventName="DeleteObject", eventSource="s3.amazonaws.com",
                 requestParameters={"bucketName": C["bucket"], "key": "world/world.tar.gz", "versionId": "v1"})
        self.assertEqual(events(e)[0]["version_ref"], "v1")
        self.assertEqual(events(dict(e, eventName="DeleteObjects"))[0]["resource"], "batch-review")
        self.assertFalse(events(dict(e, requestParameters={"bucketName": "wrong"})))

    def test_failed_request(self):
        self.assertEqual(events(dict(E, errorCode="AccessDenied"))[0]["result"], "API_ERROR")

    def test_no_command_content(self):
        e = dict(E, eventName="SendCommand", eventSource="ssm.amazonaws.com",
                 requestParameters={"instanceIds": [GAME], "parameters": {"commands": ["redact-me"]}},
                 responseElements={"command": {"commandId": "cmd1"}})
        self.assertEqual(events(e)[0]["command_ref"], "cmd1")
        self.assertNotIn("redact-me", json.dumps(events(e)))
        self.assertFalse(events(dict(e, requestParameters={"instanceIds": [NODE]})))

    def test_host_scope(self):
        p = {"instancesSet": {"items": [{"instanceId": GAME}]}}
        self.assertTrue(events(dict(E, eventName="StopInstances", requestParameters=p)))
        self.assertFalse(events(dict(E, eventName="StopInstances", requestParameters={})))

    def test_empty_first_page(self):
        log = Mock()
        log.get_paginator.return_value.paginate.return_value = [
            {"events": []}, {"events": [{"message": json.dumps(E)}]}]
        self.assertEqual(list(tl.fetch(log, A, D)), [E])

    def test_no_formula(self):
        for x in ["=2+2", "+SUM(A1)", "-10", "@A1", "a\nb"]:
            self.assertFalse(tl.safe(x))

    def test_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            import os
            old = os.getcwd()
            try:
                os.chdir(tmp)
                Path(".private").mkdir()
                Path(".private/course.json").write_text(json.dumps(C))
                Path("input.json").write_text(json.dumps({"Records": [E, E]}))
                args = ["timeline.py", "--start", A.isoformat(), "--end", D.isoformat(),
                        "--input", "input.json", "--out", ".private/one.csv"]
                with patch("sys.argv", args), patch("builtins.print"):
                    tl.main()
                    self.assertEqual(len(Path(args[-1]).read_text(encoding="utf-8-sig").splitlines()), 2)
                    with self.assertRaises(ValueError):
                        tl.main()
            finally:
                os.chdir(old)


class Guard(unittest.TestCase):
    def setup_api(self, mode, version):
        return {"Parameter": dict(Name=r6.GATE, Type="String", Value=mode, Version=version)}

    def test_pause_requires_explicit_choice(self):
        s = Mock()
        with self.assertRaises(ValueError):
            guard.pause(s, False)
        s.put_parameter.assert_not_called()

    def test_pause_idempotent(self):
        s = Mock()
        s.get_parameter.return_value = self.setup_api("paused", 2)
        self.assertEqual(guard.pause(s, True), 2)
        s.put_parameter.assert_not_called()

    def test_pause_readback(self):
        s = Mock()
        s.get_parameter.side_effect = [self.setup_api("armed", 1), self.setup_api("paused", 2)]
        s.put_parameter.return_value = {"Version": 2}
        self.assertEqual(guard.pause(s, True), 2)
        self.assertEqual(s.put_parameter.call_args.kwargs["Value"], "paused")

    def test_race(self):
        s = Mock()
        s.get_parameter.side_effect = [self.setup_api("armed", 1), self.setup_api("armed", 3)]
        s.put_parameter.return_value = {"Version": 2}
        with self.assertRaises(ValueError):
            guard.pause(s, True)

    def test_unknown_mode_does_not_write(self):
        s = Mock()
        s.get_parameter.return_value = self.setup_api("unknown", 5)
        with self.assertRaises(ValueError):
            guard.pause(s, True)
        s.put_parameter.assert_not_called()

    def test_disabled_trigger(self):
        events_api = Mock()
        events_api.describe_rule.return_value = {"State": "DISABLED"}
        events_api.get_paginator.return_value.paginate.return_value = [{"Targets": []}]
        self.assertFalse(guard.rule_ok(C, events_api, "tick"))


class EventCoverage(unittest.TestCase):
    def test_t18_shapes(self):
        data, match = r6.samples(C["group"])["T18"]
        self.assertEqual(len(data), 10)
        self.assertEqual(match, [1, 2, 3, 4])
        self.assertNotIn("groupId", json.loads(data[2])["requestParameters"])
        pattern = r6.definitions(C["group"], C["bucket"])["T18"]["filterPattern"]
        for name in ("requestParameters.groupId", "requestParameters.ModifySecurityGroupRulesRequest.GroupId"):
            self.assertIn(name, pattern)

    def test_modify_nested_and_flat(self):
        wrapped = {"ModifySecurityGroupRulesRequest": {"GroupId": C["group"]}}
        e = dict(E, eventName="ModifySecurityGroupRules")
        self.assertEqual(events(e)[0]["resource"], "game-sg")
        self.assertEqual(events(dict(e, requestParameters=wrapped))[0]["resource"], "game-sg")
        self.assertEqual(events(dict(e, requestParameters=wrapped, errorCode="Denied"))[0]["result"], "API_ERROR")

    def test_nested_wrong_or_malformed(self):
        for obj in (None, "invalid", {"GroupId": "sg-other"}):
            e = dict(E, eventName="ModifySecurityGroupRules",
                     requestParameters={"ModifySecurityGroupRulesRequest": obj})
            self.assertFalse(events(e))

    def test_guard_requires_both_paths(self):
        api = Mock()
        arn = f"arn:aws:lambda:{r6.REGION}:{ACCT}:function:{r6.GUARD}"
        api.get_paginator.return_value.paginate.return_value = [{"Targets": [dict(Arn=arn)]}]
        expected = guard.event_pattern(C["group"])
        def check(pattern):
            api.describe_rule.return_value = dict(State="ENABLED", EventPattern=json.dumps(pattern))
            return guard.rule_ok(C, api, "revoke")
        self.assertTrue(check(expected))
        params = expected["detail"]["requestParameters"]
        params["$or"].reverse()
        self.assertTrue(check(expected))
        params["$or"].append({"groupId": ["other"]})
        self.assertFalse(check(expected))
        expected["detail"]["requestParameters"] = {"groupId": [C["group"]]}
        self.assertFalse(check(expected))
        api.put_rule.assert_not_called()

    def test_topic_scope(self):
        e = dict(E, eventSource="sns.amazonaws.com", eventName="DeleteTopic")
        arn = f"arn:aws:sns:{r6.REGION}:{ACCT}:{r6.TOPIC}"
        self.assertEqual(events(dict(e, requestParameters={"topicArn": arn}))[0]["resource"], "alarms-topic")
        self.assertFalse(events(dict(e, requestParameters={"topicArn": arn + "-other"})))

    def test_alarm_scope(self):
        for op in ("DeleteAlarms", "DisableAlarmActions", "EnableAlarmActions"):
            e = dict(E, eventSource="monitoring.amazonaws.com", eventName=op)
            self.assertTrue(events(dict(e, requestParameters={"alarmNames": [r6.ALARM]})))
            self.assertFalse(events(dict(e, requestParameters={"alarmNames": ["elsewhere"]})))

    def test_trail_scope(self):
        e = dict(E, eventSource="cloudtrail.amazonaws.com", eventName="StopLogging")
        self.assertTrue(events(dict(e, requestParameters={"name": r6.TRAIL})))
        self.assertFalse(events(dict(e, requestParameters={"name": "other"})))

    def test_termination_scope(self):
        def termination(instance):
            return dict(E, eventName="TerminateInstances", requestParameters={
                "instancesSet": {"items": [{"instanceId": instance}]}})
        self.assertTrue(events(termination(GAME)))
        self.assertFalse(events(termination(NODE)))


if __name__ == "__main__":
    unittest.main()
