"""No credentials, live hosts, key files or network required."""
import hashlib
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import maintenance as m
import replication_alarm as a
import restore_check as rc


class DB:
    def __init__(self):
        self.item = None

    def get_item(self, **kw):
        assert kw["ConsistentRead"] and kw["TableName"]==m.TABLE
        return {"Item":self.item} if self.item else {}

    def put_item(self, **kw):
        assert kw["ConditionExpression"] == "attribute_not_exists(#r)"
        if self.item:
            raise ValueError("busy")
        self.item = kw["Item"]

    def check(self, kw):
        names, vals = kw["ExpressionAttributeNames"], kw["ExpressionAttributeValues"]
        for term in kw["ConditionExpression"].split(" AND "):
            field, val = term.split("=")
            if not self.item or self.item[names[field]] != vals[val]:
                raise ValueError("conflict")

    def update_item(self, **kw):
        self.check(kw)
        for term in kw["UpdateExpression"].removeprefix("SET ").split(","):
            field, val = term.split("=")
            self.item[kw["ExpressionAttributeNames"][field]] = kw["ExpressionAttributeValues"][val]

    def delete_item(self, **kw):
        self.check(kw)
        self.item = None


class Locks(unittest.TestCase):
    def setUp(self):
        self.g = m.Gate(DB())
        self.epoch = self.g.acquire("T01","lead")

    def step(self, mode, role, fn=lambda:None):
        self.g.step(mode,self.epoch,"T01",role,"worker",fn)

    def test_handoff(self):
        for op,role in zip(("hold","restore","verify","resume"),("R2","R4","R6","R2")):
            self.step(op,role)
        self.g.change(self.epoch,"T01","RESUMED",None,"R1","lead")
        self.assertIsNone(self.g.read())

    def test_stale(self):
        self.g.change(self.epoch,"T01","HELD",None,"R1","lead")
        self.g.acquire("T01","lead")
        self.assertRaises(ValueError,self.step,"hold","R2")

    def test_busy(self):
        task = Mock()
        self.assertRaises(ValueError,self.g.normal,"T02","R3","other",task)
        task.assert_not_called()

    def test_abort(self):
        self.assertRaises(ValueError,self.g.change,self.epoch,"T01","HELD",None,"R1","other")

    def test_wrong_order(self):
        self.assertRaises(ValueError,self.step,"resume","R2")

    def test_wrong_role(self):
        self.assertRaises(ValueError,self.step,"hold","R4")

    def test_hold_crash(self):
        self.assertRaises(OSError,self.step,"hold","R2",Mock(side_effect=OSError))
        self.assertEqual(self.g.read()["Stage"],"REVIEW_hold")
        self.assertRaises(ValueError,self.step,"hold","R2")

    def test_not_host(self):
        with patch.object(Path,"read_text",return_value="not-the-host"):
            self.assertRaises(ValueError,m.host_ready,"target")

    def test_running_guard(self):
        with patch.object(Path,"read_text",return_value="target"), patch.object(
                m.subprocess,"check_output",side_effect=["loaded","active"]):
            self.assertRaises(ValueError,m.host_ready,"target")


