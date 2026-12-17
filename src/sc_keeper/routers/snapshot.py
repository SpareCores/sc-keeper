"""Database table snapshots pinned to a hash.

Every route serves a columnar JSON file built in advance, gzipped, including the
available records (active or planned for retirement, whose references are kept too;
servers and databases with every status except archived), without the `observed_at`
timestamp and the `content_hash` the crawler uses to detect changes.
"""

import gzip
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, List, Optional

from fastapi import APIRouter, Request, Security
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field, TypeAdapter, create_model
from pydantic.errors import PydanticSchemaGenerationError

from .. import parameters as options
from .. import snapshot_storage, snapshots
from ..auth import User, current_user
from ..data_version import (
    DATA_HASH_HEADER,
    DATA_PUBLISHED_AT_HEADER,
    format_published_at,
)
from ..database import request_version, session
from ..references import SnapshotList, SnapshotManifest

router = APIRouter()
# /snapshots, outside the /snapshot prefix of `router`
listing_router = APIRouter()

CACHE_CONTROL = snapshots.CACHE_CONTROL
# R17: problem types
NOT_FOUND = "/problems/not-found"
NOT_AVAILABLE = "/problems/snapshot-not-available"
PREPARING = "/problems/snapshot-preparing"
# how long a client waits before retrying a hash that's being prepared
RETRY_AFTER_SECONDS = 5

_ID = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_:.-]*$")

ERROR_RESPONSES = {
    401: {"description": "No API key."},
    404: {
        "description": (
            "Hash not available (problem type `/problems/snapshot-not-available`), "
            "or unknown table, vendor or malformed id (`/problems/not-found`)."
        )
    },
    406: {"description": "The request doesn't accept gzip."},
    503: {
        "description": (
            "The hash is being prepared on this replica (problem type "
            "`/problems/snapshot-preparing`): retry the same request after "
            "`Retry-After` seconds."
        )
    },
}


# ##############################################################################
# Response models (documentation only)


def _documentable(annotation) -> Any:
    """A list of the column's type, or of any JSON value when pydantic can't describe
    the type (e.g. sc-crawler's HashableDict of benchmark configs)."""
    try:
        TypeAdapter(List[annotation]).json_schema()
        return List[annotation]
    except PydanticSchemaGenerationError:
        return List[Any]


def columnar_model(model) -> type[BaseModel]:
    """A columnar response model of a table: one list per snapshot column (R12)."""
    table = model.__table__
    fields = {}
    for column in snapshots._columns(table):
        info = model.model_fields.get(column)
        if info is not None:
            annotation, description = info.annotation, info.description
        else:  # columns added by sc-keeper, e.g. price_monthly
            annotation = Optional[table.c[column].type.python_type]
            description = table.c[column].doc
        fields[column] = (_documentable(annotation), Field(description=description))
    return create_model(
        f"{model.__name__}Snapshot",
        __doc__=f"Columnar snapshot of the `{table.name}` table.",
        **fields,
    )


# ##############################################################################
# Serving


def _problem(
    status: int,
    title: str,
    type_: Optional[str] = None,
    headers: Optional[dict] = None,
    **extra,
):
    content = {"type": type_ or "about:blank", "title": title, "status": status}
    return JSONResponse(
        content | extra,
        status_code=status,
        media_type="application/problem+json",
        headers=headers,
    )


def _not_found() -> JSONResponse:
    return _problem(404, "Unknown snapshot", NOT_FOUND)


def _preparing(db_hash: str, current: Optional[str]) -> JSONResponse:
    return _problem(
        503,
        "Snapshot being prepared",
        PREPARING,
        headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
        requested=db_hash,
        current=current,
    )


def _not_available(db_hash: str, current: Optional[str]) -> JSONResponse:
    return _problem(
        404,
        "Snapshot not available",
        NOT_AVAILABLE,
        requested=db_hash,
        current=current,
        available=snapshots.local_hashes(),
    )


