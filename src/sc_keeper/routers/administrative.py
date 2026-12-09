from collections import defaultdict
from enum import StrEnum
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, List, Optional

from fastapi import APIRouter, Depends, Query, Response, Security
from sc_crawler.table_fields import ResourceType
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    Database,
    DatabasePrice,
    DatabaseStorage,
    DatabaseStoragePrice,
    Ipv4Price,
    Region,
    Server,
    ServerPrice,
    Status,
    Storage,
    StoragePrice,
    TrafficPrice,
    Vendor,
    Zone,
)
from sqlmodel import Session, func, select, text

from .. import parameters as options
from .. import snapshots
from ..auth import User, current_user
from ..data_version import format_published_at
from ..database import DataVersion, get_db, request_version, session
from ..helpers import not_archived
from ..limits import heavy_job_dep
from ..references import (
    BenchmarkHistogram,
    BenchmarkScoreStatsItem,
    DebugInfoResponse,
    HealthcheckResponse,
    PingResponse,
)
from ..views import ServerBenchmarkFamily, ServerExtra

router = APIRouter()


package_versions = {
    pkg: version(pkg)
    for pkg in ["sparecores-crawler", "sparecores-data", "sparecores-keeper"]
}

# set at Docker build time, see docker/overlay_inspector_rules.py
_inspector_rules_source_file = (
    Path(__file__).parent.parent / "inspector_rules_source.txt"
)
inspector_rules_source = (
    _inspector_rules_source_file.read_text().strip()
    if _inspector_rules_source_file.exists()
    else "pypi"
)


@router.get("/ping")
async def ping() -> PingResponse:
    """Liveness check: answers as long as the process responds.

    Unlike `/healthcheck`, it doesn't use the database nor the thread pool that the
    other endpoints share, so it doesn't tell whether the replica can serve requests.
    A failing `/healthcheck` with a working `/ping` means a busy or stuck thread pool,
    not a dead process.
    """
    return {"status": "ok"}


@router.get("/healthcheck")
def healthcheck(db: Session = Depends(get_db)) -> HealthcheckResponse:
    """Quickly return package and database version information."""
    # the version the request started on, as in its SC-Data-* headers, so the body
    # and the headers always agree, even during a database switch
    version = request_version.get() or session.version
    return {
        "packages": package_versions,
        "database_last_updated": session.last_updated,
        "database_hash": version.hash,
        "database_published_at": (
            format_published_at(version.published_at) if version.published_at else None
        ),
        "database_alembic_version": db.exec(
            text("SELECT version_num FROM zzz_alembic_version")
        ).one()[0],
        "inspector_rules": inspector_rules_source,
        "snapshot_hashes": snapshots.local_hashes(),
    }


@router.get("/me")
def me(user: User = Security(current_user)) -> User:
    """Return the current user after authentication."""
    return user


# the tables counted by /stats, returned as total_<name>
STATS_TABLES = {
    "vendors": Vendor,
    "regions": Region,
    "zones": Zone,
    "servers": Server,
    "server_prices": ServerPrice,
    "storages": Storage,
    "storage_prices": StoragePrice,
    "traffic_prices": TrafficPrice,
    "ipv4_prices": Ipv4Price,
    "databases": Database,
    "database_prices": DatabasePrice,
    "database_storages": DatabaseStorage,
    "database_storage_prices": DatabaseStoragePrice,
    "benchmark_scores": BenchmarkScore,
}
StatsTable = StrEnum("StatsTable", {name: name for name in STATS_TABLES})


@router.get("/stats")
def get_stats(
    vendor: options.vendor = None,
    only_active: options.only_active = False,
    tables: Annotated[
        Optional[List[StatsTable]],
        Query(
            description=(
                "Tables to count, all of them by default. Counting fewer tables is "
                "faster, especially without the largest ones, `server_prices` and "
                "`benchmark_scores`."
            )
        ),
    ] = None,
    db: Session = Depends(get_db),
) -> dict:
    """Return counts of records in each table, optionally filtered by vendor and status.

    Only the requested tables are counted and returned, e.g. `tables=servers`
    returns `total_servers` only.
    """

    def _count(table):
        """Execute count query with optional vendor and status filters."""
        query = select(func.count()).select_from(table)
        query = query.where(not_archived(table.status))
        if vendor:
            query = query.where(table.vendor_id.in_(vendor))
        if only_active:
            query = query.where(table.status == Status.ACTIVE)
        return db.exec(query).one()

    return {
        f"total_{name}": _count(table)
        for name, table in STATS_TABLES.items()
        if not tables or name in tables
    }


# the /debug response only changes with the data, so it's built once per data version
_debug_info_cache: dict[DataVersion, bytes] = {}


@router.get("/debug", response_model=DebugInfoResponse)
def get_debug_info(db: Session = Depends(get_db)) -> Response:
    """Return debug information about the availability of benchmark scores for servers.

    Returns vendor-level statistics (active priced servers split into evaluated vs
    missing), per-server details, and a list of all benchmark families.
    """
    data_version = request_version.get() or session.version
    content = _debug_info_cache.get(data_version)
    if content is None:
        debug_info = DebugInfoResponse.model_validate(_build_debug_info(db))
        content = debug_info.model_dump_json().encode()
        # keep only the latest version, older ones are no longer served
        _debug_info_cache.clear()
        _debug_info_cache[data_version] = content
    return Response(content=content, media_type="application/json")


