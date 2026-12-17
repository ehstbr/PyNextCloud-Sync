"""Explicit decisions for an already-blocked synchronization.

This module never performs remote deletion. Only the normal nextcloudcmd
engine may reconcile the mirror after the exact reviewed missing set passes
the safety check. Selective recovery uses read-only authenticated downloads.
"""
from __future__ import annotations

import base64
import contextlib
import math
import os
import ssl
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import BinaryIO, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import (
    HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener,
)

from pynextcloud_sync.core.safety import (
    SafetyAlert, SafetyGuard, SafetyInspection, is_sync_database_name,
)
from pynextcloud_sync.util.i18n import _
from pynextcloud_sync.util.paths import ensure_private_directory, state_dir


class ReviewAction(str, Enum):
    DELETE = "delete"
    RESTORE = "restore"
    PENDING = "pending"


class SafetyReviewError(RuntimeError):
    pass


def path_components(relative: str) -> tuple[str, ...]:
    parts = tuple(relative.split("/"))
    if (not parts or any(part in {"", ".", ".."} or "\0" in part for part in parts)
            or any(is_sync_database_name(part) for part in parts)):
        raise SafetyReviewError(_("An invalid or protected file path was found in the review."))
    return parts


@dataclass(frozen=True)
class SafetyReviewPlan:
    alert: SafetyAlert
    approvals: frozenset[str]
    restorations: frozenset[str]

    @classmethod
    def create(cls, alert: SafetyAlert, choices: Mapping[str, str | ReviewAction]) -> SafetyReviewPlan:
        expected = frozenset(alert.missing_paths)
        if (not alert.can_approve_once or not alert.review_token or not expected
                or len(expected) != len(alert.missing_paths) or expected != frozenset(choices)):
            raise SafetyReviewError(_("The reviewed file list is no longer valid."))
        for path in expected:
            path_components(path)
        if any(action not in (ReviewAction.DELETE, ReviewAction.RESTORE) for action in choices.values()):
            raise SafetyReviewError(_("Resolve all pending decisions before applying."))
        return cls(
            alert,
            frozenset(path for path, action in choices.items() if action == ReviewAction.DELETE),
            frozenset(path for path, action in choices.items() if action == ReviewAction.RESTORE),
        )

    def validate(self, inspection: SafetyInspection, *, restored: bool = False) -> None:
        expected = self.approvals if restored else self.approvals | self.restorations
        if (inspection.alert and not inspection.alert.can_approve_once
                or inspection.review_token != self.alert.review_token
                or frozenset(inspection.missing_paths) != expected):
            raise SafetyReviewError(_(
                "The local files or synchronization baseline changed. Review the current list before applying."
            ))


class ReviewSession:
    """UI state; checkbox selection does not imply approval."""
    DELAY = 5.0

    def __init__(self, alert: SafetyAlert, clock: Callable[[], float] = time.monotonic) -> None:
        self.alert = alert
        self.actions = dict.fromkeys(alert.missing_paths, ReviewAction.DELETE)
        self.selected: set[str] = set()
        self.clock = clock
        self.deadline: float | None = None

    def start(self) -> None:
        self.deadline = self.clock() + self.DELAY

    @property
    def seconds(self) -> int:
        return math.ceil(max(0, self.deadline - self.clock())) if self.deadline is not None else int(self.DELAY)

    @property
    def ready(self) -> bool:
        return (self.deadline is not None and self.seconds == 0 and bool(self.actions)
                and ReviewAction.PENDING not in self.actions.values())

    def assign(self, paths: set[str] | tuple[str, ...], action: ReviewAction) -> None:
        for path in paths:
            if path in self.actions:
                self.actions[path] = action