def accepts_gzip(accept_encoding: Optional[str]) -> bool:
    """Whether `Accept-Encoding` lists `gzip` or `*` with a non-zero quality (R14).

    An explicit `gzip` entry decides, so `gzip;q=0, *` refuses gzip: `*` only counts
    for codings not listed otherwise (RFC 9110, section 12.5.3).
    """
    qualities = {}
    for item in (accept_encoding or "").split(","):
        coding, *params = [part.strip() for part in item.split(";")]
        quality = 1.0
        for param in params:
            name, _, value = param.partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
        qualities[coding.lower()] = quality
    if "gzip" in qualities:
        return qualities["gzip"] > 0
    return qualities.get("*", 0) > 0


def _gzip_mtime(path: Path) -> int:
    with open(path, "rb") as f:
        return int.from_bytes(f.read(10)[4:8], "little")


def _headers(db_hash: str, mtime: int) -> dict[str, str]:
    headers = {
        "Content-Encoding": "gzip",
        "Cache-Control": CACHE_CONTROL,
        "Vary": "Accept-Encoding",
        DATA_HASH_HEADER: db_hash,
    }
    if mtime:
        published_at = datetime.fromtimestamp(mtime, tz=timezone.utc)
        headers[DATA_PUBLISHED_AT_HEADER] = format_published_at(published_at)
    return headers


class _SnapshotFileResponse(FileResponse):
    """A file response without ETag and Last-Modified.

    Those would come from the local file's modification time, so they would differ
    between replicas for the same content. The hash in the path and the manifest's
    checksums identify the content instead.
    """

    def set_stat_headers(self, stat_result) -> None:
        self.headers.setdefault("content-length", str(stat_result.st_size))

    def _should_use_range(self, http_if_range: str) -> bool:
        # an If-Range can't match a validator that was never sent: serve the whole
        # file (FileResponse's own check expects both headers, and would fail)
        return False


_vendor_cache: dict[Path, frozenset[str]] = {}
_vendor_cache_lock = Lock()


def _vendors(hash_dir: Path) -> frozenset[str]:
    """Vendors in a complete build, from its `vendor` snapshot.

    Cached only when read, so a missing file (e.g. a directory being deleted) is
    looked up again next time instead of being remembered as no vendors. Request
    threads share the cache, so it's only read and changed under a lock.
    """
    with _vendor_cache_lock:
        vendors = _vendor_cache.get(hash_dir)
    if vendors is not None:
        return vendors
    try:
        with gzip.open(snapshots.file_path(hash_dir, "vendor")) as f:
            vendors = frozenset(json.load(f)["vendor_id"])
    except FileNotFoundError:
        return frozenset()
    with _vendor_cache_lock:
        while len(_vendor_cache) >= 16:
            _vendor_cache.pop(next(iter(_vendor_cache)))
        _vendor_cache[hash_dir] = vendors
    return vendors


def _serve(
    request: Request,
    db_hash: str,
    path: str,
    vendor: Optional[str] = None,
    empty_columns: Optional[list[str]] = None,
) -> Response:
    """Serve a snapshot file from the first source that has it (R21)."""
    if not accepts_gzip(request.headers.get("accept-encoding")):
        return _problem(406, "Send Accept-Encoding: gzip")
    # the version the request started on, as in its SC-Data-* headers, so a problem's
    # `current` matches them; one read, so its hash and engine always match
    version = request_version.get() or session.version
    current = version.hash if version else None
    if not snapshots.HASH_PATTERN.match(db_hash):
        return _not_available(db_hash, current)

    hash_dir = snapshots.snapshot_dir() / db_hash
    target = snapshots.file_path(hash_dir, path)
    if not target.is_file():
        state = snapshot_storage.available(
            db_hash,
            current,
            version.engine if version else None,
            version.published_at if version else None,
        )
        if not target.is_file():
            if state == snapshot_storage.PREPARING:
                return _preparing(db_hash, current)
            if state == snapshot_storage.UNAVAILABLE:
                return _not_available(db_hash, current)
            # R11: a well-formed benchmark id without rows gets empty arrays
            if empty_columns is not None and vendor in _vendors(hash_dir):
                mtime = _gzip_mtime(
                    snapshots.file_path(hash_dir, snapshots.MANIFEST_PATH)
                )
                doc = {column: [] for column in empty_columns}
                _, compressed = snapshots.encode_file(doc, mtime)
                return Response(
                    compressed,
                    media_type="application/json",
                    headers=_headers(db_hash, mtime),
                )
            return _not_found()

    return _SnapshotFileResponse(
        target,
        media_type="application/json",
        headers=_headers(db_hash, _gzip_mtime(target)),
    )