class Alarm(unittest.TestCase):
    def setUp(self):
        self.cfg={"Rules":[dict(ID=a.RULE,Status="Enabled",Filter={"Prefix":a.OBJECT},
            DeleteMarkerReplication={"Status":"Disabled"},
            Destination={"Bucket":"arn:aws:s3:::luanti-g4-world-vault-123-syd"})]}

    def test_preserve(self):
        new,spec=a.plan("123",self.cfg)
        self.assertEqual(new["Rules"][0]["Destination"].pop("Metrics"),{"Status":"Enabled"})
        self.assertEqual(self.cfg,new)
        self.assertEqual((spec["Statistic"],spec["Threshold"],spec["Period"]),("Sum",1,60))
        self.assertEqual({d["Name"] for d in spec["Dimensions"]},{"SourceBucket","DestinationBucket","RuleId"})

    def test_wrong_rule(self):
        self.cfg["Rules"][0]["Filter"]={"Prefix":""}
        self.assertRaises(ValueError,a.plan,"123",self.cfg)

    def test_order(self):
        _,spec=a.plan("123",self.cfg)
        self.assertTrue(a.same(dict(spec,Dimensions=spec["Dimensions"][::-1]),spec))
        self.assertFalse(a.same(dict(spec,AlarmActions=[]),spec))

    def test_read_only(self):
        client=Mock()
        api=client.return_value
        api.get_bucket_replication.return_value={"ReplicationConfiguration":self.cfg}
        api.describe_alarms.return_value={"MetricAlarms":[]}
        api.get_topic_attributes.return_value={"Attributes":{
            "TopicArn":a.plan("123",self.cfg)[1]["AlarmActions"][0],"SubscriptionsConfirmed":"1"}}
        self.assertFalse(a.reconcile({"account":"123","bucket":"fake"},client))
        api.put_bucket_replication.assert_not_called()
        api.put_metric_alarm.assert_not_called()


class Data(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.archive=self.root/"test.tgz"
        self.dest=self.root/"game"

    def bad(self,name,kind=tarfile.REGTYPE):
        with tarfile.open(self.archive,"w:gz") as tar:
            h=tarfile.TarInfo(name)
            h.type=kind
            tar.addfile(h)
        digest=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.assertRaisesRegex(ValueError,"refuse|unexpected",rc.restore,self.archive,self.dest,digest)

    def test_escape(self):
        self.bad("world/../oops")
        self.assertFalse((self.root/"oops").exists())

    def test_link(self):
        self.bad("world/map.sqlite",tarfile.SYMTYPE)

    def test_mod(self):
        self.bad("world/worldmods/start/init.lua")

    def test_hash(self):
        self.archive.write_bytes(b"bad")
        self.assertRaises(ValueError,rc.restore,self.archive,self.dest,"bad")
        self.assertFalse(self.dest.exists())

    def test_existing(self):
        self.archive.write_bytes(b"existing")
        self.dest.mkdir()
        digest=hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.assertRaises(FileExistsError,rc.restore,self.archive,self.dest,digest)


class Operator(unittest.TestCase):
    def setUp(self):
        self.db=DB()
        self.g=m.Gate(self.db)
        self.e=self.g.acquire("T01","R1-session")

    def hold(self,flag=True,pause="paused"):
        services=Mock()
        services.get_caller_identity.return_value={"UserId":"R2-session"}
        services.get_parameter.return_value={"Parameter":{"Name":m.r6.GATE,"Type":"String","Value":pause}}
        argv=["maintenance.py","hold","--ticket","T01","--role","R2","--approved","--epoch",self.e]
        if flag:
            argv.append("--stop-guard")
        with patch.object(m.r6,"config",return_value={"account":"3895","instance":"target"}), \
             patch.object(m.r6,"connect",return_value=lambda n:self.db if n=="dynamodb" else services), \
             patch.object(m.sys,"argv",argv), patch.object(Path,"read_text",return_value="target"), \
             patch.object(m.subprocess,"check_output",side_effect=["loaded","inactive","inactive",
                    "loaded","inactive","inactive","inactive"]):
            m.main()

    @patch.object(m.subprocess,"run")
    def test_explicit_stop(self,run):
        self.hold()
        run.assert_any_call(["systemctl","stop","g4guard.service"],check=True)
        self.assertEqual(self.g.read()["Stage"],"READY")

    @patch.object(m.subprocess,"run")
    def test_missing_consent(self,run):
        self.assertRaises(ValueError,self.hold,False)
        run.assert_not_called()
        self.assertEqual(self.g.read()["Stage"],"HELD")

    @patch.object(m.subprocess,"run")
    def test_r3_still_armed(self,run):
        self.assertRaises(ValueError,self.hold,True,"armed")
        run.assert_not_called()
        self.assertEqual(self.g.read()["Stage"],"REVIEW_hold")
