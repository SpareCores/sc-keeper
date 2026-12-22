from dataclasses import dataclass
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from sc_crawler.table_bases import DatabaseBase
from sc_crawler.table_fields import ResourceType, Status
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    Database,
    DatabasePrice,
    DatabaseStorage,
    Region,
    Vendor,
)
from sqlmodel import Session, select

from .. import parameters as options
from ..database import get_db
from ..helpers import (
    get_database_dict,
    get_server_dict,
    get_sort_key_for_benchmark_configs,
    not_archived,
    update_database_price_currency,
    vendor_region_filter,
)
from ..validators import check_currency, check_filter_limits
from ..views import ServerExtra

router = APIRouter()


@router.get("/database/{vendor}/{database}")
def get_database_without_relations(
    database_args: options.database_args,
) -> DatabaseBase:
    """Query a single database by its vendor id and either the database id or its API reference."""
    vendor_id, database_id = database_args
    return get_database_dict(vendor_id, database_id)


@router.get("/database/{vendor}/{database}/prices")
def get_database_prices(
    request: Request,
    database_args: options.database_args,
    countries: options.countries = None,
    vendor_regions: options.vendor_regions = None,
    currency: options.currency = "USD",
    only_active: options.only_active = True,
    db: Session = Depends(get_db),
) -> List[DatabasePrice]:
    """Query the prices of a single database by its vendor id and database id.

    Only the current (active) prices by default; set `only_active` to false to also
    get the last known prices of a database that is no longer available."""
    vendor_id, database_id = database_args

    check_currency(currency)

    check_filter_limits(request, countries, vendor_regions=vendor_regions)

    query = select(DatabasePrice)
    if countries:
        query = query.join(DatabasePrice.region)
    query = query.where(DatabasePrice.vendor_id == vendor_id).where(
        DatabasePrice.database_id == database_id
    )
    if only_active:
        query = query.where(DatabasePrice.status == Status.ACTIVE)
    else:
        query = query.where(not_archived(DatabasePrice.status))
    if countries:
        query = query.where(Region.country_id.in_(countries))
    if vendor_regions:
        query = query.where(vendor_region_filter(vendor_regions, DatabasePrice))
    results = db.exec(query).all()

    prices = []
    for price in results:
        price = DatabasePrice.model_validate(price.model_dump())
        prices.append(update_database_price_currency(price, currency))

    return prices


@router.get("/database/{vendor}/{database}/benchmarks")
def get_database_benchmarks(
    database_args: options.database_args,
    db: Session = Depends(get_db),
) -> List[BenchmarkScore]:
    """Query the current benchmark scores of a single database."""
    vendor_id, database_id = database_args

    results = db.exec(
        select(BenchmarkScore, Benchmark.category, Benchmark.subcategory)
        .join(Benchmark, isouter=True)
        .where(BenchmarkScore.resource_type == ResourceType.DATABASE)
        .where(BenchmarkScore.status == Status.ACTIVE)
        .where(BenchmarkScore.vendor_id == vendor_id)
        .where(BenchmarkScore.database_id == database_id)
    ).all()

    benchmarks = []
    for i, (result, category, subcategory) in enumerate(results):
        benchmark = result.model_dump()
        # only used for sorting, not part of the response model
        benchmark["category"] = category
        benchmark["subcategory"] = subcategory
        benchmark["original_order"] = i
        benchmarks.append(benchmark)

    return sorted(benchmarks, key=get_sort_key_for_benchmark_configs)


@dataclass
class DatabaseDetails:
    """Everything shown on the page of a database, from the route functions above."""

    database: dict
    vendor: Vendor
    prices: List[DatabasePrice]
    """Prices in USD: the active ones, or the last known ones when none is active."""
    last_known_prices: bool
    benchmarks: List[dict]
    regions: dict[str, Region]
    """The regions of the vendor by ID."""
    storages: List[DatabaseStorage]
    """The compatible database storage types."""
    server: dict | None
    """The underlying server, if known."""
    server_score: float | None


def get_database_details(
    request: Request, vendor_id: str, database_id: str, db: Session
) -> DatabaseDetails:
    """Collect the data of a database page, for its Markdown copy."""
    database = get_database_dict(vendor_id, database_id)
    database_args = (vendor_id, database["database_id"])
    # the cached lookup of the names might still have a database dropped by a data update
    current = db.get(Database, database_args)
    if current is None or current.status == Status.ARCHIVED:
        raise HTTPException(status_code=404, detail="Database not found")
    prices = get_database_prices(request, database_args, only_active=False, db=db)
    active_prices = [p for p in prices if p.status == Status.ACTIVE]
    server = None
    if database.get("server_id"):
        try:
            server = get_server_dict(vendor_id, database["server_id"])
        except HTTPException:
            pass
    server_extra = (
        db.get(ServerExtra, (vendor_id, server["server_id"])) if server else None
    )
    storages = []
    if database.get("compatible_storage_ids"):
        storages = db.exec(
            select(DatabaseStorage)
            .where(DatabaseStorage.vendor_id == vendor_id)
            .where(
                DatabaseStorage.database_storage_id.in_(
                    database["compatible_storage_ids"]
                )
            )
            .where(not_archived(DatabaseStorage.status))
        ).all()
    return DatabaseDetails(
        database=database,
        vendor=db.get(Vendor, vendor_id),
        prices=active_prices or prices,
        last_known_prices=not active_prices and bool(prices),
        benchmarks=get_database_benchmarks(database_args, db=db),
        regions={
            r.region_id: r
            for r in db.exec(select(Region).where(Region.vendor_id == vendor_id))
        },
        storages=storages,
        server=server,
        server_score=server_extra.score if server_extra else None,
    )
