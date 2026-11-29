"""Snapshot storage: local files, a shared S3 bucket, or on-the-fly build.

Each hash is one zip archive in S3, `<SNAPSHOT_S3_URI>/<hash>.zip`, holding the
hash's local files as they are (already gzipped, stored without recompression)
and its manifest. The first replica that loads a hash builds and uploads it; the
others download it.

The uploading replica also uploads every file on its own, at the key of its route,
so S3 can serve the snapshots without the API, e.g. as a CDN's fallback origin while
the API is down: `<SNAPSHOT_S3_URI>/snapshot/<hash>/<path>`, and the manifest at
`<SNAPSHOT_S3_URI>/snapshot/<hash>`. The list of hashes whose files are all uploaded
is at `<SNAPSHOT_S3_URI>/snapshots`, as `/snapshots` returns it.

Uploading a hash, in this order:

1. The archive, only if it doesn't exist yet: the replica that uploads it uploads the
   rest, the others (e.g. building the same hash at the same time) upload nothing.
2. Every file on its own, then the manifest: the hash is listed from now on. As the
   archive is uploaded already, every replica can serve a listed hash.
"""

import gzip
import json
import logging
import os
import re
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event, Lock, Thread
from typing import IO, Optional
from urllib.parse import urlparse

from sqlalchemy.engine import Engine

from . import snapshots

logger = logging.getLogger(__name__)

# names inside an archive: a snapshot route plus the file suffix, nothing else
_MEMBER_NAME = re.compile(r"^[A-Za-z0-9_.:~-]+(/[A-Za-z0-9_.:~-]+)*\.json\.gz$")

# the list of hashes changes with every new hash: cache it briefly
LISTING_CACHE_CONTROL = "public, max-age=60"
# parallel uploads of a hash's files (about 1,600 of them); at most the S3 client's
# connection pool size (10 by default), or urllib3 discards connections
UPLOAD_WORKERS = 10


class S3Store:
    """A hash's snapshots as one zip archive in an S3 bucket."""

    def __init__(self, uri: str, client=None):
        parsed = urlparse(uri)
        if parsed.scheme != "s3" or not parsed.netloc:
            raise ValueError(f"Expected s3://bucket/prefix, got {uri!r}")
        self.bucket = parsed.netloc
        self.prefix = parsed.path.strip("/")
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client("s3")
        return self._client

    def _key(self, name: str) -> str:
        return f"{self.prefix}/{name}" if self.prefix else name

    def key(self, db_hash: str) -> str:
        return self._key(f"{db_hash}.zip")

    def file_key(self, db_hash: str, path: str) -> str:
        """Key of a snapshot file, the same as its route below `/`."""
        if path == snapshots.MANIFEST_PATH:
            return self._key(f"snapshot/{db_hash}")
        return self._key(f"snapshot/{db_hash}/{path}")

    @property
    def listing_key(self) -> str:
        return self._key("snapshots")

    def download(self, db_hash: str, hash_dir: Path) -> bool:
        """Download and unpack a hash's archive. False if there is none."""
        from botocore.exceptions import ClientError

        with tempfile.TemporaryFile() as tmp:
            try:
                self.client.download_fileobj(self.bucket, self.key(db_hash), tmp)
            except ClientError as e:
                if _error_code(e) in ("404", "NoSuchKey", "NotFound"):
                    return False
                raise
            tmp.seek(0)
            unpack(tmp, hash_dir)
        return True

    def upload(self, db_hash: str, hash_dir: Path) -> bool:
        """Upload a hash's archive and its files, unless the archive exists already.
        True if uploaded."""
        from botocore.exceptions import ClientError

        with tempfile.TemporaryFile() as tmp:
            pack(hash_dir, tmp)
            tmp.seek(0)
            try:
                # the first upload wins: S3 rejects this one if the key exists
                self.client.put_object(
                    Bucket=self.bucket, Key=self.key(db_hash), Body=tmp, IfNoneMatch="*"
                )
            except ClientError as e:
                if _error_code(e) in (
                    "PreconditionFailed",
                    "412",
                    "ConditionalRequestConflict",
                    "409",
                ):
                    return False
                raise
        self.upload_files(db_hash, hash_dir)
        return True

    def upload_files(self, db_hash: str, hash_dir: Path) -> None:
        """Upload every file of a hash on its own, the manifest last.

        If any file fails, the manifest isn't uploaded, so the hash isn't listed
        without all its files. It isn't retried either: the archive is uploaded
        already, so no replica uploads this hash again. The replicas still share it
        through the archive, and the next hash is uploaded anyway.
        """
        started = time.time()

        def put(path: str) -> None:
            self.client.put_object(
                Bucket=self.bucket,
                Key=self.file_key(db_hash, path),
                Body=snapshots.file_path(hash_dir, path).read_bytes(),
                ContentType="application/json",
                ContentEncoding="gzip",
                CacheControl=snapshots.CACHE_CONTROL,
            )

        paths = _manifest_paths(hash_dir)
        with ThreadPoolExecutor(max_workers=UPLOAD_WORKERS) as pool:
            futures = [pool.submit(put, path) for path in paths]
        # every upload is done here: collect all failures, not just the first one
        errors = [f.exception() for f in futures if f.exception() is not None]
        if errors:
            raise RuntimeError(
                f"{len(errors)} of {len(paths)} snapshot files of {db_hash} failed "
                "to upload, so its manifest wasn't uploaded, and /snapshots won't "
                f"list it; first error: {errors[0]!r}"
            ) from errors[0]
        put(snapshots.MANIFEST_PATH)
        logger.info(
            f"Uploaded {len(paths) + 1} snapshot files of {db_hash} "
            f"in {time.time() - started:.1f}s"
        )

    def list_hashes(self) -> list[tuple[str, datetime]]:
        """Hashes whose files are all uploaded (their manifest is), with the time
        their manifest was uploaded, newest first."""
        prefix = self._key("snapshot/")
        found = []
        request = {"Bucket": self.bucket, "Prefix": prefix, "Delimiter": "/"}
        while True:
            page = self.client.list_objects_v2(**request)
            for item in page.get("Contents", []):
                name = item["Key"][len(prefix) :]
                if snapshots.HASH_PATTERN.match(name):
                    found.append((name, item["LastModified"]))
            if not page.get("IsTruncated"):
                break
            request["ContinuationToken"] = page["NextContinuationToken"]
        return sorted(found, key=lambda found: found[1], reverse=True)

    def get_listing(self) -> Optional[dict]:
        """The uploaded list of hashes, or None if there is none."""
        from botocore.exceptions import ClientError

        try:
            response = self.client.get_object(Bucket=self.bucket, Key=self.listing_key)
        except ClientError as e:
            if _error_code(e) in ("404", "NoSuchKey", "NotFound"):
                return None
            raise
        return json.loads(response["Body"].read())

    def put_listing(self, listing: dict) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=self.listing_key,
            Body=json.dumps(listing).encode(),
            ContentType="application/json",
            CacheControl=LISTING_CACHE_CONTROL,
        )


