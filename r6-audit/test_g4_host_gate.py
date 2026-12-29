import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import g4_host_gate as h


class Host(unittest.TestCase):
    def setUp(self):
        self.units = [h.GUARD, h.BACKUP, h.TNT[0]]
        self.good = dict(ConsumedCapacity=dict(TableName=h.TABLE))
        self.row = dict(Resource=dict(S=h.KEY), Stage=dict(S='HELD'))

    def test_empty(self):
        with patch.object(h,'aws',return_value=self.good) as api:
            self.assertIsNone(h.stage())
            args = api.call_args.args
            self.assertIn('--consistent-read',args)
            self.assertIn('#r,#s',args)
            self.assertEqual(args[:2],('dynamodb','get-item'))

    def test_unreadable(self):
        for obj in ({}, {'ConsumedCapacity':{}}, dict(self.good,Item={}),
                    dict(self.good,Item=dict(self.row,Resource=dict(S='elsewhere')))):
            with patch.object(h,'aws',return_value=obj):
                self.assertRaises(ValueError,h.stage)

    def test_gate_on(self):
        with patch.object(h,'aws',return_value=dict(self.good,Item=self.row)):
            for unit in self.units:
                self.assertEqual(h.condition(unit),1)

    def test_unknown(self):
        for unit in self.units:
            self.assertFalse(h.permits(unit,'UNKNOWN'))
            self.assertFalse(h.permits(unit,'REVIEW_hold'))
            self.assertFalse(h.permits(unit,'RUNNING_restore'))
            self.assertTrue(h.permits(unit,None))
        self.assertRaises(ValueError,h.permits,'something.service',None)

    def test_resume(self):
        for stage in ('RUNNING_resume','SHORT','RESUMED'):
            self.assertTrue(h.permits(h.GUARD,stage))
            self.assertFalse(h.permits(h.BACKUP,stage))
            self.assertFalse(h.permits(h.TNT[1],stage))

    def test_fail_closed(self):
        with patch.object(h,'aws',side_effect=OSError):
            self.assertRaises(OSError,h.condition,h.BACKUP)

    def test_busy(self):
        for busy in ('active','activating','deactivating','failed'):
            with patch.object(h,'prop',return_value=busy):
                self.assertRaises(ValueError,h.verify_stopped,self.units)

    def test_job(self):
        with patch.object(h,'prop',side_effect=lambda u,k:'inactive' if k=='ActiveState' else '23'):
            self.assertRaises(ValueError,h.verify_stopped,self.units)

    def test_drained(self):
        with patch.object(h,'prop',side_effect=lambda u,k:'inactive' if k=='ActiveState' else ''):
            h.verify_stopped(self.units)

    def test_missing_timer(self):
        with patch.object(h,'prop',return_value='not-found'):
            self.assertRaises(ValueError,h.select_units)

    def test_ambiguous(self):
        with patch.object(h,'prop',return_value='loaded'):
            self.assertRaises(ValueError,h.select_units)

    def test_dropin(self):
        for u in self.units:
            self.assertIn(b'ExecCondition=',h.dropin(u))
            self.assertNotIn(b'ExecStart=',h.dropin(u))

    def test_install(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            with patch.object(h,'ROOT',p), patch.object(h,'PROGRAM',p/'code'/'tool.py'), \
                 patch.object(h,'stage',return_value=None),patch.object(h,'trusted',return_value=True), \
                 patch.object(h,'reload_units') as reload,patch.object(h,'verify') as verify:
                h.install(self.units)
                h.checked_files(h.files(self.units))
                h.install(self.units)
                reload.assert_called_once()
                self.assertEqual(verify.call_count,2)

    def test_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)
            with patch.object(h,'ROOT',p), patch.object(h,'PROGRAM',p/'code'/'tool.py'), \
                 patch.object(h,'stage',return_value=None),patch.object(h,'trusted',return_value=True), \
                 patch.object(h,'reload_units') as reload,patch.object(h,'verify',side_effect=ValueError):
                self.assertRaises(ValueError,h.install,self.units)
                self.assertFalse(any(path.exists() for path in h.files(self.units)))
                self.assertEqual(reload.call_count,2)
