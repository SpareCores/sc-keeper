"""Text (Markdown) copies of the sparecores.com data pages, under `/text` + the page's
path, like the text-only editions of news sites.

sparecores.com forwards its `.md` URLs here without the suffix, e.g.
`/server/aws/m7g.large.md` to `/text/server/aws/m7g.large`. The server and database
search tables (`/text/servers`, `/text/databases`) are defined next to the searches in
`api.py`.
"""

from collections import defaultdict
from typing import Annotated, List

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import PlainTextResponse
from sc_crawler.table_fields import ResourceType, Status
from sc_crawler.tables import (
    BenchmarkScore,
    ComplianceFramework,
    Database,
    DatabasePrice,
    Region,
    Server,
    ServerPrice,
    Storage,
    Vendor,
    VendorComplianceLink,
    Zone,
)
from sqlmodel import Session, and_, distinct, func, or_, select

from ..database import get_db
from ..helpers import (
    get_database_dict,
    get_server_dict,
    not_archived,
    status_filter,
)
from ..limits import heavy_job_dep
from ..markdown import pages
from ..markdown.format import page_url
from ..markdown.tables import database_table
from ..references import DatabaseWithScore, ServerWithScore
from ..views import DatabaseExtra, ServerExtra
from .database import get_database_details
from .server import get_server_benchmarks, get_server_details
from .table_metadata import table_metadata_server
from .tables import table_benchmark

router = APIRouter()

MAX_COMPARED = 10
"""The most servers or databases on a compare page."""


class MarkdownResponse(PlainTextResponse):
    media_type = "text/markdown"


def markdown_response(text: str, canonical: str | None = None) -> MarkdownResponse:
    """Markdown with a `Link` header to the HTML page it copies, if there is one."""
    headers = {"Link": f'<{canonical}>; rel="canonical"'} if canonical else None
    return MarkdownResponse(text, headers=headers)


def benchmark_meta(db: Session) -> dict:
    return {b.benchmark_id: b for b in table_benchmark(db)}


def servers_with_scores(db: Session, *conditions) -> List[ServerWithScore]:
    """Servers (of every status but archived) with their SCore and cheapest prices."""
    rows = db.exec(
        select(Server, ServerExtra)
        .join(
            ServerExtra,
            (Server.vendor_id == ServerExtra.vendor_id)
            & (Server.server_id == ServerExtra.server_id),
            isouter=True,
        )
        .where(not_archived(Server.status), *conditions)
    ).all()
    servers = []
    for server, extra in rows:
        item = ServerWithScore.model_validate(server.model_dump())
        if extra:
            item.score = extra.score
            item.min_price = extra.min_price
            item.min_price_spot = extra.min_price_spot
            item.min_price_ondemand = extra.min_price_ondemand
            item.min_price_ondemand_monthly = extra.min_price_ondemand_monthly
            if extra.score and extra.min_price:
                item.score_per_price = round(extra.score / extra.min_price, 4)
        servers.append(item)
    return servers


def databases_with_prices(db: Session, *conditions) -> List[DatabaseWithScore]:
    """Databases (of every status but archived) with their cheapest prices."""
    rows = db.exec(
        select(Database, DatabaseExtra)
        .join(
            DatabaseExtra,
            (Database.vendor_id == DatabaseExtra.vendor_id)
            & (Database.database_id == DatabaseExtra.database_id),
            isouter=True,
        )
        .where(not_archived(Database.status), *conditions)
    ).all()
    databases = []
    for database, extra in rows:
        item = DatabaseWithScore.model_validate(database.model_dump())
        if extra:
            item.min_price = extra.min_price
            item.min_price_ondemand = extra.min_price_ondemand
            item.min_price_ondemand_monthly = extra.min_price_ondemand_monthly
        databases.append(item)
    return databases