def _build_debug_info(db: Session) -> dict:
    # only the needed columns, as loading full Server objects is slow
    servers_query = (
        select(
            Server.vendor_id,
            Server.server_id,
            Server.api_reference,
            Server.status,
            Server.cpu_flags,
            ServerExtra.min_price,
        )
        .join(
            ServerExtra,
            (Server.vendor_id == ServerExtra.vendor_id)
            & (Server.server_id == ServerExtra.server_id),
            isouter=True,
        )
        .where(not_archived(Server.status))
        .order_by(Server.vendor_id, Server.server_id)
    )
    servers_data = db.exec(servers_query).all()

    servers = []
    for (
        vendor_id,
        server_id,
        api_reference,
        status,
        cpu_flags,
        min_price,
    ) in servers_data:
        servers.append(
            {
                "vendor_id": vendor_id,
                "server_id": server_id,
                "api_reference": api_reference,
                "status": status if status else None,
                "has_hw_info": bool(cpu_flags),
                "has_price": bool(min_price),
                "has_benchmarks": False,
                "benchmarks": {},
            }
        )

    # benchmark families with scores, precomputed when the database is loaded
    scores_query = select(
        ServerBenchmarkFamily.vendor_id,
        ServerBenchmarkFamily.server_id,
        ServerBenchmarkFamily.benchmark_family,
    )
    scores_data = db.exec(scores_query).all()

    benchmark_families = set()
    servers_with_scores = {}
    for vendor_id, server_id, family in scores_data:
        benchmark_families.add(family)
        key = f"{vendor_id}:{server_id}"
        if key not in servers_with_scores:
            servers_with_scores[key] = {}
        servers_with_scores[key][family] = True
    benchmark_families = sorted(benchmark_families)

    for server in servers:
        key = f"{server['vendor_id']}:{server['server_id']}"
        server["benchmarks"] = {
            family: servers_with_scores.get(key, {}).get(family, False)
            for family in benchmark_families
        }
        server["has_benchmarks"] = any(server["benchmarks"].values())

    vendor_stats = {}
    for server in servers:
        vendor_id = server["vendor_id"]
        if vendor_id not in vendor_stats:
            vendor_stats[vendor_id] = {
                "vendor_id": vendor_id,
                "all": 0,
                "inactive": 0,
                "active": 0,
                "evaluated": 0,
                "missing": 0,
            }
        vendor_stats[vendor_id]["all"] += 1

        has_price = server["has_price"]
        is_active = server["status"] == Status.ACTIVE
        has_benchmarks = server["has_benchmarks"]

        if is_active and has_price:
            vendor_stats[vendor_id]["active"] += 1
        if is_active and has_price and has_benchmarks:
            vendor_stats[vendor_id]["evaluated"] += 1
        elif is_active and has_price and not has_benchmarks:
            vendor_stats[vendor_id]["missing"] += 1
        elif not is_active or not has_price:
            vendor_stats[vendor_id]["inactive"] += 1
        else:
            raise ValueError(f"Unexpected server category: {server}")
    vendors = sorted(vendor_stats.values(), key=lambda x: x["vendor_id"])

    return {
        "vendors": vendors,
        "servers": servers,
        "benchmark_families": benchmark_families,
    }


NUM_HISTOGRAM_BINS = 20

# per-benchmark aggregates (count, count_servers, min, max) for ACTIVE non-null scores.
_AGGREGATE_SCORES_SQL = text("""
    SELECT
        benchmark_id,
        count(*) AS cnt,
        count(DISTINCT vendor_id || ':' || resource_id) AS cnt_servers,
        min(score) AS min_s,
        max(score) AS max_s
    FROM benchmark_score
    WHERE status = :status AND score IS NOT NULL AND resource_type = :resource_type
    GROUP BY benchmark_id
""").bindparams(status=Status.ACTIVE.name, resource_type=ResourceType.SERVER.name)

# histogram bin counts per benchmark using a CTE for min/max, then bin index in SQL.
# note that bin min/max ranges are NOT returned, only the bin index and count
_HISTOGRAM_BINS_SQL = text("""
    WITH bounds AS (
        SELECT
            benchmark_id,
            min(score) AS lo,
            max(score) AS hi
        FROM benchmark_score
        WHERE status = :status AND score IS NOT NULL AND resource_type = :resource_type
        GROUP BY benchmark_id
    )
    SELECT
        s.benchmark_id,
        CASE
            WHEN b.hi = b.lo THEN 0
            WHEN (s.score - b.lo) * 1.0 / (b.hi - b.lo) * :num_bins >= :num_bins THEN :max_bin
            WHEN (s.score - b.lo) * 1.0 / (b.hi - b.lo) * :num_bins < 0 THEN 0
            ELSE CAST((s.score - b.lo) * 1.0 / (b.hi - b.lo) * :num_bins AS INTEGER)
        END AS bin,
        count(*) AS cnt
    FROM benchmark_score s
    JOIN bounds b ON s.benchmark_id = b.benchmark_id
    WHERE s.status = :status AND s.score IS NOT NULL AND s.resource_type = :resource_type
    GROUP BY s.benchmark_id, bin
    ORDER BY s.benchmark_id, bin
""").bindparams(
    status=Status.ACTIVE.name,
    resource_type=ResourceType.SERVER.name,
    num_bins=NUM_HISTOGRAM_BINS,
    max_bin=NUM_HISTOGRAM_BINS - 1,
)