class _NoRedirect(HTTPRedirectHandler):
    """Never forward the account's Authorization header to another URL."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def download_reviewed_file(
    account: dict, network: dict, password: str, relative: str, target: BinaryIO,
    check: Callable[[], None],
) -> None:
    """Stream a single authenticated WebDAV GET into private staging.

    The established /remote.php/webdav endpoint resolves account aliases.
    Refuse redirects, partial responses and truncated downloads. Keep the
    official nextcloudcmd engine responsible for all synchronization writes.
    """
    from pynextcloud_sync import VERSION

    parts = path_components(relative)
    server = str(account["server_url"]).rstrip("/")
    parsed = urlsplit(server)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username is not None or parsed.password is not None or parsed.query or parsed.fragment):
        raise SafetyReviewError(_("The Nextcloud server address is not valid for safe recovery."))
    url = server + "/remote.php/webdav/" + "/".join(quote(part, safe="") for part in parts)
    authorization = base64.b64encode(
        f'{account["login_name"]}:{password}'.encode("utf-8")
    ).decode("ascii")
    context = (ssl._create_unverified_context() if network.get("trust_invalid_certificates", False)
               else ssl.create_default_context())
    handlers = [_NoRedirect(), HTTPSHandler(context=context)]
    proxy = network.get("custom_proxy")
    if proxy:
        proxy = str(proxy)
        if "://" not in proxy:
            proxy = "http://" + proxy
        handlers.append(ProxyHandler({"http": proxy, "https": proxy}))
    opener = build_opener(*handlers)
    request = Request(url, method="GET", headers={
        "Authorization": "Basic " + authorization,
        "User-Agent": f"PyNextCloud-Sync/{VERSION}",
        "Accept-Encoding": "identity",
    })
    try:
        check()
        with opener.open(request, timeout=30) as response:
            if response.status != 200 or response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise SafetyReviewError(_("Nextcloud did not return a complete file for recovery."))
            size = response.headers.get("Content-Length")
            expected_size = int(size) if size is not None else None
            transferred = 0
            while True:
                check()
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                target.write(chunk)
                transferred += len(chunk)
                if expected_size is not None and transferred > expected_size:
                    raise SafetyReviewError(_("The recovered file size did not match the server response."))
            if expected_size is not None and transferred != expected_size:
                raise SafetyReviewError(_("The recovered file download was incomplete."))
    except HTTPError as exc:
        status = exc.code
        exc.close()
        # No URL, response body, or credential in the error or log.
        raise SafetyReviewError(
            _("Nextcloud could not restore a reviewed file (HTTP {status}).").format(status=status)
        ) from None
    except (URLError, OSError, ValueError):
        raise SafetyReviewError(_("Could not download a reviewed file safely from Nextcloud.")) from None


def _identity(fd: int) -> tuple[int, int]:
    details = os.fstat(fd)
    return details.st_dev, details.st_ino


_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


@contextlib.contextmanager
def _parent_fd(root: Path, parts: tuple[str, ...], identity: tuple[int, int], *, create: bool):
    fd = os.open(root, _DIRECTORY)
    try:
        if _identity(fd) != identity:
            raise SafetyReviewError(_("The local synchronization folder changed during recovery."))
        for part in parts:
            try:
                child = os.open(part, _DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, mode=0o755, dir_fd=fd)
                except FileExistsError:
                    pass
                child = os.open(part, _DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _publish_file(
    root: Path, identity: tuple[int, int], relative: str, source: Path, check: Callable[[], None]
) -> None:
    parts = path_components(relative)
    with _parent_fd(root, parts[:-1], identity, create=True) as parent:
        name = parts[-1]
        temporary = ".pynextcloud-sync-restore-" + uuid.uuid4().hex + ".part"
        # Write fully and fsync before publishing. link() atomically refuses
        # an existing target, including dangling symlinks. Never overwrite.
        fd = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600, dir_fd=parent,
        )
        try:
            with os.fdopen(fd, "wb") as output, source.open("rb") as inp:
                while True:
                    check()
                    chunk = inp.read(256 * 1024)
                    if not chunk:
                        break
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
            check()
            with _parent_fd(root, parts[:-1], identity, create=False) as current:
                if _identity(current) != _identity(parent):
                    raise SafetyReviewError(_("A local folder changed during recovery."))
                check()
                os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
                os.fsync(parent)
        finally:
            os.unlink(temporary, dir_fd=parent)


class ReviewedRecovery:
    """Download all requested restorations before publishing any of them."""

    def __init__(
        self, guard: SafetyGuard, account: dict, network: dict, password: str,
        cancelled: threading.Event, *, download: Callable = download_reviewed_file,
    ) -> None:
        self.guard, self.account, self.network = guard, account, network
        self.password, self.cancelled, self.download = password, cancelled, download

    def _check(self) -> None:
        if self.cancelled.is_set():
            raise SafetyReviewError(_("The reviewed recovery was cancelled."))

    def apply(self, plan: SafetyReviewPlan) -> SafetyInspection:
        self._check()
        current = self.guard.inspect(review_all_missing=True)
        plan.validate(current)
        self.guard.review_marker.begin(self.account)
        if plan.restorations:
            root = Path(self.account["local_root"]).expanduser().absolute()
            root_fd = os.open(root, _DIRECTORY)
            try:
                identity = _identity(root_fd)
            finally:
                os.close(root_fd)
            staging = state_dir() / "review-recovery"
            if staging.resolve().is_relative_to(root.resolve()):
                raise SafetyReviewError(_("Choose a local folder separate from the app’s protected storage."))
            matcher = self.guard._matcher()
            for relative in plan.restorations:
                if any(matcher.matches_name(part) for part in path_components(relative)):
                    raise SafetyReviewError(_("An excluded file cannot be restored by this review."))
            ensure_private_directory(staging)
            with tempfile.TemporaryDirectory(prefix="review-", dir=staging) as directory:
                downloaded: list[tuple[str, Path]] = []
                for index, relative in enumerate(sorted(plan.restorations)):
                    self._check()
                    destination = Path(directory) / str(index)
                    with destination.open("xb") as target:
                        self.download(self.account, self.network, self.password, relative, target, self._check)
                        target.flush()
                        os.fsync(target.fileno())
                    downloaded.append((relative, destination))
                # New deletions during a long download must not be approved.
                plan.validate(self.guard.inspect(review_all_missing=True))
                for relative, destination in downloaded:
                    self._check()
                    _publish_file(root, identity, relative, destination, self._check)
        self._check()
        final = self.guard.inspect(review_all_missing=True)
        plan.validate(final, restored=True)
        return final
