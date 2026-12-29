"""Offline checks. No AWS connection, player login or game-server access."""
import contextlib, io, unittest, tempfile, json
from pathlib import Path
from unittest.mock import patch
import r6_l5 as g
KEY=bytes(range(32))

class Device(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder=Path(tmp.name)/"G4test"
        self.folder.mkdir()
        self.site={"account":"000000003895","instance":"i-abcdef12","vpc":"vpc-abcdef12","eni":"eni-abcdef12","group":"sg-abcdef12"}
        self.it={"InstanceId":self.site["instance"],"VpcId":self.site["vpc"],"State":{"Name":"running"},"PublicIpAddress":"1.1.1.1",
          "NetworkInterfaces":[{"NetworkInterfaceId":"eni-abcdef12","Association":{"PublicIp":"1.1.1.1"},"Groups":[{"GroupId":"sg-abcdef12"}]}]}
        self.aws=lambda service,*args: ({"Account":self.site["account"]} if service=="sts" else {"Reservations":[{"OwnerId":self.site["account"],"Instances":[self.it]}]})
        self.ok=lambda: True
        self.deny=lambda ip:self.fail("Unexpected game connection")
        self.st=g.Streak()
    def test_valid(self):
        self.assertEqual(g.observe(self.site,self.ok,self.aws,lambda ip:True)[0],"up")
    def test_wrong_account(self):
        self.assertEqual(g.observe(self.site,self.ok,lambda *a:{"Account":"other"},self.deny)[1],"account_unknown")
    def test_binding(self):
        self.it["NetworkInterfaces"][0]["Groups"]=[]
        self.assertEqual(g.observe(self.site,self.ok,self.aws,self.deny)[1],"binding_unknown")
    def test_no_public_ip(self):
        del self.it["PublicIpAddress"]
        self.assertEqual(g.observe(self.site,self.ok,self.aws,self.deny)[1],"address_unknown")
    def test_failed_read(self):
        def bad(*args):raise OSError()
        self.assertEqual(g.observe(self.site,self.ok,bad,self.deny)[0],"unknown")
    def test_wrong_vpc_eni_instance(self):
        for k in ("vpc","eni","instance"):
            self.assertEqual(g.observe({**self.site,k:"no"},self.ok,self.aws,self.deny)[0],"unknown")
    def test_stopped(self):
        self.it["State"]["Name"]="stopped"
        self.assertEqual(g.observe(self.site,self.ok,self.aws,self.deny)[1],"host_not_running")
    def test_window(self):
        self.assertEqual(g.observe(self.site,lambda:False,self.aws,self.deny)[1],"window_closed")
    def test_timeout(self):
        self.assertEqual(g.observe(self.site,self.ok,self.aws,lambda ip:False)[0],"down")
    def test_two_fails(self):
        self.assertEqual(self.st.change(0,"down")[0],"P3")
        self.assertEqual(self.st.change(30,"down")[0],"P2")
    def test_network_error(self):
        def err(ip):raise OSError()
        self.assertEqual(g.observe(self.site,self.ok,self.aws,err)[0],"unknown")
    def test_recovery(self):
        for i,v in enumerate(("down","down","up")):r=self.st.change(i*30,v)
        self.assertEqual(r[0],"P2")
        self.assertEqual(self.st.change(90,"up"),("INFO","reachable_only"))
    def test_gap(self):
        self.st.change(0,"down")
        self.assertEqual(self.st.change(60,"down"),("P2","sample_gap"))
        self.assertEqual(self.st.n,1)
    def test_unknown_resets(self):
        for i,v in enumerate(("up","unknown","up")):r=self.st.change(i*30,v)
        self.assertEqual((r[0],self.st.n),("P2",1))
    def test_no_doublecount(self):
        self.st.change(55,"up")
        for t in (55,36,64):self.assertIsNone(self.st.change(t,"down"))
    def test_watch(self):
        self.assertEqual(g.watch_state(None,75,0)[0],"P2")
        self.assertEqual(g.watch_state(None,74,0)[0],"INFO")
        self.assertEqual(g.watch_state(dict(at=0),76,0)[0],"P2")
        self.assertEqual(g.watch_state(dict(at=93),76,0)[1],"clock_error")
    def test_demo_not_live(self):
        with contextlib.redirect_stdout(io.StringIO()):g.demo(self.folder)
        self.assertRaises(ValueError,g.latest,self.folder,KEY)
    def test_record_immutable_by_program(self):
        p=self.folder/"0001.json"
        g.record(p,dict(test=True))
        self.assertRaises(FileExistsError,g.record,p,{})
    def test_fixed_every_30_for_120min(self):
        tick=[0.]
        def tm():return tick[0]
        def sleep(n):tick[0]+=n
        def observed(s,a):
            self.assertTrue(a()); sleep(3);return "up","test"
        cap=[]
        with patch.object(g,"record",lambda file,r:cap.append(r)),patch.object(g,"announce"):
            g.monitor(self.folder,None,120,tm,tm,sleep,observed,KEY)
        self.assertEqual([r["started"] for r in cap],list(range(0,7200,30)))
    def test_wakeup_no_burst(self):
        tick=[0.]
        def tm():return tick[0]
        def sleep(n):tick[0]+=n
        def observed(s,a):
            if tm()==0:sleep(77)
            return "up","test"
        cap=[]
        with patch.object(g,"record",lambda file,r:cap.append(r)),patch.object(g,"announce"):
            g.monitor(self.folder,None,2,tm,tm,sleep,observed,KEY)
        self.assertEqual([r["started"] for r in cap],[0,90])
        self.assertEqual(cap[-1]["advice"],"sample_gap")
    def test_incomplete_roster(self):
        self.assertRaises(ValueError,g.enrollment,"roster.example.json")
    def test_explicit_activation(self):
        with patch.object(g.sys,"argv",["r6_l5.py","probe","--session","try"]),contextlib.redirect_stderr(io.StringIO()):
            self.assertRaises(SystemExit,g.main)
    def test_simulated_socket(self):
        with patch.object(g.socket,"socket") as m:
            sock=m.return_value.__enter__.return_value
            sock.recv.return_value=bytes.fromhex("4f45740300010003000000010101")
            self.assertTrue(g.check_game("fixture"))
            self.assertEqual(sock.connect.call_args[0][0][1],30000)
    def test_watch_reads_fresh(self):
        with patch.object(g,'announce'):
            g.sample(self.folder,'live',self.st,0,1,'down','test',1,KEY)
            g.sample(self.folder,'live',self.st,30,31,'down','test',2,KEY)
        self.assertEqual(g.watch_state(g.latest(self.folder,KEY),32,0),('P2','receipt_down'))
if __name__=="__main__":
    unittest.main(verbosity=2)