_BENCHMARK_CONFIG_VALUES_SQL = text("""
    SELECT DISTINCT
        bs.benchmark_id AS benchmark_id,
        je.key AS config_key,
        je.value AS config_value
    FROM benchmark_score bs, json_each(bs.config) je
    WHERE bs.status = :status AND bs.score IS NOT NULL AND bs.config IS NOT NULL
      AND je.value IS NOT NULL AND bs.resource_type = :resource_type
    ORDER BY bs.benchmark_id, je.key
""").bindparams(status=Status.ACTIVE.name, resource_type=ResourceType.SERVER.name)


@router.get(
    "/benchmark_score_stats", dependencies=[Depends(heavy_job_dep)], deprecated=True
)
def get_benchmark_score_stats(
    db: Session = Depends(get_db),
) -> List[BenchmarkScoreStatsItem]:
    """Return aggregate stats and score distribution histograms for each benchmark.

    For every benchmark in the Benchmark table, returns:
    - Basic benchmark metadata (name, framework, unit, etc.)
    - Count of active, non-null score records
    - Count of distinct (vendor_id, server_id) pairs
    - A 20-bin histogram of the score distribution (breakpoints + per-bucket counts)

    Aggregation and histogram binning are done in SQL to avoid transferring
    millions of BenchmarkScore rows.
    Due to the complexity of the query, not using sqlalchemy markup.

    Deprecated: this endpoint is getting slower as the data grows and will be removed.
    """

    benchmarks = db.exec(
        select(Benchmark)
        .where(not_archived(Benchmark.status))
        .order_by(Benchmark.benchmark_id)
    ).all()

    agg_rows = db.exec(_AGGREGATE_SCORES_SQL).all()
    agg_by_benchmark = {row[0]: row for row in agg_rows}

    bin_rows = db.exec(_HISTOGRAM_BINS_SQL).all()
    bins_by_benchmark: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for row in bin_rows:
        bins_by_benchmark[row[0]].append((row[1], row[2]))

    config_rows = db.exec(_BENCHMARK_CONFIG_VALUES_SQL).all()
    config_values: dict[str, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for benchmark_id, config_key, config_value in config_rows:
        config_values[benchmark_id][config_key].add(config_value)

    def _sorted_examples(values: set) -> list:
        def _key(v):
            if isinstance(v, (int, float)):
                return (0, float(v))
            # JSON values can come as strings; try numeric sorting if possible
            if isinstance(v, str):
                try:
                    return (0, float(v))
                except ValueError:
                    return (2, v)
            return (3, str(v))

        return sorted(values, key=_key)

    result = []
    for benchmark in benchmarks:
        bid = benchmark.benchmark_id
        agg = agg_by_benchmark.get(bid)
        count = agg[1] if agg else 0
        count_servers = agg[2] if agg else 0

        # merge Benchmark.config_fields with observed example values from BenchmarkScore.config
        configs: dict = {}
        config_fields = (
            benchmark.config_fields if isinstance(benchmark.config_fields, dict) else {}
        )
        for config_key, description in config_fields.items():
            configs[config_key] = {
                "description": description,
                "examples": _sorted_examples(
                    config_values.get(bid, {}).get(config_key, set())
                ),
            }

        histogram = None
        if agg and count > 0:
            min_val = agg[3]
            max_val = agg[4]
            # recompute bin min/max for histogram as not passed from SQL
            if min_val == max_val:
                half = abs(min_val) * 0.05 if min_val != 0 else 1.0
                min_val = min_val - half
                max_val = max_val + half
            step = (max_val - min_val) / NUM_HISTOGRAM_BINS
            breakpoints = [min_val + i * step for i in range(NUM_HISTOGRAM_BINS + 1)]
            counts = [0] * NUM_HISTOGRAM_BINS
            for bin_idx, cnt in bins_by_benchmark.get(bid, []):
                if 0 <= bin_idx < NUM_HISTOGRAM_BINS:
                    counts[bin_idx] = cnt
            histogram = BenchmarkHistogram(breakpoints=breakpoints, counts=counts)

        result.append(
            BenchmarkScoreStatsItem(
                benchmark_id=bid,
                name=benchmark.name,
                description=benchmark.description,
                framework=benchmark.framework,
                measurement=benchmark.measurement,
                unit=benchmark.unit,
                higher_is_better=benchmark.higher_is_better,
                status=(
                    benchmark.status.name
                    if hasattr(benchmark.status, "name")
                    else benchmark.status
                ),
                configs=configs,
                count=count,
                count_servers=count_servers,
                histogram=histogram,
            )
        )

    return result