def pgbench_peak_scores(db: Session, vendor_ids: list[str]) -> dict:
    """The pgbench peak TPM of the databases of the vendors, by (vendor, database)."""
    rows = db.exec(
        select(
            BenchmarkScore.vendor_id, BenchmarkScore.resource_id, BenchmarkScore.score
        )
        .where(BenchmarkScore.resource_type == ResourceType.DATABASE)
        .where(BenchmarkScore.status == Status.ACTIVE)
        .where(BenchmarkScore.benchmark_id == "pgbench:heavy_read_only:peak")
        .where(BenchmarkScore.vendor_id.in_(vendor_ids))
    ).all()
    return {(vendor_id, database_id): score for vendor_id, database_id, score in rows}


def orderable(table):
    """The condition for the servers or databases that can be ordered by their status.
    They also need an active price."""
    return status_filter(table.status, only_active=False, only_orderable=True)


def vendor_counts(db: Session) -> dict:
    """The number of active regions and zones, and of servers and databases that can be
    ordered, by vendor ID."""
    regions = select(Region.vendor_id, func.count()).where(
        Region.status == Status.ACTIVE
    )
    zones = (
        select(Zone.vendor_id, func.count())
        .join(Zone.region)
        .where(Zone.status == Status.ACTIVE, Region.status == Status.ACTIVE)
    )
    # the minimum prices consider the active prices only
    servers = (
        select(Server.vendor_id, func.count())
        .join(
            ServerExtra,
            (Server.vendor_id == ServerExtra.vendor_id)
            & (Server.server_id == ServerExtra.server_id),
        )
        .where(orderable(Server), ServerExtra.min_price.isnot(None))
    )
    databases = (
        select(Database.vendor_id, func.count())
        .join(
            DatabaseExtra,
            (Database.vendor_id == DatabaseExtra.vendor_id)
            & (Database.database_id == DatabaseExtra.database_id),
        )
        .where(orderable(Database), DatabaseExtra.min_price.isnot(None))
    )
    return {
        "regions": dict(db.exec(regions.group_by(Region.vendor_id)).all()),
        "zones": dict(db.exec(zones.group_by(Zone.vendor_id)).all()),
        "servers": dict(db.exec(servers.group_by(Server.vendor_id)).all()),
        "databases": dict(db.exec(databases.group_by(Database.vendor_id)).all()),
    }


def vendor_compliance(db: Session) -> dict[str, list[str]]:
    """The names of the compliance frameworks of the vendors, by vendor ID."""
    frameworks = defaultdict(list)
    for vendor_id, name in db.exec(
        select(VendorComplianceLink.vendor_id, ComplianceFramework.abbreviation)
        .join(ComplianceFramework)
        .where(VendorComplianceLink.status == Status.ACTIVE)
        .order_by(ComplianceFramework.abbreviation)
    ):
        frameworks[vendor_id].append(name)
    return frameworks


def region_counts(db: Session, vendor_id: str | None = None) -> dict:
    """The number of active zones, and of servers and databases that can be ordered, by
    (vendor_id, region_id), at one or all vendors."""

    def count(table, column, parent, condition) -> dict:
        """Count the active records with a `parent` meeting the `condition`."""
        query = (
            select(table.vendor_id, table.region_id, func.count(distinct(column)))
            .join(parent)
            .where(table.status == Status.ACTIVE, condition)
            .group_by(table.vendor_id, table.region_id)
        )
        if vendor_id:
            query = query.where(table.vendor_id == vendor_id)
        return {(vendor, region): n for vendor, region, n in db.exec(query)}

    return {
        "zones": count(Zone, Zone.zone_id, Zone.region, Region.status == Status.ACTIVE),
        "servers": count(
            ServerPrice, ServerPrice.server_id, ServerPrice.server, orderable(Server)
        ),
        "databases": count(
            DatabasePrice,
            DatabasePrice.database_id,
            DatabasePrice.database,
            orderable(Database),
        ),
    }