# ##############################################################################
# Route descriptions

_CONSISTENCY = """Snapshots let you read several tables from the same version of the database:
every file of one `{hash}` comes from the same database, so references between them
always resolve, e.g. every price's server is in the `server` snapshot of that hash.
Pin the newest hash from `/snapshots` at the start of a refresh, and fetch every file
with it. `/snapshot/{hash}` lists the files with checksums, so you can skip the ones
that didn't change since your last refresh."""

_USAGE = """The response is immutable for a hash, requires an API key, and is sent gzipped only:
send `Accept-Encoding: gzip` (e.g. `curl --compressed`), or you get a `406`. A `503` of
type `/problems/snapshot-preparing` means the replica is still downloading or building
the hash: retry the same request after `Retry-After` seconds (for about a minute at
most). A `404` of type `/problems/snapshot-not-available` means the hash isn't
available: switch to the `current` hash in the response body, and fetch again the files
you already fetched. A `404` of type `/problems/not-found` is an unknown table, vendor
or id: don't retry."""


def _contents(prices: bool = False) -> str:
    lines = [
        "- Servers and databases with every status except `archived`, including "
        "`inactive` and `retired` ones, as customers still run retired types. Not every server or "
        "database can be ordered: filter on `status` (`active` or "
        "`planned-for-retirement`) for the ones that can.",
        "- Only available records (status `active` or `planned-for-retirement`) of "
        "every other table, including the rows that reference servers and databases, "
        "such as prices, benchmark scores and descriptions. Rows that reference an "
        "inactive or retired record of these tables are left out too (e.g. the prices "
        "in an inactive zone).",
        "- Every column of the table except `observed_at` and `content_hash`: the hash "
        "already identifies the data version. For per-row timestamps, use `/table/*`.",
    ]
    if prices:
        lines.append(
            "- Prices (`price`, `price_upfront`, `price_monthly` and the tiers of "
            "`price_tiered`) converted to USD, unrounded, with `currency` set to `USD`. "
            "Rows whose prices can't be converted (a currency missing from the exchange "
            "rates) are left out."
        )
    lines += [
        "- Sorted by the table's primary key.",
        "- Columnar JSON: one array per column, with one element per row, all arrays "
        "of the same length.",
    ]
    return "\n".join(lines)


def _description(intro: str, prices: bool = False) -> str:
    return f"{intro}\n\n{_CONSISTENCY}\n\nContents:\n\n{_contents(prices)}\n\n{_USAGE}"


# ##############################################################################
# Routes


# R24
@listing_router.get(
    "/snapshots",
    response_model=SnapshotList,
    summary="List snapshots",
    description=(
        "Database hashes with snapshots, newest first, as columnar JSON: the hash "
        "(`hash`) and when its snapshots became available (`created_at`). Pin the "
        "first one at the start of a refresh, and fetch every `/snapshot/{hash}/...` "
        "file with it. Older hashes stay listed until they expire, at least a day "
        "after they were created, so one may be gone already: its files then return "
        "a `404` of type `/problems/snapshot-not-available`, naming the `current` "
        "hash. Public, no API key needed, and cached for a minute."
    ),
)
def snapshot_list() -> Response:
    """List the database hashes with snapshots, newest first."""
    return JSONResponse(
        snapshot_storage.listing(),
        headers={"Cache-Control": snapshot_storage.LISTING_CACHE_CONTROL},
    )


