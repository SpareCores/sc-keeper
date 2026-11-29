"""Shared snapshot storage in S3 (sc-specs 2026-11-08-keeper-snapshots.md R19-R21)."""

import gzip
import io
import json
import os
import shutil
import threading
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from sc_keeper import snapshot_storage, snapshots
from sc_keeper.database import session


class FakeS3:
    """The subset of the S3 client the store uses, with S3's error codes."""

    def __init__(self):
        self.objects: dict[tuple[str, str], bytes] = {}
        self.headers: dict[tuple[str, str], dict] = {}
        self.modified: dict[tuple[str, str], datetime] = {}
        self.keys: list[str] = []  # in the order they were written
        self.puts = 0
        self._lock = threading.Lock()

    def download_fileobj(self, bucket, key, fileobj):
        if (bucket, key) not in self.objects:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")
        fileobj.write(self.objects[(bucket, key)])

    def put_object(self, Bucket, Key, Body, IfNoneMatch=None, **headers):
        with self._lock:
            self.puts += 1
            if IfNoneMatch == "*" and (Bucket, Key) in self.objects:
                raise ClientError(
                    {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
                )
            self.objects[(Bucket, Key)] = (
                Body if isinstance(Body, bytes) else Body.read()
            )
            self.headers[(Bucket, Key)] = headers
            self.modified[(Bucket, Key)] = datetime.now(timezone.utc)
            self.keys.append(Key)

    def get_object(self, Bucket, Key):
        if (Bucket, Key) not in self.objects:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return {"Body": io.BytesIO(self.objects[(Bucket, Key)])}

    def list_objects_v2(self, Bucket, Prefix, Delimiter, ContinuationToken=None):
        """One object per page, to test paging; prefixes are left out."""
        keys = sorted(
            key
            for bucket, key in self.objects
            if bucket == Bucket
            and key.startswith(Prefix)
            and Delimiter not in key[len(Prefix) :]
        )
        start = int(ContinuationToken or 0)
        page = {
            "Contents": [
                {"Key": key, "LastModified": self.modified[(Bucket, key)]}
                for key in keys[start : start + 1]
            ],
            "IsTruncated": start + 1 < len(keys),
        }
        if page["IsTruncated"]:
            page["NextContinuationToken"] = str(start + 1)
        return page


class BrokenS3(FakeS3):
    def download_fileobj(self, bucket, key, fileobj):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    def get_object(self, Bucket, Key):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "GetObject")

    def list_objects_v2(self, **kwargs):
        raise ClientError({"Error": {"Code": "AccessDenied"}}, "ListObjectsV2")


@pytest.fixture(scope="module")
def built_dir() -> Path:
    """A complete build: the snapshots of the loaded test database."""
    path = snapshots.snapshot_dir() / session.version.hash
    assert snapshots.is_complete(path)
    return path


def _small_build(hash_dir: Path) -> None:
    """A tiny complete build, for tests that build."""
    files = [snapshots._write(hash_dir, "country", {"country_id": ["DE"]}, 0)]
    manifest = {
        "path": [f.path for f in files],
        "rows": [f.rows for f in files],
        "sha256": [f.sha256 for f in files],
    }
    snapshots._write(hash_dir, snapshots.MANIFEST_PATH, manifest, 0)


