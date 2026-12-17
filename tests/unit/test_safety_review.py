from __future__ import annotations

import io
import os
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pynextcloud_sync.core.exclusions import ExclusionMatcher, RESTORE_TEMP_PATTERN
from pynextcloud_sync.core.safety import SafetyAlert, SafetyGuard, SafetyManifest, scan_inventory
from pynextcloud_sync.core.safety_review import (
    ReviewAction, ReviewSession, ReviewedRecovery, SafetyReviewError,
    SafetyReviewPlan, download_reviewed_file,
)


class Logger:
    def info(self, *_): pass
    def error(self, *_): pass


class SafetyReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "mirror"
        self.root.mkdir()
        self.account = {
            "server_url": "https://cloud.example.invalid/nextcloud",
            "login_name": "fixture", "local_root": str(self.root),
        }
        self.config = types.SimpleNamespace(data={
            "account": self.account,
            "sync": {"exclude_patterns": [], "exclude_patterns_enabled": True},
            "network": {},
            "safety": {"guard_enabled": True, "deletion_count_threshold": 3,
                       "deletion_percent_threshold": 90},
        })
        self.manifest = SafetyManifest(self.base / "manifest.json")
        self.guard = SafetyGuard(self.config, Logger(), self.manifest)
        self.files = ("folder/a.txt", "folder/b.txt", "folder/c.txt", "folder/d.txt",
                      "untouched.txt", "newly-missing.txt")
        (self.root / "folder").mkdir()
        (self.root / ".sync_fixture.db").touch()
        for p in self.files:
            (self.root / p).write_bytes(("fixture " + p).encode())
        self.manifest.save(self.account, scan_inventory(self.root, ExclusionMatcher([])))
        for p in self.files[:3]:
            (self.root / p).unlink()
        self.alert = self.guard.check()
        self.assertIsNotNone(self.alert)
        self.downloads = []

    def plan(self, restore=()):
        return SafetyReviewPlan.create(self.alert, {
            p: ReviewAction.RESTORE if p in restore else ReviewAction.DELETE
            for p in self.alert.missing_paths
        })

    def recover(self, plan, download=None, cancelled=None):
        def fake_download(account, network, password, relative, target, check):
            check()
            self.downloads.append(relative)
            target.write(("remote " + relative).encode())
        with patch("pynextcloud_sync.core.safety_review.state_dir", return_value=self.base / "state"):
            return ReviewedRecovery(
                self.guard, self.account.copy(), {}, "fixture-secret",
                cancelled or threading.Event(), download=download or fake_download,
            ).apply(plan)

    def test_initial_decisions_and_countdown(self):
        clock = [100.0]
        session = ReviewSession(self.alert, clock=lambda: clock[0])
        self.assertFalse(session.ready)
        self.assertEqual(set(session.actions.values()), {ReviewAction.DELETE})
        self.assertFalse(session.selected)
        session.start()
        self.assertEqual(session.seconds, 5)
        clock[0] += 4.99
        self.assertFalse(session.ready)
        self.assertEqual(session.seconds, 1)
        clock[0] += .02
        self.assertTrue(session.ready)
        session.assign((self.files[0],), ReviewAction.PENDING)
        self.assertFalse(session.ready)
        session.assign((self.files[0],), ReviewAction.RESTORE)
        self.assertTrue(session.ready)

    def test_plan_rejects_extra_missing_pending_and_structural_paths(self):
        choices = dict.fromkeys(self.alert.missing_paths, ReviewAction.DELETE)
        for bad in ({}, choices | {"extra.txt": ReviewAction.DELETE},
                    choices | {self.files[0]: ReviewAction.PENDING}):
            with self.assertRaises(SafetyReviewError):
                SafetyReviewPlan.create(self.alert, bad)
        with self.assertRaises(SafetyReviewError):
            SafetyReviewPlan.create(SafetyAlert("database_missing", "", self.alert.missing_paths), choices)
        for path in ("/outside", "../outside", "a/../b", ".sync_fixture.db", "a//b"):
            alert = SafetyAlert("mass_local_deletion", "", (path,), 10, 9, "token")
            with self.assertRaises(SafetyReviewError):
                SafetyReviewPlan.create(alert, {path: ReviewAction.DELETE})

    def test_mixed_restore_and_approval_stays_bound_below_threshold(self):
        plan = self.plan(restore=self.files[:2])
        result = self.recover(plan)
        self.assertEqual(set(self.downloads), set(self.files[:2]))
        for p in self.files[:2]:
            self.assertEqual((self.root / p).read_bytes(), ("remote " + p).encode())
        self.assertFalse((self.root / self.files[2]).exists())
        self.assertEqual(result.missing_paths, (self.files[2],))
        # A restart cannot silently approve even one remaining missing file.
        restarted = SafetyGuard(self.config, Logger(), self.manifest)
        self.assertEqual(restarted.check().missing_paths, (self.files[2],))
        self.assertEqual((self.root / self.files[3]).read_bytes(), ("fixture " + self.files[3]).encode())
        plan.validate(result, restored=True)
        self.assertTrue(self.guard.record_current())
        self.assertFalse(self.guard.review_marker.pending_for(self.account))

    def test_new_deletion_even_below_normal_threshold_is_not_approved(self):
        plan = self.plan()
        (self.root / self.files[-1]).unlink()
        with self.assertRaises(SafetyReviewError):
            self.recover(plan)
        self.assertFalse(self.downloads)

    def test_new_deletion_during_download_does_not_publish(self):
        plan = self.plan(restore=self.files[:2])
        def download(account, network, password, name, target, check):
            target.write(b"remote")
            (self.root / self.files[-1]).unlink(missing_ok=True)
        with self.assertRaises(SafetyReviewError):
            self.recover(plan, download)
        self.assertFalse((self.root / self.files[0]).exists())

    def test_failed_download_preserves_all_missing_files(self):
        plan = self.plan(restore=self.files[:2])
        def download(account, network, password, name, target, check):
            target.write(b"partial")
            if name == self.files[1]:
                raise SafetyReviewError("fixture failure")
        with self.assertRaises(SafetyReviewError):
            self.recover(plan, download)
        self.assertTrue(all(not (self.root / p).exists() for p in self.files[:3]))
        self.assertTrue(self.guard.review_marker.pending_for(self.account))

    def test_reappearing_file_is_not_overwritten(self):
        plan = self.plan(restore=self.files[:1])
        def download(account, network, password, name, target, check):
            (self.root / name).write_bytes(b"local file returned")
            target.write(b"remote file")
        with self.assertRaises(SafetyReviewError):
            self.recover(plan, download)
        self.assertEqual((self.root / self.files[0]).read_bytes(), b"local file returned")

    def test_symlinked_parent_cannot_write_outside_the_mirror(self):
        # Start a distinct review with all files in that directory absent.
        (self.root / self.files[3]).unlink()
        self.alert = self.guard.check()
        plan = self.plan(restore=self.files[:1])
        outside = self.base / "outside"
        outside.mkdir()
        def download(account, network, password, name, target, check):
            (self.root / "folder").rmdir()
            (self.root / "folder").symlink_to(outside, target_is_directory=True)
            target.write(b"remote")
        with self.assertRaises((SafetyReviewError, OSError)):
            self.recover(plan, download)
        self.assertEqual(list(outside.iterdir()), [])

    def test_journal_loss_is_structural_even_after_all_files_disappear(self):
        for p in self.files:
            (self.root / p).unlink(missing_ok=True)
        (self.root / ".sync_fixture.db").unlink()
        (self.root / ".sync_fixture.db-wal").touch()
        alert = self.guard.check()
        self.assertEqual(alert.reason, "database_missing")
        self.assertFalse(alert.can_approve_once)

    def test_cancellation_before_restoration(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(SafetyReviewError):
            self.recover(self.plan(restore=self.files[:1]), cancelled=event)
        self.assertFalse(self.downloads)

    def test_internal_partial_files_always_excluded(self):
        matcher = ExclusionMatcher([], enabled=False)
        name = ".pynextcloud-sync-restore-1234567890.part"
        self.assertTrue(matcher.matches_name(name))
        path = matcher.write_nextcloudcmd_file(self.base / "excludes.lst")
        self.assertIn(RESTORE_TEMP_PATTERN, path.read_text())


class ReviewedDownloadTests(unittest.TestCase):
    def test_get_uses_encoded_path_and_streams_content(self):
        class Response(io.BytesIO):
            status = 200
            headers = {"Content-Length": "4"}
        account = {"server_url": "https://cloud.example.invalid/nc", "login_name": "alias"}
        requests = []
        def open_req(req, timeout):
            requests.append(req)
            return Response(b"data")
        with patch("pynextcloud_sync.core.safety_review.build_opener",
                   return_value=types.SimpleNamespace(open=open_req)):
            output = io.BytesIO()
            download_reviewed_file(account, {}, "fixture", "A B/c#d.txt", output, lambda: None)
        self.assertEqual(output.getvalue(), b"data")
        self.assertEqual(requests[0].method, "GET")
        self.assertEqual(requests[0].full_url, "https://cloud.example.invalid/nc/remote.php/webdav/A%20B/c%23d.txt")
        self.assertIsNotNone(requests[0].get_header("Authorization"))

    def test_truncated_response_is_rejected(self):
        class Response(io.BytesIO):
            status = 200
            headers = {"Content-Length": "8"}
        with patch("pynextcloud_sync.core.safety_review.build_opener",
                   return_value=types.SimpleNamespace(open=lambda *_a, **_k: Response(b"data"))):
            with self.assertRaises(SafetyReviewError):
                download_reviewed_file(
                    {"server_url": "https://cloud.example.invalid", "login_name": "fixture"},
                    {}, "fixture", "file.txt", io.BytesIO(), lambda: None,
                )
