"""Replays the reported weaknesses. Offline: no AWS, game server or Slack."""
import contextlib, io, json, os, tempfile, time, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import proof as p
import r6_l5 as g
import receipt_auth as ra

KEY=bytes(range(32))
OTHER=bytes(range(1,33))

class Base(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.folder=self.root/"G4-A01"
        self.folder.mkdir()
    def put(self,n,t,state="up",key=KEY,level="INFO",name=None,**extra):
        r=dict(session="G4-A01",mode="live",seq=n,started=t,at=t+1,state=state,reason="handshake",level=level,**extra)
        (self.folder/f"{name or n:04d}.json").write_text(json.dumps(ra.sign(key,r) if key else r),encoding="utf8")
    def polls(self,actions,step=5):
        """Run the real watch loop. Each action runs before one poll; returns alerts."""
        clock,seen,todo=[1000.0],[],list(actions)
        def sleep(_):
            clock[0]+=step
            if not todo: raise KeyboardInterrupt
            todo.pop(0)()
        todo.pop(0)()
        with (patch.object(g.time,"time",lambda:clock[0]),patch.object(g.time,"monotonic",lambda:clock[0]),
              patch.object(g.time,"sleep",sleep),patch.object(g,"announce",lambda r:seen.append((r["level"],r["reason"])))):
            with contextlib.suppress(KeyboardInterrupt): g.watch(self.folder,60,KEY)
        return seen

class Receipts(Base):
    def test_unsigned_receipt_rejected(self):
        self.put(1,995,key=None)
        self.assertEqual(self.polls([lambda:None]),[("P2","bad_signature")])
    def test_wrong_key_rejected(self):
        self.put(1,995,key=OTHER)
        self.assertRaises(ra.BadSignature,g.latest,self.folder,KEY)
    def test_edited_receipt_rejected(self):
        self.put(1,995,"down",level="P2")
        f=self.folder/"0001.json"
        f.write_text(f.read_text().replace('"down"','"up"'))
        self.assertRaises(ra.BadSignature,g.latest,self.folder,KEY)
    def test_forged_9999_cannot_hide_down(self):
        self.put(1,995,"down",level="P2")
        got=self.polls([lambda:None,lambda:self.put(9999,1004,key=None)])
        self.assertEqual(got,[("P2","receipt_down"),("P2","bad_signature")])
    def test_copied_receipt_under_new_number_rejected(self):
        self.put(1,995,name=9999)
        self.assertEqual(self.polls([lambda:None]),[("P2","unreadable_or_wrong_mode")])
    def test_deleted_receipt_is_reported(self):
        self.put(1,985);self.put(2,995)
        got=self.polls([lambda:None,(self.folder/"0002.json").unlink])
        self.assertEqual(got[-1],("P2","receipt_rollback"))
    def test_missing_number_after_grace(self):
        self.put(1,940);self.put(3,1000)
        got=self.polls([lambda:None]*8)
        self.assertEqual(got[0],("INFO","receipt_up"))
        self.assertEqual(got[-1],("P2","sequence_gap"))
    def test_late_sync_is_not_a_gap(self):
        self.put(1,940);self.put(3,1000)
        got=self.polls([lambda:None,lambda:self.put(2,970)]+[lambda:None]*7)
        self.assertEqual(got,[("INFO","receipt_up")])
    def test_probe_receipts_are_accepted(self):
        with patch.object(g,"announce"):
            g.sample(self.folder,"live",g.Streak(),1000.25,1001.5,"up","handshake",1,KEY)
        self.assertEqual(g.latest(self.folder,KEY)["state"],"up")
    def test_live_receipt_needs_key(self):
        self.assertRaises(ra.SetupError,g.sample,self.folder,"live",g.Streak(),0,1,"up","x",1)

class Survival(Base):
    def test_bad_files_alert_and_watch_continues(self):
        huge='{"session":"G4-A01","mode":"live","seq":1,"state":"up","level":"INFO","at":1'+"0"*400+"}"
        for body in (huge,"["*4000+"]"*4000,"{}","[]","","\ufeff{",'{"at":NaN}',"x"*5000):
            with self.subTest(body[:20]):
                f=self.folder/"0001.json"
                f.write_text(body,encoding="utf8")
                got=self.polls([lambda:None]*3)
                self.assertEqual(got[0][0],"P2")
                f.unlink()
    def test_signed_huge_time_is_rejected(self):
        self.put(1,0,at_note="x")
        f=self.folder/"0001.json"
        r=json.loads(f.read_text());r["at"]=10**400
        f.write_text(json.dumps(ra.sign(KEY,r)))
        self.assertEqual(self.polls([lambda:None])[0],("P2","unreadable_or_wrong_mode"))
    def test_unexpected_error_does_not_stop_watch(self):
        with patch.object(g,"latest",side_effect=RuntimeError):
            self.assertEqual(self.polls([lambda:None]*3),[("P2","unreadable_or_wrong_mode")])

class Recovery(Base):
    def good(self,n=4):
        for i in range(1,n+1):self.put(i,i*30)
    def test_forged_receipts_give_no_clearance(self):
        for i in range(1,5):self.put(i,i*30,key=None)
        self.assertRaises(ra.BadSignature,p.recovery,self.folder,1,122,KEY)
    def test_signed_receipts_still_pass(self):
        self.good()
        r=p.recovery(self.folder,1,122,KEY)
        self.assertEqual((r["status"],r["ignored_after_asof"]),("OBSERVED_60S_ONLY",0))
    def test_asof_cannot_hide_later_failure(self):
        self.good()
        for i in (5,6,7):self.put(i,i*30,"down")
        r=p.recovery(self.folder,1,122,KEY)
        self.assertEqual((r["status"],r["failed_after_asof"],r["latest_state"]),("REVIEW",[5,6,7],"down"))
    def test_later_success_is_only_counted(self):
        self.good(5)
        r=p.recovery(self.folder,1,122,KEY)
        self.assertEqual((r["status"],r["ignored_after_asof"]),("OBSERVED_60S_ONLY",1))
    def test_removed_failure_leaves_a_gap(self):
        self.good();self.put(6,180)
        r=p.recovery(self.folder,1,122,KEY)
        self.assertEqual((r["status"],r["missing_ids"]),("REVIEW",[5]))
    def test_large_receipt_rejected(self):
        self.put(1,30,pad="x"*5000)
        self.assertRaises(ValueError,p.recovery,self.folder,1,60,KEY)

class Evidence(Base):
    def test_resealed_manifest_is_caught(self):
        a,m=self.folder/"a",self.root/"m.json"
        a.write_text("original")
        kept=p.seal(self.folder,m)["manifest_sha256"]
        self.assertEqual(p.verify(self.folder,m,kept.upper())["status"],"MATCH_MANIFEST_ONLY")
        a.write_text("tampered");m.unlink();p.seal(self.folder,m)
        self.assertEqual(p.verify(self.folder,m,kept)["status"],"REVIEW")
    def test_expected_value_is_required(self):
        with patch.object(p.sys,"argv",["proof.py","verify","a","b"]),contextlib.redirect_stderr(io.StringIO()):
            self.assertRaises(SystemExit,p.main)
        self.assertRaises(ValueError,p.verify,self.folder,self.root/"m.json","")
    def test_junction_rejected_on_every_python(self):
        (self.folder/"sub").mkdir()
        with patch.object(p.os,"lstat",lambda f:SimpleNamespace(st_reparse_tag=p.MOUNT_POINT if Path(f).name=="sub" else 0)):
            self.assertRaises(ValueError,p.inventory,self.folder)

class Setup(Base):
    def test_planted_aws_refused(self):
        real,tool,here=self.root/"cli",self.root/"tool",self.root/"work"
        for d in (real,tool,here):
            d.mkdir();(d/"aws.exe").write_text("x")
        find=lambda f:g.find_aws(str(f),here=tool,cwd=here)
        self.assertEqual(Path(find(real/"aws.exe")),real/"aws.exe")
        for bad in (tool/"aws.exe",here/"aws.exe","aws.exe",real/"none.exe"):
            self.assertRaises(ra.SetupError,find,bad)
    def test_aws_runs_by_absolute_path_only(self):
        self.assertRaises(FileNotFoundError,g.read_aws,"sts","get-caller-identity")
        cli=str(self.root/"aws.exe")
        with patch.object(g,"AWS_CLI",cli),patch.object(g.subprocess,"run",return_value=SimpleNamespace(stdout=b"{}")) as run:
            g.read_aws("sts","get-caller-identity")
        self.assertEqual(run.call_args[0][0][0],cli)
    def test_approval_window(self):
        f=self.root/"approval.json"
        good=dict(session="G4-A01",approved_by="R1",start="2026-01-01T15:00:00+08:00",end="2026-01-01T15:30:00+08:00")
        t=p.moment(good["start"])
        def check(data,minutes=10,now=t+60,session="G4-A01"):
            f.write_text(json.dumps(data))
            return g.approval(f,session,minutes,now)
        self.assertEqual(check(good)["approved_by"],"R1")
        for kw in (dict(minutes=30),dict(now=t-1),dict(now=t+1800),dict(session="G4-A02")):
            with self.subTest(kw):self.assertRaises(ra.SetupError,check,good,**kw)
        for bad in ({**good,"approved_by":" "},{**good,"start":"2026-01-01T15:00:00"},{**good,"end":5},{},[]):
            with self.subTest(bad):self.assertRaises(ra.SetupError,check,bad)
        self.assertRaises(ra.SetupError,g.approval,self.root/"none.json","G4-A01",10,t)
    def test_key_file(self):
        f=self.root/ra.KEY_NAME
        key=ra.create_key(f)
        self.assertEqual((len(key),ra.load_key(f)),(32,key))
        self.assertRaises(ra.SetupError,ra.create_key,f)
        self.assertRaises(ra.SetupError,ra.keep_key_out_of,f,self.root)
        ra.keep_key_out_of(f,self.folder)
        f.write_text("short")
        self.assertRaises(ra.SetupError,ra.load_key,f)

if __name__=="__main__":
    unittest.main(verbosity=2)
