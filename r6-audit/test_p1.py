import sys
import subprocess
import unittest
from unittest.mock import Mock, patch

from test_recovery import DB
from maintenance import Gate
from host_writer import run_job
from maintenance_read import g4_maintenance
from p1_alerts import check, NAMES


class P1(unittest.TestCase):
    def setUp(self):
        self.gate = Gate(DB())
        self.run = Mock()

    def test_held_blocks_every_writer(self):
        self.gate.acquire("case", "owner")
        for role, job in (("R2","recover"),("R4","tnt"),("R4","backup")):
            with self.assertRaises(ValueError):
                run_job(self.gate, "worker", role, job, ["/fake"], self.run)
        self.run.assert_not_called()

    def test_wait_for_finish(self):
        def runner(cmd, **kw):
            self.assertEqual(self.gate.read()["Stage"],"SHORT")
            with self.assertRaises(ValueError):
                self.gate.acquire("case","owner")
        run_job(self.gate, "worker", "R4", "backup", ["/fake"],runner)
        self.assertIsNone(self.gate.read())

    def test_unknown_outcome(self):
        self.run.side_effect=subprocess.CalledProcessError(1,["/fake"])
        with self.assertRaises(subprocess.CalledProcessError):
            run_job(self.gate,"worker","R2","recover",["/fake"],self.run)
        self.assertEqual(self.gate.read()["Stage"],"SHORT")

    def test_wrong_identity_label(self):
        with self.assertRaises(ValueError):
            run_job(self.gate,"worker","R4","recover",["/fake"],self.run)
        self.run.assert_not_called()

    def test_bad_path(self):
        with self.assertRaises(ValueError):
            run_job(self.gate,"worker","R4","backup",["relative"],self.run)
        self.run.assert_not_called()

    def test_cloud_read(self):
        boto=Mock()
        get=boto.client.return_value.get_item
        with patch.dict(sys.modules,{"boto3":boto,"botocore":Mock(),"botocore.config":Mock()}):
            for stage,blocked in [(None,False),("SHORT",False),("HELD",True),("RUNNING_hold",True),
                                  ("REVIEW_restore",True),("RESUMED",True),("other",True)]:
                get.return_value={} if stage is None else {"Item":{"Stage":{"S":stage}}}
                self.assertEqual(g4_maintenance(),blocked)
                self.assertTrue(get.call_args.kwargs["ConsistentRead"])
                self.assertEqual(get.call_args.kwargs["Key"],self.gate.key)
            get.return_value={"Item":{}}
            self.assertTrue(g4_maintenance())
            get.side_effect=OSError
            with self.assertRaises(OSError):
                g4_maintenance()

    def alarms(self, enabled):
        return {"MetricAlarms":[dict(AlarmName=n,AlarmActions=["t"],StateValue="OK",
                                     ActionsEnabled=enabled) for n in NAMES]}

    def test_alert_read_only(self):
        cw=Mock()
        cw.describe_alarms.return_value=self.alarms(False)
        self.assertFalse(check(cw,"t")[NAMES[0]][0])
        cw.enable_alarm_actions.assert_not_called()

    def test_enable_only_off(self):
        cw=Mock()
        a=self.alarms(False)
        a["MetricAlarms"][1]["ActionsEnabled"]=True
        cw.describe_alarms.side_effect=[a,self.alarms(True)]
        self.assertTrue(check(cw,"t",True)[NAMES[0]][0])
        cw.enable_alarm_actions.assert_called_once_with(AlarmNames=[NAMES[0]])

    def test_reject_extra_destination(self):
        cw=Mock()
        a=self.alarms(False)
        a["MetricAlarms"][0]["OKActions"]=["wrong"]
        cw.describe_alarms.return_value=a
        with self.assertRaises(ValueError):
            check(cw,"t",True)
        cw.enable_alarm_actions.assert_not_called()

    def test_drain(self):
        import r6
        from drain import drain
        epoch=self.gate.acquire("case","owner")
        ssm=Mock()
        p=dict(Name=r6.GATE, Type="String", Value="paused", Version=10)
        ssm.get_parameter.return_value={"Parameter":p}
        delay=Mock()
        drain(self.gate,ssm,"case",epoch,delay)
        delay.assert_called_once_with(65)
        with self.assertRaises(ValueError):
            drain(self.gate,ssm,"case","stale",delay)
        with self.assertRaises(ValueError):
            drain(self.gate,ssm,"case",epoch,lambda _:p.update(Version=11))
        p["Value"]="armed"
        with self.assertRaises(ValueError):
            drain(self.gate,ssm,"case",epoch,delay)