def _error_code(error) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


def _member_name(path: str) -> str:
    return f"{path}{snapshots.FILE_SUFFIX}"


def _manifest_paths(hash_dir: Path) -> list[str]:
    """Every file of a complete build, as listed by its manifest."""
    manifest_file = snapshots.file_path(hash_dir, snapshots.MANIFEST_PATH)
    with gzip.open(manifest_file) as f:
        return json.load(f)["path"]


def pack(hash_dir: Path, fileobj: IO[bytes]) -> None:
    """Zip a complete build: every file of its manifest, then the manifest."""
    with zipfile.ZipFile(fileobj, "w", compression=zipfile.ZIP_STORED) as zf:
        for path in [*_manifest_paths(hash_dir), snapshots.MANIFEST_PATH]:
            zf.write(snapshots.file_path(hash_dir, path), _member_name(path))


def unpack(fileobj: IO[bytes], hash_dir: Path) -> None:
    """Unpack an archive into a hash's directory, the manifest last."""
    manifest_name = _member_name(snapshots.MANIFEST_PATH)
    with zipfile.ZipFile(fileobj) as zf:
        members = zf.infolist()
        for member in members:
            if not _MEMBER_NAME.match(member.filename) or ".." in member.filename:
                raise ValueError(
                    f"Unexpected file in snapshot archive: {member.filename}"
                )
        if manifest_name not in {m.filename for m in members}:
            raise ValueError("Snapshot archive has no manifest")
        for member in sorted(members, key=lambda m: m.filename == manifest_name):
            snapshots.write_atomically(hash_dir / member.filename, zf.read(member))


_store: Optional[S3Store] = None
_store_uri: Optional[str] = None


def store() -> Optional[S3Store]:
    """The shared store configured by `SNAPSHOT_S3_URI`, if any."""
    global _store, _store_uri
    uri = os.environ.get("SNAPSHOT_S3_URI") or None
    if uri != _store_uri:
        _store, _store_uri = (S3Store(uri) if uri else None), uri
    return _store


# ##############################################################################
# Loading and serving


# per hash: the lock and how many threads hold it or wait for it
_locks: dict[str, list] = {}
_locks_lock = Lock()