@pytest.fixture
def local_dir(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("SNAPSHOT_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def fake_store(monkeypatch):
    shared = snapshot_storage.S3Store("s3://bucket/main", client=FakeS3())
    monkeypatch.setattr(snapshot_storage, "store", lambda: shared)
    return shared


def test_store_uri():
    s = snapshot_storage.S3Store("s3://bucket/main/")
    assert (s.bucket, s.key("abc")) == ("bucket", "main/abc.zip")
    assert snapshot_storage.S3Store("s3://bucket").key("abc") == "abc.zip"
    with pytest.raises(ValueError):
        snapshot_storage.S3Store("https://bucket/main")


def test_store_from_env(monkeypatch):
    monkeypatch.delenv("SNAPSHOT_S3_URI", raising=False)
    assert snapshot_storage.store() is None
    monkeypatch.setenv("SNAPSHOT_S3_URI", "s3://bucket/main")
    assert snapshot_storage.store().bucket == "bucket"


def test_upload_download_roundtrip(built_dir, tmp_path):
    """The archive holds every file as built; the first upload wins (R19, R20)."""
    shared = snapshot_storage.S3Store("s3://bucket/main", client=FakeS3())
    assert shared.upload("h1", built_dir) is True
    assert shared.upload("h1", built_dir) is False
    with zipfile.ZipFile(
        io.BytesIO(shared.client.objects[("bucket", "main/h1.zip")])
    ) as zf:
        assert all(info.compress_type == zipfile.ZIP_STORED for info in zf.infolist())
        assert zf.namelist()[-1] == "manifest.json.gz"

    target = tmp_path / "h1"
    assert shared.download("h1", target) is True
    assert snapshots.is_complete(target)
    with gzip.open(snapshots.file_path(target, snapshots.MANIFEST_PATH)) as f:
        paths = json.load(f)["path"]
    for path in paths[:20] + [snapshots.MANIFEST_PATH]:
        assert (
            snapshots.file_path(target, path).read_bytes()
            == snapshots.file_path(built_dir, path).read_bytes()
        )
    assert shared.download("missing", tmp_path / "missing") is False


def test_upload_writes_every_file(built_dir):
    """Every file at the key of its route, the manifest last, served as gzipped JSON."""
    client = FakeS3()
    shared = snapshot_storage.S3Store("s3://bucket/main", client=client)
    shared.upload("h1", built_dir)
    paths = snapshot_storage._manifest_paths(built_dir)
    # the archive first, then every file, and the manifest last
    assert client.keys[0] == "main/h1.zip"
    assert client.keys[-1] == "main/snapshot/h1"
    assert set(client.keys[1:-1]) == {f"main/snapshot/h1/{p}" for p in paths}
    key = ("bucket", f"main/snapshot/h1/{paths[0]}")
    assert client.objects[key] == snapshots.file_path(built_dir, paths[0]).read_bytes()
    assert client.headers[key] == {
        "ContentType": "application/json",
        "ContentEncoding": "gzip",
        "CacheControl": snapshots.CACHE_CONTROL,
    }
    assert shared.upload("h1", built_dir) is False
    assert client.puts == len(paths) + 3  # only the archive was tried again


def test_failed_file_upload_skips_the_manifest(built_dir):
    """A hash whose files aren't all uploaded has no manifest, so it isn't listed."""

    class FlakyS3(FakeS3):
        def put_object(self, Bucket, Key, Body, **kwargs):
            if Key.endswith("/country"):
                raise ClientError({"Error": {"Code": "InternalError"}}, "PutObject")
            super().put_object(Bucket, Key, Body, **kwargs)

    shared = snapshot_storage.S3Store("s3://bucket/main", client=FlakyS3())
    with pytest.raises(RuntimeError, match=r"^1 of \d+ snapshot files of h1 failed"):
        shared.upload("h1", built_dir)
    assert ("bucket", "main/snapshot/h1") not in shared.client.objects
    assert shared.list_hashes() == []


def test_list_hashes():
    """Hashes with a manifest in S3, newest first, across pages."""
    client = FakeS3()
    shared = snapshot_storage.S3Store("s3://bucket/main", client=client)
    now = datetime.now(timezone.utc)
    for key, age in [
        ("main/snapshot/" + "a" * 40, 2),
        ("main/snapshot/" + "b" * 40, 1),
        ("main/snapshot/" + "c" * 40 + "/country", 0),  # files, but no manifest
        ("main/snapshot/not-a-hash", 0),
        ("main/snapshots", 0),
        ("other/snapshot/" + "d" * 40, 0),
    ]:
        client.objects[("bucket", key)] = b""
        client.modified[("bucket", key)] = now - timedelta(minutes=age)
    assert [h for h, _ in shared.list_hashes()] == ["b" * 40, "a" * 40]
    assert shared.list_hashes()[0][1] == now - timedelta(minutes=1)


def test_download_error_is_raised(tmp_path):
    shared = snapshot_storage.S3Store("s3://bucket/main", client=BrokenS3())
    with pytest.raises(ClientError):
        shared.download("h1", tmp_path / "h1")


@pytest.mark.parametrize("name", ["../evil.json.gz", "/abs.json.gz", "notes.txt"])
def test_unpack_rejects_unexpected_files(tmp_path, name):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(name, b"x")
        zf.writestr("manifest.json.gz", b"x")
    buffer.seek(0)
    with pytest.raises(ValueError):
        snapshot_storage.unpack(buffer, tmp_path / "h1")
    assert not (tmp_path / "evil.json.gz").exists()


def test_prepare_downloads_instead_of_building(
    built_dir, local_dir, fake_store, monkeypatch
):
    """R20 step 1: another replica's archive is downloaded, not rebuilt."""
    fake_store.upload("h1", built_dir)
    monkeypatch.setattr(snapshots, "build", _fail)
    snapshot_storage.prepare(session.engine, "h1", None)
    assert snapshots.is_complete(local_dir / "h1")


def test_prepare_builds_and_uploads(local_dir, fake_store, monkeypatch):
    """R20 step 2: no archive yet, so build once and upload."""
    monkeypatch.setattr(
        snapshots, "build", lambda conn, hash_dir, _: _small_build(hash_dir)
    )
    snapshot_storage.prepare(session.engine, "h2", None)
    assert snapshots.is_complete(local_dir / "h2")
    assert ("bucket", "main/h2.zip") in fake_store.client.objects


def test_prepare_uploads_the_listing(built_dir, local_dir, fake_store, monkeypatch):
    """Every replica uploads the list of hashes in S3 after loading one."""
    db_hash = "e" * 40
    fake_store.upload(db_hash, built_dir)
    monkeypatch.setattr(snapshots, "build", _fail)
    snapshot_storage.prepare(session.engine, db_hash, None)
    listing = snapshot_storage.listing()
    assert listing["hash"] == [db_hash]
    assert listing["created_at"][0].endswith("Z")
    key = ("bucket", "main/snapshots")
    assert json.loads(fake_store.client.objects[key]) == listing
    assert fake_store.client.headers[key] == {
        "ContentType": "application/json",
        "CacheControl": snapshot_storage.LISTING_CACHE_CONTROL,
    }


def test_listing_without_s3_is_local(local_dir, monkeypatch):
    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    _small_build(local_dir / ("f" * 40))
    assert snapshot_storage.listing()["hash"] == ["f" * 40]


def test_listing_falls_back_to_local(local_dir, monkeypatch, caplog):
    """A failed listing lists the local hashes, and doesn't stop a switch."""
    shared = snapshot_storage.S3Store("s3://bucket/main", client=BrokenS3())
    monkeypatch.setattr(snapshot_storage, "store", lambda: shared)
    _small_build(local_dir / ("f" * 40))
    snapshot_storage.prepare(session.engine, "f" * 40, None)
    assert snapshot_storage.listing()["hash"] == ["f" * 40]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("upload the list of snapshots" in m for m in errors)
    assert any("read the list of snapshots" in m for m in errors)


def test_listing_without_upload_is_local(local_dir, fake_store):
    """No list in S3 yet (e.g. right after setting up S3): the local hashes."""
    _small_build(local_dir / ("f" * 40))
    assert snapshot_storage.listing()["hash"] == ["f" * 40]


@pytest.mark.parametrize("body", [b"{}", b"[]", b"not json"])
def test_malformed_listing_is_local(local_dir, fake_store, body):
    fake_store.client.objects[("bucket", "main/snapshots")] = body
    _small_build(local_dir / ("f" * 40))
    assert snapshot_storage.listing()["hash"] == ["f" * 40]


def test_build_on_request_uploads_the_listing(local_dir, fake_store, monkeypatch):
    """A hash built on request (prepare() failed to build it) gets listed too."""
    monkeypatch.setattr(
        snapshots, "build", lambda conn, hash_dir, _: _small_build(hash_dir)
    )
    db_hash = "a" * 40
    assert snapshot_storage.ensure(db_hash, db_hash, session.engine, None)
    assert snapshot_storage.listing()["hash"] == [db_hash]


def test_unlisted_current_hash_is_logged(local_dir, fake_store, caplog):
    snapshot_storage.upload_listing("c" * 40)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert any(f"current hash {'c' * 40} isn't in the list" in m for m in warnings)


def test_prepare_survives_failures(local_dir, monkeypatch, caplog):
    """R20: failures are reported as errors, and the switch proceeds."""
    shared = snapshot_storage.S3Store("s3://bucket/main", client=BrokenS3())
    monkeypatch.setattr(snapshot_storage, "store", lambda: shared)
    monkeypatch.setattr(snapshots, "build", _fail)
    snapshot_storage.prepare(session.engine, "h3", None)
    assert not snapshots.is_complete(local_dir / "h3")
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert any("download" in m for m in errors)
    assert any("build" in m for m in errors)


def test_ensure(built_dir, local_dir, fake_store, monkeypatch):
    """R21: download any hash from S3; build only the current database's."""
    builds = []

    def build(conn, hash_dir, _):
        builds.append(hash_dir.name)
        _small_build(hash_dir)

    monkeypatch.setattr(snapshots, "build", build)
    fake_store.upload("in-s3", built_dir)
    assert snapshot_storage.ensure("in-s3", "current", session.engine, None)
    assert not snapshot_storage.ensure("unknown", "current", session.engine, None)
    assert snapshot_storage.ensure("current", "current", session.engine, None)
    assert builds == ["current"]
    # already complete locally: no further download or build
    shutil.rmtree(local_dir / "in-s3" / "server")
    assert snapshot_storage.ensure("in-s3", "current", session.engine, None)


def _fail(*args, **kwargs):
    raise RuntimeError("should not build")


def test_available_serves_a_quick_download(built_dir, local_dir, fake_store):
    """R21: a download that finishes within the wait is served right away."""
    fake_store.upload("in-s3", built_dir)
    state = snapshot_storage.available("in-s3", "current", session.engine, None, wait=5)
    assert state == snapshot_storage.READY


def test_available_doesnt_wait_for_a_build(local_dir, fake_store, monkeypatch):
    """R21: a build longer than the wait runs in the background, once per hash, and
    is reported as being prepared meanwhile."""
    started, release = threading.Event(), threading.Event()
    builds = []

    def slow_build(conn, hash_dir, _):
        builds.append(hash_dir.name)
        started.set()
        release.wait(10)
        _small_build(hash_dir)

    monkeypatch.setattr(snapshots, "build", slow_build)
    t0 = time.time()
    for _ in range(2):
        state = snapshot_storage.available(
            "current", "current", session.engine, None, wait=0.2
        )
        assert state == snapshot_storage.PREPARING
    assert time.time() - t0 < 2
    assert started.wait(5)
    release.set()
    for _ in range(50):
        if snapshots.is_complete(local_dir / "current"):
            break
        time.sleep(0.1)
    state = snapshot_storage.available(
        "current", "current", session.engine, None, wait=0
    )
    assert state == snapshot_storage.READY
    assert builds == ["current"]


def test_available_never_builds_another_hash(local_dir, fake_store, monkeypatch):
    """A hash that isn't in S3 and isn't the current one is not available: the job
    finishes within the wait, so it's not reported as being prepared."""
    monkeypatch.setattr(snapshots, "build", _fail)
    state = snapshot_storage.available("other", "current", session.engine, None, wait=1)
    assert state == snapshot_storage.UNAVAILABLE


def test_failed_build_is_not_available(local_dir, monkeypatch):
    """During the cool-down after a failed build, the current hash is not available
    (not being prepared), so clients don't keep retrying it."""
    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    monkeypatch.setattr(snapshot_storage, "_failed_builds", {"current": time.time()})
    monkeypatch.setattr(snapshots, "build", _fail)
    state = snapshot_storage.available(
        "current", "current", session.engine, None, wait=1
    )
    assert state == snapshot_storage.UNAVAILABLE


def test_failed_build_isnt_retried_right_away(local_dir, monkeypatch):
    """After a failed build, the same hash isn't built again for a while."""
    attempts = []

    def failing_build(conn, hash_dir, _):
        attempts.append(hash_dir.name)
        raise RuntimeError("build failed")

    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    monkeypatch.setattr(snapshots, "build", failing_build)
    monkeypatch.setattr(snapshot_storage, "_failed_builds", {})
    assert not snapshot_storage.ensure("current", "current", session.engine, None)
    assert not snapshot_storage.ensure("current", "current", session.engine, None)
    assert attempts == ["current"]
    # once the retry interval passed, it's built again
    snapshot_storage._failed_builds["current"] -= snapshot_storage.BUILD_RETRY_SECONDS
    monkeypatch.setattr(
        snapshots, "build", lambda conn, hash_dir, _: _small_build(hash_dir)
    )
    assert snapshot_storage.ensure("current", "current", session.engine, None)
    assert "current" not in snapshot_storage._failed_builds


def _old_build(hash_dir: Path) -> None:
    _small_build(hash_dir)
    for path in hash_dir.rglob("*"):
        os.utime(path, (0, 0))


NEW, PREVIOUS, OLDER = "a" * 40, "b" * 40, "c" * 40


def test_prepare_keeps_the_previous_hash(local_dir, monkeypatch):
    """The hash being replaced survives the cleanup, whatever its age."""
    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    monkeypatch.setattr(
        snapshots, "build", lambda conn, hash_dir, _: _small_build(hash_dir)
    )
    _old_build(local_dir / PREVIOUS)
    _old_build(local_dir / OLDER)
    snapshot_storage.prepare(session.engine, NEW, None, previous_hash=PREVIOUS)
    assert snapshots.is_complete(local_dir / NEW)
    assert snapshots.is_complete(local_dir / PREVIOUS)
    assert not (local_dir / OLDER).exists()


def test_prepare_doesnt_clean_up_a_busy_hash(local_dir, monkeypatch):
    """A hash being downloaded or built by another thread isn't deleted under it."""
    import threading

    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    monkeypatch.setattr(
        snapshots, "build", lambda conn, hash_dir, _: _small_build(hash_dir)
    )
    _old_build(local_dir / OLDER)
    holding, release = threading.Event(), threading.Event()

    def hold():
        with snapshot_storage._lock(OLDER):
            holding.set()
            release.wait(10)

    holder = threading.Thread(target=hold)
    holder.start()
    holding.wait(10)
    try:
        snapshot_storage.prepare(session.engine, NEW, None)
        assert snapshots.is_complete(local_dir / OLDER)
    finally:
        release.set()
        holder.join()
    snapshot_storage.prepare(session.engine, NEW, None)
    assert not (local_dir / OLDER).exists()
    assert snapshot_storage._locks == {}


def test_locks_dont_accumulate(local_dir, monkeypatch):
    """Requests for many unknown hashes leave no lock entries behind."""
    monkeypatch.setattr(snapshot_storage, "store", lambda: None)
    for i in range(20):
        assert not snapshot_storage.ensure(f"{i:040x}", "current", session.engine, None)
    assert snapshot_storage._locks == {}
