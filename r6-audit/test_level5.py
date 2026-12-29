"""Offline regression suite. Synthetic signed samples, temporary keys, fake AWS and relay."""
from contextlib import redirect_stdout
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

import l5_core
import l5_log as log
import l5_snapshot as snap
import level5 as app

CORE = l5_core.load()
AUTH, R5, PROOF = CORE
SID = "LOCAL-01"
T = 1800000000
KEY = b"offline example only".ljust(32, b"0")
C = dict(account="000000000000", bucket="fixture", instance="i-test", group="sg-test")
BASE = dict(game_instance="i-test", network_interface="nic", security_groups=["sg-test"],
            udp30000_sources=["192.0.2.0/24"], world_mount="/example", world_id="world-A",
            container_image="v1", backup_versioning="Enabled", monitor_routes=["cloud", "player"],
            vpc="vpc-test", elastic_ip="192.0.2.1", nacl="acl", ingress="rules", guard_mode="paused")


class Drill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.path = self.base / "local" / SID
        self.folder = self.base / "receipts" / SID
        self.folder.mkdir(parents=True)
        self.db = log.journal(self.path, SID, "INC-01")
        self.addCleanup(self.db.close)
        self.obs = app.Observer(CORE, self.folder, KEY, T)
        self.machine = R5.Streak()
        self.cloud = dict(session=SID, at=snap.iso(T), ec2=True, backup_at=snap.iso(T-120),
                          config={k: v for k, v in BASE.items() if k not in snap.GUEST})
        self.team = dict(session=SID, at=snap.iso(T), evidence_ref="E-12", last_change=snap.iso(T-1),
                         config={k: BASE[k] for k in snap.GUEST}, docker=True, listening=True,
                         network_ok=True, original_player=True, world_ok=True, progress_ok=True,
                         restore_test=True, primary_monitor=True, independent_monitor=True)
        self.baseline = dict(session=SID, approval_ref="APP-123", config=BASE.copy())
        self.put()

    def put(self):
        for name, data in (("baseline", self.baseline), ("cloud", self.cloud), ("team", self.team)):
            snap.write_json(self.path / (name + ".json"), data)

    def sample(self, n, state="up", elapsed=None):
        start = T + ((n - 1) * 30 if elapsed is None else elapsed)
        reason = dict(up="handshake", down="no_valid_reply", unknown="aws_read_failed")[state]
        with redirect_stdout(io.StringIO()):
            R5.sample(self.folder, "live", self.machine, start, start + 1, state, reason, n, KEY)

    def check(self, offset=1, full=True):
        with redirect_stdout(io.StringIO()):
            return app.evaluate(self.path, self.db, self.obs, T + offset, full)

    def test_initial_forms_never_approve(self):
        app.blank_forms(self.path, SID, PROOF)
        self.assertIn("baseline_unverified", self.check()["problems"])

    def test_heartbeat_threshold_and_restart_dedup(self):
        self.sample(1)
        self.assertNotIn("heartbeat_missing", self.check(75)["problems"])
        self.assertEqual(self.check(76)["problems"], {"heartbeat_missing": ("P2", "R5/R6")})
        self.obs = app.Observer(CORE, self.folder, KEY, T+77)
        self.assertEqual(self.check(78)["pending_ack"], [1])

    def test_no_samples_monitor_only(self):
        self.assertFalse(self.check(74, False)["problems"])
        self.assertEqual(list(self.check(75, False)["problems"]), ["heartbeat_missing"])

    def test_first_failure_second_failure(self):
        self.sample(1, "down")
        self.assertEqual(self.check()["problems"]["receipt_down"], ("P3", "R5"))
        self.sample(2, "down")
        self.assertEqual(self.check(31)["problems"]["receipt_down"], ("P2", "R2/R3"))

    def test_probe_unknown_not_outage(self):
        self.sample(1, "unknown")
        self.assertEqual(self.check()["problems"], {"receipt_unknown": ("P2", "R5/R6")})

    def test_signature_error_and_readback_survives_correction(self):
        f = self.folder / "0001.json"
        f.write_text("{}")
        self.assertIn("bad_signature", self.check()["problems"])
        f.unlink()
        self.sample(1)
        self.assertEqual(self.check(2)["pending_ack"], [1])

    def test_old_corruption_checked_not_only_latest(self):
        self.sample(1)
        self.sample(2)
        (self.folder / "0001.json").write_text("{}")
        self.assertIn("bad_signature", self.check(31)["problems"])

    def test_sequence_rollback(self):
        self.sample(1)
        self.sample(2)
        self.check(31)
        (self.folder / "0002.json").unlink()
        self.assertIn("receipt_rollback", self.check(32)["problems"])

    def test_sync_gap_grace_and_no_clearance(self):
        self.sample(2)
        self.assertFalse(self.check(31)["problems"])
        self.assertEqual(self.check(60)["status"], "REVIEW")
        self.assertIn("sequence_gap", self.check(61)["problems"])

    def test_no_counting_two_copies_as_independent(self):
        self.team["config"]["monitor_routes"] = ["cloud", "CLOUD"]
        self.put()
        self.assertIn("two_distinct_routes", self.check()["missing"])

    def test_drift_nacl_and_image(self):
        self.cloud["config"]["nacl"] = "changed"
        self.team["config"]["container_image"] = "new"
        self.put()
        out = self.check()
        self.assertEqual(out["changed"], ["container_image", "nacl"])
        self.assertEqual(out["problems"]["drift_nacl"][1], "R3")

    def test_parallel_faults(self):
        self.team.update(world_ok=False, docker=False, network_ok=False)
        self.cloud.update(ec2=False)
        self.put()
        problems = self.check()["problems"]
        self.assertEqual({v[1] for v in problems.values()}, {"R2", "R3", "R2/R4"})

    def test_healthy_receipt_wrong_progress(self):
        self.sample(1)
        self.team["progress_ok"] = False
        self.put()
        self.assertIn("failed_progress_ok", self.check()["problems"])

    def test_backup_boundaries(self):
        for age, status in ((None, "backup_unknown"), (-1, "backup_unknown"), (360, "recent"),
                            (361, "backup_warning"), (600, "backup_warning"), (601, "backup_stale")):
            with self.subTest(age=age):
                self.assertEqual(app.backup_state(age), status)

    def test_fresh_cloud_old_backup(self):
        self.cloud["backup_at"] = snap.iso(T - 650)
        self.put()
        self.assertEqual(self.check()["problems"]["backup_stale"], ("P2", "R4"))

    def test_stale_source_invalidates_recent_backup(self):
        self.cloud.update(at=snap.iso(T-151), backup_at=snap.iso(T-1))
        self.put()
        out = self.check()
        self.assertEqual(out["backup"], "backup_unknown")
        self.assertIn("cloud_stale", out["problems"])

    def test_future_and_missing_timestamps(self):
        self.cloud["backup_at"] = snap.iso(T+30)
        self.team["at"] = ""
        self.put()
        out = self.check()
        self.assertIn("backup_unknown", out["problems"])
        self.assertIn("fresh_team_report", out["missing"])

    def test_wrong_session(self):
        self.team["session"] = "OTHER"
        self.cloud["session"] = "OTHER"
        self.put()
        self.assertIn("cloud_stale", self.check()["problems"])
        self.assertIn("fresh_team_report", self.check()["missing"])

    def run_until(self, end=91, full=True):
        for i in range(1, end+1, 5):
            if i % 30 == 1:
                self.sample(i//30+1)
            out = self.check(i, full)
            if i < 91:
                self.assertEqual(out["status"], "REVIEW")
        return out

    def test_fresh_samples_with_all_evidence_only_offer_review(self):
        self.assertEqual(self.run_until()["status"], "HANDOFF_TO_R1")

    def test_no_clearance_in_receipt_only_mode(self):
        self.assertEqual(self.run_until(full=False)["status"], "REVIEW")

    def test_missing_player_cannot_pass(self):
        self.team["original_player"] = None
        self.put()
        self.assertIn("original_player", self.run_until()["missing"])

    def test_change_requires_new_evidence(self):
        self.run_until()
        self.team["last_change"] = snap.iso(T+92)
        self.put()
        self.assertIn("post_change_evidence", self.check(96)["missing"])

    def test_watch_interruption_resets_timer(self):
        self.run_until(61)
        self.sample(4)
        self.assertEqual(self.check(91)["status"], "REVIEW")

    def test_pending_claim_blocks_handoff(self):
        log.mutate(self.db, "claim", T, "A-01", "host", "R2")
        self.assertIn("pending_host", self.run_until()["missing"])


    def test_duplicate_session_refused(self):
        with self.assertRaises(FileExistsError):
            log.journal(self.path, SID, "INC-02")

    def test_rollbacks_after_restart_detected(self):
        self.sample(1)
        self.check()
        (self.folder / "0001.json").unlink()
        with patch.object(app, "PRIVATE", self.base), patch.object(app, "cycle", lambda m,s,f: f()):
            key_file = self.base / "test.key"
            key_file.write_text(KEY.hex())
            args = type("Args", (), dict(root=self.folder.parent, session=SID, key=key_file,
                                        minutes=2, full=False, send_mail=False))
            with redirect_stdout(io.StringIO()), patch.object(app.time, "time", return_value=T+6):
                app.watch(self.path, self.db, args, CORE)
        self.assertEqual(self.db.execute("SELECT code FROM alarm").fetchone()[0], "receipt_rollback")

    def test_ack_timer_persists_across_sessions_of_program(self):
        evt = {"host_down": ("P2", "R2")}
        self.assertEqual(len(log.alerts(self.db, T, evt)), 1)
        with log.journal(self.path, SID) as db:
            self.addCleanup(db.close)
            self.assertEqual(log.alerts(db, T+29, evt), [])
            self.assertEqual(log.alerts(db, T+30, evt), [(1, "readback_overdue", "R1")])
            self.assertEqual(log.alerts(db, T+60, evt), [])
            log.mutate(db, "ack", T+61, "CALL-01", by="R1", event=1)
            self.assertFalse(log.pending(self.db))
            log.alerts(db, T+62, {})
            self.assertEqual(log.alerts(db, T+63, evt)[0][0], 2)

    def test_ack_does_not_clear_failure(self):
        self.check(75)
        log.mutate(self.db, "ack", T+76, "CALL-01", by="R5", event=1)
        out = self.check(77)
        self.assertIn("heartbeat_missing", out["problems"])
        self.assertFalse(out["pending_ack"])

    def test_no_self_ack(self):
        self.check(75)
        with self.assertRaises(ValueError):
            log.mutate(self.db, "ack", T+80, "CALL-01", by="R6", event=1)

    def test_hold_keeps_observing_and_refuses_claim(self):
        log.mutate(self.db, "hold", T, "JOB-01")
        with self.assertRaises(ValueError):
            log.mutate(self.db, "claim", T+1, "JOB-01", "host", "R2")
        self.assertIn("heartbeat_missing", self.check(75)["problems"])

    def test_only_r1_manual_release(self):
        log.mutate(self.db, "hold", T, "JOB-01")
        with self.assertRaises(ValueError):
            log.mutate(self.db, "manual", T+1, "REL-01", by="R3")

    def test_unknown_outcome_locks_even_after_restart(self):
        log.mutate(self.db, "claim", T, "REQ-1", "network", "R3")
        log.mutate(self.db, "result", T+1, "EV-02", "network", "R3", "unknown")
        other = log.journal(self.path, SID)
        self.addCleanup(other.close)
        with self.assertRaises(ValueError):
            log.mutate(other, "claim", T+2, "REQ-3", "world", "R4")
        log.mutate(other, "manual", T+3, "REL-1", by="R1")
        with self.assertRaises(sqlite3.IntegrityError):
            log.mutate(other, "claim", T+4, "REQ-2", "network", "R3")
        self.assertIn("locked_network", self.check(6)["problems"])

    def test_owner_and_repeat(self):
        with self.assertRaises(ValueError):
            log.mutate(self.db, "claim", T, "REQ-1", "world", "R2")
        log.mutate(self.db, "claim", T, "REQ-1", "world", "R4")
        log.mutate(self.db, "result", T+1, "EV-1", "world", "R4", "ok")
        with self.assertRaises(sqlite3.IntegrityError):
            log.mutate(self.db, "claim", T+2, "REQ-2", "world", "R4")

    def test_core_zip_allowlist(self):
        archive = self.base / "fixture.zip"
        target = self.base / "core"
        with zipfile.ZipFile(archive, "w") as z:
            for name in l5_core.PIN:
                z.write(Path(PROOF.__file__).parent / name, "src/security-fix/" + name)
            z.writestr("src/security-fix/receipt.key", "fixture")
        l5_core.install(archive, target)
        self.assertEqual({p.name for p in target.iterdir()}, set(l5_core.PIN))
        with self.assertRaises(ValueError):
            l5_core.checked("proof.py", b"unapproved")

    def test_invalid_session_ids(self):
        for s in ("..", "../outside", "NUL", "LPT3", "", "a b"):
            with self.assertRaises(ValueError):
                log.code(s)


    def test_clock_rollback(self):
        self.check(25)
        self.assertIn("clock_error", self.check(20)["problems"])

    def test_recorded_repair_invalidates_old_attestation(self):
        self.run_until()
        log.mutate(self.db, "claim", T+92, "A-02", "host", "R2")
        log.mutate(self.db, "result", T+93, "EV-02", "host", "R2", "ok")
        self.assertIn("post_change_evidence", self.check(96)["missing"])

    def test_prior_failure_is_never_cleared_by_hold_override(self):
        log.mutate(self.db, "claim", T, "REQ-1", "host", "R2")
        log.mutate(self.db, "result", T+1, "EV-02", "host", "R2", "failed")
        log.mutate(self.db, "manual", T+2, "REL-1", by="R1")
        self.assertIn("locked_host", self.check(3)["problems"])

    def test_zero_values_do_not_count_as_team_evidence(self):
        self.team.update(progress_ok=1, world_ok="true", original_player=None)
        self.put()
        self.assertTrue(set(("progress_ok", "world_ok", "original_player"))
                        .issubset(self.check()["missing"]))

    def test_simulated_ten_minute_watch(self):
        now = [0]
        seq = []
        def advance(seconds):
            now[0] += seconds
        def tick():
            if now[0] % 30 == 0:
                self.sample(1 + now[0] // 30)
            report = self.check(now[0] + 1, full=False)
            self.assertFalse(report["problems"])
            self.assertEqual(report["status"], "REVIEW")
            seq.append(report["sequence"])
        app.cycle(10, 5, tick, timer=lambda: now[0], sleep=advance)
        self.assertEqual(set(seq), set(range(1, 21)))
        self.assertEqual(len(seq), 120)

    def test_bad_input_signature_never_reaches_relay(self):
        (self.folder / "0001.json").write_text("bad file with private data")
        with patch.object(log, "notify", return_value="local") as sent, redirect_stdout(io.StringIO()):
            app.evaluate(self.path, self.db, self.obs, T+1)
        self.assertEqual(sent.call_args.args[0], [(1, "invalid_receipt", "R5/R6")])

    def test_actual_commands_with_no_network(self):
        with patch.object(app, "PRIVATE", self.base / "other"), redirect_stdout(io.StringIO()):
            app.main(["start", "--session", SID, "--incident", "SIM001"])
            app.main(["hold", "--session", SID, "--ref", "TEMP-1"])
            app.main(["status", "--session", SID])
            app.main(["manual", "--session", SID, "--ref", "R1-R", "--by", "R1"])
            app.main(["claim", "--session", SID, "--resource", "network", "--by", "R3", "--ref", "R1-X"])
            app.main(["result", "--session", SID, "--resource", "network", "--by", "R3", "--ref", "LOG-2",
                      "--outcome", "ok"])

    def test_receipt_root_forbids_local_state(self):
        opts = type("Args", (), dict(root=self.base, session=SID, key=self.base / "fake"))
        with self.assertRaises(ValueError):
            app.watch(self.path, self.db, opts, CORE)


    def test_120_minutes_with_one_drift_and_review_reset(self):
        # Synthetic clock. Observe every five seconds, sample every thirty.
        for i in range(0, 7200, 5):
            if i % 30 == 0:
                self.sample(i // 30 + 1)
            if i % 60 == 0:
                self.cloud.update(at=snap.iso(T+i), backup_at=snap.iso(T+(i//320)*320))
                self.team.update(at=snap.iso(T+i))
                self.put()
            if i == 3600:
                self.cloud["config"]["guard_mode"] = "armed"
                self.put()
            if i == 3640:
                self.cloud["config"]["guard_mode"] = "paused"
                self.team.update(last_change=snap.iso(T+i-1), at=snap.iso(T+i))
                self.cloud.update(at=snap.iso(T+i))
                self.put()
                log.mutate(self.db, "ack", T+i, "CALL-TEST", event=1, by="R1")
            out = self.check(i+1)
            if 3600 <= i < 3640:
                self.assertIn("drift_guard_mode", out["problems"])
            # After the change, fresh successes at 3661,3691. Earliest handoff 3751.
            if 3600 <= i < 3750:
                self.assertEqual(out["status"], "REVIEW")
            if i == 3750:
                self.assertEqual(out["status"], "HANDOFF_TO_R1")
        self.assertEqual(out["sequence"], 240)
        self.assertEqual(out["missing_ids"], [])
        self.assertEqual(out["status"], "HANDOFF_TO_R1")
        rows = list(self.db.execute("SELECT * FROM alarm"))
        self.assertEqual(len(rows), 1)
        self.assertIsNotNone(rows[0]["escalation"])


class BackupChannel(unittest.TestCase):
    @patch("smtplib.SMTP_SSL")
    def test_default_local_only(self, relay):
        self.assertEqual(log.notify([(1, "heartbeat_missing", "R5")]), "local")
        relay.assert_not_called()

    @patch("smtplib.SMTP_SSL")
    def test_accepted_only_no_secret(self, relay):
        sender = relay.return_value.__enter__.return_value
        sender.send_message.return_value = {}
        settings = ["mail.invalid", "a@example.invalid", "b@example.invalid", "acct", "private-test"]
        result = log.notify([(1, "receipt_down", "R2/R3")], settings)
        self.assertEqual(result, "relay_accepted")
        mail = sender.send_message.call_args.args[0]
        self.assertIn("receipt_down", mail.get_content())
        self.assertNotIn("private-test", mail.as_string())

    @patch("smtplib.SMTP_SSL", side_effect=TimeoutError)
    def test_timeout_retains_phone_fallback(self, _):
        status = log.notify([(1, "host_down", "R2")], ["relay.invalid", "a", "b", "c", "d"])
        self.assertEqual(status, "relay_error_call_now")


class Sources(unittest.TestCase):
    def setUp(self):
        self.services = {s: Mock() for s in ("ec2", "s3", "ssm")}
        self.s3 = self.services["s3"]
        self.s3.head_object.return_value = dict(LastModified=datetime.fromtimestamp(T-90, timezone.utc),
                                                ContentLength=500, VersionId="v1")
        self.s3.get_bucket_versioning.return_value = {"Status": "Enabled"}
        self.services["ssm"].get_parameter.return_value = {"Parameter": dict(
            Name=app.r6.GATE, Type="String", Value="paused")}
        self.ec = self.services["ec2"]
        nic = dict(NetworkInterfaceId="nic", Groups=[dict(GroupId=C["group"])], SubnetId="sub",
                   Association={"PublicIp": "192.0.2.1"})
        self.item = dict(InstanceId=C["instance"], State=dict(Name="running"), VpcId="vpc",
                         NetworkInterfaces=[nic])
        self.ec.describe_instances.return_value = dict(
            Reservations=[dict(OwnerId=C["account"], Instances=[self.item])])
        self.ec.describe_addresses.return_value = {"Addresses": [dict(PublicIp="192.0.2.1")]}
        self.acl = dict(NetworkAclId="acl", Entries=[dict(RuleNumber=120, RuleAction="deny")])
        self.ec.describe_network_acls.return_value = {"NetworkAcls": [self.acl]}
        self.ec.get_paginator.return_value.paginate.return_value = [{"SecurityGroupRules": [
            dict(IpProtocol="udp", FromPort=30000, ToPort=30000, IsEgress=False, CidrIpv4="192.0.2.0/24"),
            dict(IpProtocol="-1", IsEgress=True, CidrIpv4="0.0.0.0/0")]}]

    def get(self):
        return snap.collect(C, self.services.__getitem__, SID, lambda: T)

    def test_metadata_only(self):
        data = self.get()
        self.assertFalse(data["unavailable"])
        self.assertEqual(data["config"]["udp30000_sources"], ["192.0.2.0/24"])
        self.s3.head_object.assert_called_once_with(
            Bucket="fixture", Key="world/world.tar.gz", ExpectedBucketOwner=C["account"])
        self.s3.get_object.assert_not_called()
        self.services["ssm"].put_parameter.assert_not_called()

    def test_backup_denied_independent(self):
        self.s3.head_object.side_effect = PermissionError
        out = self.get()
        self.assertTrue(out["ec2"])
        self.assertNotIn("backup_at", out)
        self.assertEqual(out["unavailable"], ["backup"])

    def test_ignore_deleted_and_empty(self):
        for bad in (dict(DeleteMarker=True), dict(ContentLength=0), dict(VersionId="null")):
            self.s3.head_object.return_value.update(bad)
            self.assertNotIn("backup_at", self.get())
            self.s3.head_object.return_value.update(DeleteMarker=False, ContentLength=500, VersionId="v1")

    def test_wrong_binding_no_second_target(self):
        self.item["InstanceId"] = "different"
        data = self.get()
        self.assertNotIn("ec2", data)
        self.assertIn("host", data["unavailable"])
        self.ec.describe_addresses.assert_not_called()

    def test_nacl_order_and_canonicalization(self):
        a = self.get()["config"]["nacl"]
        self.acl["Entries"][0]["RuleNumber"] = 130
        self.assertNotEqual(a, self.get()["config"]["nacl"])
        self.assertEqual(snap.fingerprint(["one", "two"]), snap.fingerprint(["two", "one"]))


if __name__ == "__main__":
    unittest.main()

