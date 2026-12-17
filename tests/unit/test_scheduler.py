from __future__ import annotations

import importlib.util
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from pynextcloud_sync.core.state import AppState, StateController
from pynextcloud_sync.core.triggers import Trigger


SCHEDULER_SOURCE = (
    Path(__file__).parents[2] / "src" / "pynextcloud_sync" / "core" / "scheduler.py"
)


class FakeGLib:
    SOURCE_REMOVE = False
    SOURCE_CONTINUE = True
    callbacks: dict[int, object] = {}
    next_id = 1

    @classmethod
    def _add(cls, callback: object) -> int:
        source_id = cls.next_id
        cls.next_id += 1
        cls.callbacks[source_id] = callback
        return source_id

    @classmethod
    def idle_add(cls, callback: object, *args: object) -> int:
        return cls._add(lambda: callback(*args))

    @classmethod
    def timeout_add(cls, _milliseconds: int, callback: object, *args: object) -> int:
        return cls._add(lambda: callback(*args))

    @classmethod
    def timeout_add_seconds(cls, _seconds: int, callback: object, *args: object) -> int:
        return cls._add(lambda: callback(*args))

    @classmethod
    def source_remove(cls, source_id: int) -> None:
        cls.callbacks.pop(source_id, None)

    @classmethod
    def run_source(cls, source_id: int) -> object:
        callback = cls.callbacks.pop(source_id)
        return callback()


class FakeCredentials:
    def __init__(self) -> None:
        self.callbacks: list[object] = []

    def lookup(self, _server: str, _username: str, callback: object) -> None:
        self.callbacks.append(callback)


class FakeEngine:
    def __init__(self) -> None:
        self.running = False
        self.runs: list[tuple[object, object]] = []
        self.cancelled = False

    def run(self, spec: object, callback: object) -> None:
        if self.running:
            raise RuntimeError("overlapping process")
        self.running = True
        self.runs.append((spec, callback))

    def cancel(self) -> None:
        self.cancelled = True


class FakeLogger:
    def add_secret(self, *_args: object) -> None:
        pass

    def info(self, *_args: object) -> None:
        pass

    def error(self, *_args: object) -> None:
        pass

    def warning(self, *_args: object) -> None:
        pass


def load_scheduler_module():
    FakeGLib.callbacks = {}
    FakeGLib.next_id = 1
    fake_gi = types.ModuleType("gi")
    fake_repository = types.ModuleType("gi.repository")
    fake_repository.GLib = FakeGLib
    fake_credentials = types.ModuleType("pynextcloud_sync.nextcloud.credentials")
    fake_credentials.KeyringLockedError = type("KeyringLockedError", (RuntimeError,), {})
    fake_sync_engine = types.ModuleType("pynextcloud_sync.core.sync_engine")
    fake_sync_engine.SyncEngine = FakeEngine
    fake_sync_engine.SyncResult = object
    spec = importlib.util.spec_from_file_location(
        "pynextcloud_sync.core.scheduler_test_double", SCHEDULER_SOURCE
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {
            "gi": fake_gi,
            "gi.repository": fake_repository,
            "pynextcloud_sync.nextcloud.credentials": fake_credentials,
            "pynextcloud_sync.core.sync_engine": fake_sync_engine,
        },
    ):
        assert spec.loader is not None
        spec.loader.exec_module(module)
    module.build_command = lambda *_args, **_kwargs: object()
    return module