def databases_table(
    db: Session,
    databases: list,
    with_vendor: bool,
    sort: bool = True,
    benchmark: str | None = None,
) -> str:
    """The table of databases, sorted by engine, family, vCPUs and memory if `sort`, with
    the scores of the `benchmark` selected in a search."""
    if not databases:
        return ""
    if sort:
        databases = sorted(
            databases,
            key=lambda d: (
                str(d.engine),
                d.family or "",
                d.vcpus or 0,
                d.memory_amount or 0,
            ),
        )
    vendor_ids = sorted({d.vendor_id for d in databases})
    peak_scores = pgbench_peak_scores(db, vendor_ids)
    # the server IDs of gcp are internal numbers
    server_references = {
        (vendor_id, server_id): api_reference
        for vendor_id, server_id, api_reference in db.exec(
            select(Server.vendor_id, Server.server_id, Server.api_reference).where(
                Server.vendor_id.in_(vendor_ids), not_archived(Server.status)
            )
        )
    }
    return database_table(
        databases,
        peak_scores,
        server_references,
        with_vendor=with_vendor,
        benchmark=benchmark,
    )


@router.get("/server/{vendor}/{server}", response_class=MarkdownResponse)
def server_markdown(
    request: Request,
    vendor: Annotated[str, Path(description="Vendor ID.")],
    server: Annotated[str, Path(description="Server ID or API reference.")],
    db: Session = Depends(get_db),
) -> MarkdownResponse:
    """The sparecores.com page of a server as Markdown: summary, specs, prices per
    region, benchmark results, similar servers and FAQ. Servers of any status (but
    archived) have a page."""
    server_id = get_server_dict(vendor, server)["server_id"]
    details = get_server_details(request, vendor, server_id, db)
    text = pages.server_page(
        details, table_metadata_server(db)["fields"], benchmark_meta(db)
    )
    s = details.server
    return markdown_response(text, page_url("server", vendor, s["api_reference"]))


@router.get("/database/{vendor}/{database}", response_class=MarkdownResponse)
def database_markdown(
    request: Request,
    vendor: Annotated[str, Path(description="Vendor ID.")],
    database: Annotated[str, Path(description="Database ID or API reference.")],
    db: Session = Depends(get_db),
) -> MarkdownResponse:
    """The sparecores.com page of a managed database as Markdown: summary, specs,
    prices per region and high availability setup, and benchmark results. Databases of
    any status (but archived) have a page."""
    database_id = get_database_dict(vendor, database)["database_id"]
    details = get_database_details(request, vendor, database_id, db)
    text = pages.database_page(details, benchmark_meta(db))
    d = details.database
    return markdown_response(text, page_url("database", vendor, d["api_reference"]))


@router.get(
    "/regions",
    response_class=MarkdownResponse,
    dependencies=[Depends(heavy_job_dep)],
)
def regions_markdown(db: Session = Depends(get_db)) -> MarkdownResponse:
    """The sparecores.com page listing the regions of all vendors as Markdown: their
    location, founding year, and the number of zones, servers and databases."""
    regions = db.exec(select(Region).where(not_archived(Region.status))).all()
    text = pages.regions_page(regions, region_counts(db))
    return markdown_response(text, page_url("regions"))


@router.get("/vendors", response_class=MarkdownResponse)
def vendors_markdown(db: Session = Depends(get_db)) -> MarkdownResponse:
    """The sparecores.com page listing the cloud vendors as Markdown, with the number of
    their available regions, zones, servers and databases, and their compliance
    frameworks."""
    vendors = db.exec(select(Vendor).where(not_archived(Vendor.status))).all()
    text = pages.vendors_page(vendors, vendor_counts(db), vendor_compliance(db))
    return markdown_response(text, page_url("vendors"))