@router.get(
    "/{hash}",
    response_model=SnapshotManifest,
    responses=ERROR_RESPONSES,
    summary="Snapshot manifest",
    description=(
        "Every snapshot file of a database hash, sorted by path: its route below "
        "`/snapshot/{hash}/` (`path`), its number of rows (`rows`), and the SHA-256 of "
        "its uncompressed JSON (`sha256`). Columnar JSON like the snapshots: one "
        "array per field, the i-th element of each describing the i-th file, e.g. "
        '`{"path": ["country", "server/aws"], "rows": [54, 1419], "sha256": '
        '["41d0…", "7ab3…"]}`. Compare the checksums with your last refresh '
        "to skip files that didn't change, e.g. specs, regions and zones, which rarely "
        "do. The manifest also lists which tables, vendors and benchmarks the hash "
        "has.\n\n" + _CONSISTENCY + "\n\n" + _USAGE
    ),
)
def snapshot_manifest(
    request: Request, hash: options.snapshot_hash, user: User = Security(current_user)
) -> Response:
    """List every snapshot file of a database hash."""
    return _serve(request, hash, snapshots.MANIFEST_PATH)


def _add_global_route(model) -> None:
    table = model.__table__.name

    def endpoint(
        request: Request,
        hash: options.snapshot_hash,
        user: User = Security(current_user),
    ) -> Response:
        return _serve(request, hash, table)

    endpoint.__doc__ = f"Snapshot of the `{table}` table."
    router.add_api_route(
        f"/{{hash}}/{table}",
        endpoint,
        description=_description(f"Snapshot of the `{table}` table."),
        methods=["GET"],
        response_model=columnar_model(model),
        responses=ERROR_RESPONSES,
        name=f"snapshot_{table}",
        summary=f"Snapshot of {table}",
    )


def _add_vendor_route(model) -> None:
    table = model.__table__.name

    def endpoint(
        request: Request,
        hash: options.snapshot_hash,
        vendor: options.snapshot_vendor,
        user: User = Security(current_user),
    ) -> Response:
        if not _ID.match(vendor):
            return _not_found()
        return _serve(request, hash, f"{table}/{vendor}")

    endpoint.__doc__ = f"Snapshot of the `{table}` table for one vendor."
    router.add_api_route(
        f"/{{hash}}/{table}/{{vendor}}",
        endpoint,
        description=_description(
            f"Snapshot of the `{table}` table for one vendor. A vendor without rows in "
            "the table gets empty arrays.",
            prices=table in snapshots.PRICE_TABLES,
        ),
        methods=["GET"],
        response_model=columnar_model(model),
        responses=ERROR_RESPONSES,
        name=f"snapshot_{table}",
        summary=f"Snapshot of {table}",
    )


for _model in snapshots.GLOBAL_TABLES:
    _add_global_route(_model)
for _model in snapshots.VENDOR_TABLES:
    _add_vendor_route(_model)

_score_columns = snapshots._columns(snapshots.SCORE_TABLE.__table__)


@router.get(
    "/{hash}/benchmark_score/{vendor}/{benchmark_id}",
    response_model=columnar_model(snapshots.SCORE_TABLE),
    responses=ERROR_RESPONSES,
    summary="Snapshot of benchmark_score",
    description=_description(
        "Benchmark scores of one vendor and benchmark, with every config, for servers "
        "and databases (`resource_type`). Tell configs apart by the `config` column, "
        "and join `resource_id` to the `server_id` of the `server` snapshot (or the "
        "`database_id` of the `database` snapshot), e.g. to get `api_reference`, which "
        "differs from the id at some vendors. A benchmark without rows for the vendor "
        "gets empty arrays. The `benchmark` snapshot lists every benchmark."
    ),
)
def snapshot_benchmark_score(
    request: Request,
    hash: options.snapshot_hash,
    vendor: options.snapshot_vendor,
    benchmark_id: options.snapshot_benchmark_id,
    user: User = Security(current_user),
) -> Response:
    """Scores of one vendor and benchmark, with every config."""
    if not _ID.match(vendor) or not _ID.match(benchmark_id):
        return _not_found()
    return _serve(
        request,
        hash,
        f"benchmark_score/{vendor}/{benchmark_id}",
        vendor=vendor,
        empty_columns=_score_columns,
    )


# Registered last, so it only matches paths no route above does, e.g. an unknown table
# or a vendor table without a vendor: they get the documented problem type (R17)
# instead of the framework's plain 404. Hidden from the API docs.
@router.get("/{hash}/{rest:path}", include_in_schema=False)
def snapshot_unknown(
    request: Request,
    hash: options.snapshot_hash,
    rest: str,
    user: User = Security(current_user),
) -> Response:
    return _not_found()