@contextmanager
def _lock(db_hash: str, blocking: bool = True):
    """One download, build or cleanup per hash at a time (R21).

    Yields whether the lock was acquired: always with `blocking`, and without it
    only if no other thread held it.

    A hash's entry is removed once no thread holds or waits for its lock, so
    requests for many different (e.g. made-up) hashes don't grow memory.
    """
    with _locks_lock:
        entry = _locks.setdefault(db_hash, [Lock(), 0])
        entry[1] += 1
    acquired = False
    try:
        acquired = entry[0].acquire(blocking)
        yield acquired
    finally:
        if acquired:
            entry[0].release()
        with _locks_lock:
            entry[1] -= 1
            if entry[1] == 0:
                _locks.pop(db_hash, None)


def _download(db_hash: str, hash_dir: Path) -> bool:
    shared = store()
    if shared is None:
        return False
    try:
        return shared.download(db_hash, hash_dir) and snapshots.is_complete(hash_dir)
    except Exception:
        logger.exception(f"Failed to download the snapshots of {db_hash}")
        return False


# after a failed build, don't build the same hash again for this long: requests
# would otherwise start one ~25 second build after the other while it keeps failing
BUILD_RETRY_SECONDS = 5 * 60
_failed_builds: dict[str, float] = {}


def _build_and_upload(
    engine: Engine, db_hash: str, hash_dir: Path, published_at: Optional[datetime]
) -> bool:
    failed = _failed_builds.get(db_hash)
    if failed is not None and time.time() - failed < BUILD_RETRY_SECONDS:
        return False
    try:
        with engine.connect() as conn:
            snapshots.build(conn, hash_dir, published_at)
    except Exception:
        logger.exception(f"Failed to build the snapshots of {db_hash}")
        _failed_builds[db_hash] = time.time()
        return False
    _failed_builds.pop(db_hash, None)
    shared = store()
    if shared is not None:
        try:
            if not shared.upload(db_hash, hash_dir):
                logger.info(f"Snapshots of {db_hash} were already uploaded")
        except Exception:
            logger.exception(f"Failed to upload the snapshots of {db_hash}")
    return True


def prepare(
    engine: Engine,
    db_hash: Optional[str],
    published_at: Optional[datetime],
    previous_hash: Optional[str] = None,
) -> None:
    """Make a database's snapshots available before switching to it (R20).

    Download them from S3, or else build them once (and upload them). Failures are
    logged as errors (reported to Sentry) and don't stop the switch: serving tries
    again on request (R21).
    """
    if db_hash is None:
        logger.info("No database hash (custom SC_DATA_DB_PATH?), skipping snapshots")
        return
    root = snapshots.snapshot_dir()
    hash_dir = root / db_hash
    with _lock(db_hash):
        if not snapshots.is_complete(hash_dir) and not _download(db_hash, hash_dir):
            _build_and_upload(engine, db_hash, hash_dir, published_at)
    upload_listing(db_hash)
    try:
        snapshots.cleanup(
            root,
            # keep the hash being replaced too, whatever its age: clients may be
            # partway through a refresh with it; the next load deletes it
            keep_hashes={db_hash, previous_hash} - {None},
            max_age=snapshots.local_retention_seconds(),
            # a hash being downloaded or built (e.g. on request) is left for later
            lock=lambda db_hash: _lock(db_hash, blocking=False),
        )
    except Exception:
        logger.exception("Failed to clean up local snapshots")


def ensure(
    db_hash: str,
    current_hash: Optional[str],
    engine: Optional[Engine],
    published_at: Optional[datetime],
) -> bool:
    """Make a hash's snapshots available locally, if possible (R21).

    `current_hash`, `engine` and `published_at` must come from the same version of
    the replica's database: building a hash from another database's engine would
    write (and upload) wrong data under that hash.

    Download them from S3, or, for the replica's current database, build them once.
    Returns whether the hash's build is complete locally.
    """
    hash_dir = snapshots.snapshot_dir() / db_hash
    if snapshots.is_complete(hash_dir):
        return True
    with _lock(db_hash):
        if snapshots.is_complete(hash_dir) or _download(db_hash, hash_dir):
            return True
        if db_hash == current_hash and engine is not None:
            built = _build_and_upload(engine, db_hash, hash_dir, published_at)
            if built:
                # prepare() listed S3 before this build, without this hash
                upload_listing(db_hash)
            return built
    return False


# ##############################################################################
# Listing


def _listing_doc(hashes: list[tuple[str, datetime]]) -> dict:
    """Columnar list of hashes, as `/snapshots` returns it."""
    return {
        "hash": [db_hash for db_hash, _ in hashes],
        "created_at": [
            created_at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            for _, created_at in hashes
        ],
    }