class SchedulerTests(unittest.TestCase):
    def _config(self) -> object:
        return types.SimpleNamespace(
            data={
                "account": {
                    "server_url": "https://cloud.example.com",
                    "login_name": "alice",
                    "local_root": "/tmp/NextCloud",
                },
                "sync": {
                    "local_inotify_enabled": True,
                    "local_interval_enabled": False,
                    "remote_push_enabled": True,
                    "remote_interval_enabled": True,
                    "exclude_patterns": [],
                    "exclude_patterns_enabled": True,
                },
                "network": {},
                "runtime": {},
            }
        )

    def test_credential_preparation_coalesces_new_triggers(self) -> None:
        module = load_scheduler_module()
        credentials = FakeCredentials()
        engine = FakeEngine()
        scheduler = module.SyncScheduler(
            self._config(),
            credentials,
            engine,
            StateController(AppState.IDLE_OK),
            FakeLogger(),
        )

        scheduler.request(Trigger.MANUAL)
        first_source = scheduler._start_source
        scheduler.request(Trigger.REMOTE_INTERVAL)
        self.assertEqual(scheduler._start_source, first_source)
        FakeGLib.run_source(first_source)
        self.assertEqual(len(credentials.callbacks), 1)

        scheduler.request(Trigger.LOCAL_INOTIFY)
        self.assertEqual(len(credentials.callbacks), 1)
        credentials.callbacks[0]("secret", None)

        self.assertEqual(len(engine.runs), 1)
        self.assertTrue(scheduler.queue)

    def test_stop_removes_pending_sources_and_cancels_a_process(self) -> None:
        module = load_scheduler_module()
        engine = FakeEngine()
        scheduler = module.SyncScheduler(
            self._config(),
            FakeCredentials(),
            engine,
            StateController(AppState.IDLE_OK),
            FakeLogger(),
        )
        scheduler.request(Trigger.MANUAL)
        engine.running = True
        scheduler.stop()
        self.assertFalse(FakeGLib.callbacks)
        self.assertTrue(engine.cancelled)

    def test_locked_keyring_defers_automatic_triggers_until_manual_unlock(self) -> None:
        module = load_scheduler_module()
        credentials = FakeCredentials()
        engine = FakeEngine()
        state = StateController(AppState.IDLE_OK)
        scheduler = module.SyncScheduler(
            self._config(), credentials, engine, state, FakeLogger()
        )

        scheduler.request(Trigger.STARTUP)
        FakeGLib.run_source(scheduler._start_source)
        credentials.callbacks[0](None, module.KeyringLockedError("cancelled"))

        self.assertTrue(scheduler.keyring_locked)
        self.assertEqual(state.snapshot.state, AppState.KEYRING_LOCKED)

        scheduler.request(Trigger.LOCAL_INOTIFY)
        scheduler.request(Trigger.REMOTE_INTERVAL)
        self.assertEqual(len(credentials.callbacks), 1)
        self.assertTrue(scheduler.queue)

        scheduler.request(Trigger.MANUAL)
        self.assertEqual(len(credentials.callbacks), 2)
        credentials.callbacks[1]("secret", None)

        self.assertFalse(scheduler.keyring_locked)
        self.assertEqual(len(engine.runs), 1)

    def test_rejected_authentication_blocks_retries_until_reconnected(self) -> None:
        module = load_scheduler_module()
        credentials = FakeCredentials()
        state = StateController(AppState.IDLE_OK)
        scheduler = module.SyncScheduler(
            self._config(), credentials, FakeEngine(), state, FakeLogger()
        )
        scheduler._authentication_required = True

        scheduler.request(Trigger.LOCAL_INOTIFY)

        self.assertTrue(scheduler.authentication_required)
        self.assertEqual(state.snapshot.state, AppState.AUTH_REQUIRED)
        self.assertEqual(credentials.callbacks, [])
        self.assertTrue(scheduler.queue)

        scheduler.authentication_restored()
        self.assertFalse(scheduler.authentication_required)

    def test_shutdown_rejects_new_runs_and_late_credential_callbacks(self) -> None:
        module = load_scheduler_module()
        credentials = FakeCredentials()
        engine = FakeEngine()
        state = StateController(AppState.IDLE_OK)
        scheduler = module.SyncScheduler(self._config(), credentials, engine, state, FakeLogger())
        scheduler.request(Trigger.MANUAL)
        FakeGLib.run_source(scheduler._start_source)
        self.assertEqual(state.snapshot.state, AppState.SYNC_QUEUED)
        scheduler.request(Trigger.REMOTE_INTERVAL)

        scheduler.prepare_shutdown()
        credentials.callbacks[0]("secret", None)
        scheduler.request(Trigger.MANUAL)
        scheduler.request(Trigger.LOCAL_INOTIFY)
        self.assertFalse(FakeGLib.callbacks)
        self.assertFalse(scheduler.queue)
        self.assertEqual(engine.runs, [])
        self.assertFalse(scheduler.busy)
        self.assertEqual(state.snapshot.state, AppState.IDLE_OK)

    def test_shutdown_waits_for_the_baseline_and_can_cancel_the_active_process(self) -> None:
        module = load_scheduler_module()
        engine = FakeEngine()
        scheduler = module.SyncScheduler(
            self._config(), FakeCredentials(), engine, StateController(AppState.IDLE_OK), FakeLogger()
        )
        engine.running = True
        scheduler.request(Trigger.LOCAL_INOTIFY)
        scheduler.prepare_shutdown(cancel_sync=True)
        self.assertTrue(engine.cancelled)
        self.assertTrue(scheduler.busy)
        self.assertFalse(scheduler.queue)

        engine.running = False
        scheduler._baseline_recording = True
        self.assertTrue(scheduler.busy)
        FakeGLib.run_source(FakeGLib.idle_add(scheduler._baseline_recorded, True))
        self.assertFalse(scheduler.busy)
        self.assertFalse(FakeGLib.callbacks)


    def _review_fixture(self):
        from pynextcloud_sync.core.safety import SafetyGuard, SafetyManifest, scan_inventory
        from pynextcloud_sync.core.exclusions import ExclusionMatcher
        from pynextcloud_sync.core.sync_run_marker import SyncRunMarker

        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        root = base / "mirror"
        root.mkdir()
        config = self._config()
        config.data["account"]["local_root"] = str(root)
        config.data["safety"] = {"guard_enabled": True, "deletion_count_threshold": 2,
                                 "deletion_percent_threshold": 90}
        for name in ("a.txt", "b.txt", "c.txt", "d.txt"):
            (root / name).write_text(name)
        (root / ".sync_fixture.db").touch()
        manifest = SafetyManifest(base / "manifest.json")
        manifest.save(config.data["account"], scan_inventory(root, ExclusionMatcher([])))
        (root / "a.txt").unlink()
        (root / "b.txt").unlink()
        module = load_scheduler_module()
        module.config_dir = lambda: base
        credentials = FakeCredentials()
        engine = FakeEngine()
        scheduler = module.SyncScheduler(config, credentials, engine, StateController(), FakeLogger())
        scheduler.safety_guard = SafetyGuard(config, FakeLogger(), manifest)
        scheduler.run_marker = SyncRunMarker(base / "run.json")
        scheduler.safety_alert = scheduler.safety_guard.check()
        return scheduler, credentials, engine, root

    def _finish_review_worker(self):
        until = time.monotonic() + 3
        while not FakeGLib.callbacks and time.monotonic() < until:
            time.sleep(.005)
        self.assertTrue(FakeGLib.callbacks, "review worker did not complete")
        FakeGLib.run_source(next(iter(FakeGLib.callbacks)))

    def test_review_rechecks_missing_set_after_credentials(self):
        scheduler, credentials, engine, root = self._review_fixture()
        alert = scheduler.safety_alert
        errors = []
        scheduler.apply_safety_review(alert, dict.fromkeys(alert.missing_paths, "delete"), errors.append)
        scheduler.request(Trigger.REMOTE_INTERVAL)
        self.assertEqual(len(credentials.callbacks), 1)
        (root / "c.txt").unlink()
        credentials.callbacks[0]("fixture-secret", None)
        self._finish_review_worker()
        self.assertEqual(engine.runs, [])
        self.assertTrue(errors[0])
        self.assertEqual(set(scheduler.safety_alert.missing_paths), {"a.txt", "b.txt", "c.txt"})

    def test_review_approval_starts_one_normal_engine_run(self):
        scheduler, credentials, engine, root = self._review_fixture()
        alert = scheduler.safety_alert
        errors = []
        scheduler.apply_safety_review(alert, dict.fromkeys(alert.missing_paths, "delete"), errors.append)
        credentials.callbacks[0]("fixture-secret", None)
        self._finish_review_worker()
        self.assertEqual(errors, [None])
        self.assertIsNone(scheduler.safety_alert)
        self.assertEqual(len(engine.runs), 1)
        self.assertTrue(scheduler.safety_guard.review_marker.pending_for(scheduler.config.data["account"]))
        self.assertTrue(scheduler.run_marker.pending_for(scheduler.config.data["account"]))

    def test_shutdown_during_review_credential_lookup_does_not_launch(self):
        scheduler, credentials, engine, root = self._review_fixture()
        alert = scheduler.safety_alert
        scheduler.apply_safety_review(alert, dict.fromkeys(alert.missing_paths, "delete"), lambda *_: None)
        scheduler.prepare_shutdown(cancel_sync=True)
        credentials.callbacks[0]("fixture-secret", None)
        self.assertEqual(engine.runs, [])
        self.assertFalse(scheduler.busy)


if __name__ == "__main__":
    unittest.main()
