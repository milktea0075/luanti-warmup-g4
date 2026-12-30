import unittest, tempfile, json
from pathlib import Path
import proof as p
from receipt_auth import sign
KEY=bytes(range(32))
class Fixture(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.folder=self.root/'case'
        self.folder.mkdir()
        self.m=self.root/'seal.json'
        self.b=p.read("baseline.example.json")
    def receipt(self,n,t,state='up',mode='live'):
        data=dict(started=t,at=t+1,state=state,reason='handshake',session="case",seq=n,mode=mode)
        (self.folder/f'{n:04d}.json').write_text(json.dumps(sign(KEY,data)))
    def test_scope(self):
        self.assertEqual(p.drift(self.b,self.b)['scope'],9)
        self.assertEqual(p.drift(self.b,p.read("current.example.json"))['changed'],['world_mount'])
    def test_unordered(self):
        self.assertEqual(p.drift(self.b,{**self.b,'monitor_routes':self.b['monitor_routes'][::-1]})['status'],'MATCH_SCOPE_ONLY')
    def test_gap(self):
        self.assertEqual(p.drift(self.b,{})['status'],'REVIEW')
    def test_modified_files(self):
        (self.folder/'a').write_text('1');(self.folder/'b').write_text('2')
        kept=p.seal(self.folder,self.m)['manifest_sha256']
        self.assertEqual(p.verify(self.folder,self.m,kept)['status'],'MATCH_MANIFEST_ONLY')
        (self.folder/'a').write_text('3');(self.folder/'b').unlink();(self.folder/'c').write_text('4')
        diff=p.verify(self.folder,self.m,kept)
        self.assertEqual([diff[x] for x in ('changed','missing','added')],[['a'],['b'],['c']])
    def test_no_overwrite(self):
        self.receipt(1,10);p.seal(self.folder,self.m)
        self.assertRaises(FileExistsError,p.seal,self.folder,self.m)
    def test_no_empty(self):
        self.assertRaises(ValueError,p.seal,self.folder,self.m)
    def test_no_self_reference(self):
        self.receipt(1,10)
        self.assertRaises(ValueError,p.seal,self.folder,self.folder/'sums.json')
    def test_simulation(self):
        self.receipt(1,10,mode='demo')
        self.assertRaises(ValueError,p.recovery,self.folder,0,100,KEY)
    def test_60s(self):
        for i in range(1,5):self.receipt(i,i*30)
        self.assertEqual(p.recovery(self.folder,1,122,KEY)['status'],'OBSERVED_60S_ONLY')
        self.assertEqual(p.recovery(self.folder,31,122,KEY)['status'],'TWO_FRESH_ONLY')
    def test_new_change(self):
        self.receipt(1,20);self.receipt(2,50)
        self.assertEqual(p.recovery(self.folder,20,70,KEY)['status'],'REVIEW')
    def test_stale(self):
        self.receipt(1,10);self.receipt(2,40)
        self.assertEqual(p.recovery(self.folder,0,116,KEY)['status'],'REVIEW')
    def test_number_gap(self):
        self.receipt(1,10);self.receipt(3,40)
        self.assertEqual(p.recovery(self.folder,0,42,KEY)['status'],'REVIEW')
    def test_unknown_resets(self):
        self.receipt(1,10);self.receipt(2,40);self.receipt(3,70,'unknown')
        self.assertEqual(p.recovery(self.folder,0,72,KEY)['status'],'REVIEW')
    def test_require_time_zone(self):
        self.assertRaises(ValueError,p.moment,'2026-12-24T16:51:28')
        self.assertEqual(p.moment('2026-12-24T16:51:28+08:00'),p.moment('2026-12-24T08:51:28Z'))
if __name__=="__main__":
    unittest.main(verbosity=2)