def upload_listing(current_hash: str) -> None:
    """Upload the list of hashes in S3, as `/snapshots` returns it, so S3 can serve
    it while the API is down.

    Every replica uploads it after loading a database, and after building one on
    request. Two replicas may list S3 while one of them is still uploading a new
    hash, and the list without it may be written last: then `/snapshots` lists the
    previous hash first until the next database switch. Logs a warning whenever
    the replica's current hash isn't listed, to see how often that happens.
    """
    shared = store()
    if shared is None:
        return
    try:
        listing = _listing_doc(shared.list_hashes())
        shared.put_listing(listing)
    except Exception:
        logger.exception("Failed to upload the list of snapshots to S3")
        return
    if current_hash not in listing["hash"]:
        newest = listing["hash"][0] if listing["hash"] else None
        logger.warning(
            f"The current hash {current_hash} isn't in the list of snapshots in S3 "
            f"(newest: {newest}): its files aren't all uploaded (yet), e.g. another "
            "replica is still uploading them, or their upload failed"
        )


def listing() -> dict:
    """Hashes with snapshots, newest first: the list uploaded to S3 by
    `upload_listing`, the same that S3 serves while the API is down, or this
    replica's own hashes when S3 isn't set up, or has no list (e.g. it failed).

    S3 is read on every call: `/snapshots` is rarely requested, and cached by the
    CDN.
    """
    shared = store()
    if shared is not None:
        try:
            uploaded = shared.get_listing()
            if uploaded and uploaded["hash"]:
                return uploaded
        except Exception:
            logger.exception("Failed to read the list of snapshots from S3")
    return _listing_doc(
        [
            (db_hash, datetime.fromtimestamp(mtime, tz=timezone.utc))
            for db_hash, mtime in snapshots.local_builds()
        ]
    )


# ##############################################################################
# Serving without holding request threads

# R21: requests for a hash that isn't local wait for its download or build for at
# most SNAPSHOT_REQUEST_WAIT_SECONDS, so request threads, shared with every other
# endpoint, are never held for a whole build. A job still running after the wait is
# answered as "preparing" (503, retry the same hash), one that finished without the
# hash as "not available" (404, re-pin to `current`).

READY = "ready"
PREPARING = "preparing"
UNAVAILABLE = "unavailable"


def request_wait_seconds() -> float:
    return float(os.environ.get("SNAPSHOT_REQUEST_WAIT_SECONDS", 3))


_jobs: dict[str, Event] = {}
_jobs_lock = Lock()


def _job(
    db_hash: str,
    current_hash: Optional[str],
    engine: Optional[Engine],
    published_at: Optional[datetime],
    done: Event,
) -> None:
    try:
        ensure(db_hash, current_hash, engine, published_at)
    except Exception:
        logger.exception(f"Failed to make the snapshots of {db_hash} available")
    finally:
        with _jobs_lock:
            _jobs.pop(db_hash, None)
        done.set()


def available(
    db_hash: str,
    current_hash: Optional[str],
    engine: Optional[Engine],
    published_at: Optional[datetime],
    wait: Optional[float] = None,
) -> str:
    """Whether a hash's build is complete locally, for serving (R21).

    Returns `READY` if it is. If it isn't, a background job downloads it from S3,
    or builds the replica's current database once (see `ensure`), and this waits
    for that job for at most `wait` seconds (`SNAPSHOT_REQUEST_WAIT_SECONDS`,
    default 3). Request threads never wait on the per-hash lock nor for a whole
    build, so a burst of snapshot requests can't use up the thread pool that serves
    every other endpoint.

    Returns `READY` if the job made the hash complete, `PREPARING` if the job is
    still running (a download that takes longer, or a build, about 25 seconds), and
    `UNAVAILABLE` if it finished without the hash (no archive in S3, a hash other
    than the current one, or a build that failed or recently failed).
    """
    hash_dir = snapshots.snapshot_dir() / db_hash
    if snapshots.is_complete(hash_dir):
        return READY
    with _jobs_lock:
        done = _jobs.get(db_hash)
        if done is None:
            done = Event()
            _jobs[db_hash] = done
            Thread(
                target=_job,
                args=(db_hash, current_hash, engine, published_at, done),
                name=f"snapshot-{db_hash[:12]}",
                daemon=True,
            ).start()
    finished = done.wait(request_wait_seconds() if wait is None else wait)
    if snapshots.is_complete(hash_dir):
        return READY
    return UNAVAILABLE if finished else PREPARING