@router.get(
    "/vendor/{vendor}",
    response_class=MarkdownResponse,
    dependencies=[Depends(heavy_job_dep)],
)
def vendor_markdown(
    vendor: Annotated[str, Path(description="Vendor ID.")],
    db: Session = Depends(get_db),
) -> MarkdownResponse:
    """The sparecores.com page of a vendor as Markdown: its details, and tables of its
    regions, servers, databases and storage types, whatever their status."""
    vendor_obj = db.get(Vendor, vendor)
    if vendor_obj is None or vendor_obj.status == Status.ARCHIVED:
        raise HTTPException(status_code=404, detail="Vendor not found")
    regions = db.exec(
        select(Region).where(Region.vendor_id == vendor, not_archived(Region.status))
    ).all()
    storages = db.exec(
        select(Storage).where(Storage.vendor_id == vendor, not_archived(Storage.status))
    ).all()
    databases = databases_with_prices(db, Database.vendor_id == vendor)
    text = pages.vendor_page(
        vendor_obj,
        vendor_compliance(db).get(vendor, []),
        regions,
        region_counts(db, vendor),
        servers_with_scores(db, Server.vendor_id == vendor),
        databases_table(db, databases, with_vendor=False),
        len(databases),
        storages,
    )
    return markdown_response(text, page_url("vendor", vendor))


def _resolve(ids: list[str], kind: str, lookup) -> list[tuple[str, str]]:
    """Unique `vendor/id` pairs resolved to (vendor ID, ID), in the order given."""
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_COMPARED:
        raise HTTPException(
            status_code=422, detail=f"At most {MAX_COMPARED} {kind}s can be compared."
        )
    resolved, unknown = [], []
    for item in ids:
        vendor, _, resource = item.partition("/")
        try:
            resolved.append((vendor, lookup(vendor, resource)))
        except HTTPException:
            unknown.append(item)
    if unknown:
        raise HTTPException(
            status_code=404, detail=f"Unknown {kind}(s): {', '.join(unknown)}"
        )
    return resolved


@router.get(
    "/servers/compare",
    response_class=MarkdownResponse,
    dependencies=[Depends(heavy_job_dep)],
)
def compare_servers_markdown(
    server: Annotated[
        List[str],
        Query(
            description=f"Servers as `vendor/server` (ID or API reference), at most "
            f"{MAX_COMPARED}, e.g. `aws/m7g.large`."
        ),
    ],
    db: Session = Depends(get_db),
) -> MarkdownResponse:
    """Servers side by side as Markdown: specs, cheapest prices and benchmark results.

    No `Link` header: sparecores.com adds it for its curated comparisons."""
    pks = _resolve(server, "server", lambda v, s: get_server_dict(v, s)["server_id"])
    found = {
        (s.vendor_id, s.server_id): s
        for s in servers_with_scores(
            db,
            or_(*[and_(Server.vendor_id == v, Server.server_id == s) for v, s in pks]),
        )
    }
    # the cached lookup of the names might still have a server dropped by a data update
    dropped = [
        f"{vendor}/{server_id}"
        for vendor, server_id in pks
        if (vendor, server_id) not in found
    ]
    if dropped:
        raise HTTPException(
            status_code=404, detail=f"Unknown server(s): {', '.join(dropped)}"
        )
    servers = [(found[pk], get_server_benchmarks(pk, db=db)) for pk in pks]
    text = pages.compare_servers(
        servers, table_metadata_server(db)["fields"], benchmark_meta(db)
    )
    return markdown_response(text)


@router.get(
    "/databases/compare",
    response_class=MarkdownResponse,
    dependencies=[Depends(heavy_job_dep)],
)
def compare_databases_markdown(
    request: Request,
    database: Annotated[
        List[str],
        Query(
            description=f"Databases as `vendor/database` (ID or API reference), at "
            f"most {MAX_COMPARED}, e.g. `aws/db.m7g.large`."
        ),
    ],
    db: Session = Depends(get_db),
) -> MarkdownResponse:
    """Databases side by side as Markdown: specs, cheapest prices and benchmark
    results.

    No `Link` header: sparecores.com adds it for its curated comparisons."""
    pks = _resolve(
        database, "database", lambda v, d: get_database_dict(v, d)["database_id"]
    )
    details = [get_database_details(request, v, d, db) for v, d in pks]
    return markdown_response(pages.compare_databases(details, benchmark_meta(db)))
