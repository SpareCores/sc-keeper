from contextlib import asynccontextmanager, suppress
from importlib.metadata import version
from importlib.resources import files
from inspect import signature
from os import environ
from typing import List

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html
from fastapi.responses import PlainTextResponse
from sc_crawler.table_fields import (
    AcceleratorType,
    ResourceType,
    Status,
    TrafficDirection,
)
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    ComplianceFramework,
    Country,
    Database,
    DatabasePrice,
    DatabaseStorage,
    DatabaseStoragePrice,
    Region,
    Server,
    ServerDescription,
    ServerPrice,
    Storage,
    StoragePrice,
    TrafficPrice,
    Vendor,
    VendorComplianceLink,
    Zone,
)
from sqlalchemy.orm import aliased, contains_eager, selectinload
from sqlmodel import Session, String, case, exists, func, or_, select
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import parameters as options
from . import routers
from .auth import AuthGuardMiddleware, AuthMiddleware
from .cache import CacheHeaderMiddleware
from .crawler_extend import calculate_tiered_price
from .currency import currency_converter
from .data_version import (
    DATA_HASH_HEADER,
    DATA_PUBLISHED_AT_HEADER,
    DataVersionMiddleware,
)
from .database import get_db, request_version, session
from .helpers import (
    _MONTHLY_PRICE_NDIGITS,
    _PRICE_NDIGITS,
    add_extra_to_price,
    get_sort_key_for_benchmark_configs,
    mapped_class_has_column,
    not_archived,
    status_filter,
    update_database_price_currency,
    update_server_price_currency,
    vendor_region_filter,
)
from .limits import heavy_job_dep
from .logger import LogMiddleware
from .markdown import pages as markdown_pages
from .markdown.format import escape as markdown_escape
from .openapi_extras import add_enum_descriptions
from .queries import (
    gen_benchmark_query,
    gen_database_live_price_query,
    gen_database_storage_price_query,
    gen_live_price_query,
    gen_storage_price_query,
    gen_traffic_price_query,
)
from .rate_limit import RateLimitMiddleware, create_rate_limiter
from .references import (
    BenchmarkConfig,
    BestDatabasePriceAllocation,
    BestPriceAllocation,
    DatabasePKs,
    DatabasePriceBreakdown,
    DatabaseStoragePriceWithPKs,
    OrderDir,
    PriceBreakdown,
    RegionPKs,
    ServerPKs,
    ServerPriceWithMonthly,
    ServerPriceWithPKs,
    StoragePriceWithPKs,
    TrafficPriceWithPKsWithMonthlyTraffic,
)
from .sentry import before_send as sentry_before_send
from .validators import check_currency, check_filter_limits
from .views import Currency, DatabaseExtra, ServerExtra

if environ.get("SENTRY_DSN"):
    import sentry_sdk

    sentry_sdk.init(
        traces_sample_rate=1.0,
        profiles_sample_rate=1.0,
        before_send=sentry_before_send,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    # startup
    yield
    # shutdown: not left to atexit, which a SIGTERM skips
    session.cleanup()


# ##############################################################################
# Load examples for the API docs

db = next(get_db())
example_data = {
    "benchmark": db.exec(
        select(Benchmark).where(Benchmark.benchmark_id == "geekbench:hdr")
    ).one(),
    "country": db.exec(select(Country).limit(1)).one(),
    "compliance_framework": db.exec(select(ComplianceFramework).limit(1)).one(),
    "vendor": db.exec(select(Vendor).where(Vendor.vendor_id == "aws")).one(),
    "region": db.exec(select(Region).where(Region.vendor_id == "aws").limit(1)).one(),
    "zone": db.exec(select(Zone).where(Zone.vendor_id == "aws").limit(1)).one(),
    "server": db.exec(select(Server).where(Server.vendor_id == "aws").limit(1)).one(),
    "server_description": db.exec(
        select(ServerDescription).where(ServerDescription.vendor_id == "aws").limit(1)
    ).one(),
    "storage": db.exec(
        select(Storage).where(Storage.vendor_id == "aws").limit(1)
    ).one(),
    "prices": db.exec(
        select(ServerPrice).where(ServerPrice.vendor_id == "aws").limit(5)
    ).all(),
    "database": db.exec(
        select(Database)
        .where(Database.vendor_id == "aws")
        .where(Database.status == Status.ACTIVE)
        .limit(1)
    ).one(),
    "database_storage": db.exec(
        select(DatabaseStorage)
        .where(DatabaseStorage.vendor_id == "aws")
        .where(DatabaseStorage.status == Status.ACTIVE)
        .limit(1)
    ).one(),
    "database_prices": db.exec(
        select(DatabasePrice)
        .where(DatabasePrice.vendor_id == "aws")
        .where(DatabasePrice.status == Status.ACTIVE)
        .limit(5)
    ).all(),
    "database_storage_prices": db.exec(
        select(DatabaseStoragePrice)
        .where(DatabaseStoragePrice.vendor_id == "aws")
        .where(DatabaseStoragePrice.status == Status.ACTIVE)
        .limit(5)
    ).all(),
}
db.close()
del db

Benchmark.model_config["json_schema_extra"] = {
    "examples": [example_data["benchmark"].model_dump()]
}
Country.model_config["json_schema_extra"] = {
    "examples": [example_data["country"].model_dump()]
}
ComplianceFramework.model_config["json_schema_extra"] = {
    "examples": [example_data["compliance_framework"].model_dump()]
}
Vendor.model_config["json_schema_extra"] = {
    "examples": [example_data["vendor"].model_dump()]
}
Region.model_config["json_schema_extra"] = {
    "examples": [example_data["region"].model_dump()]
}
RegionPKs.model_config["json_schema_extra"] = {
    "examples": [
        example_data["region"].model_dump()
        | {"vendor": example_data["vendor"].model_dump()}
    ]
}
Zone.model_config["json_schema_extra"] = {
    "examples": [example_data["zone"].model_dump()]
}
Server.model_config["json_schema_extra"] = {
    "examples": [example_data["server"].model_dump()]
}
ServerDescription.model_config["json_schema_extra"] = {
    "examples": [example_data["server_description"].model_dump()]
}
ServerPKs.model_config["json_schema_extra"] = Server.model_config["json_schema_extra"]
ServerPKs.model_config["json_schema_extra"]["examples"][0]["score"] = 42
ServerPKs.model_config["json_schema_extra"]["examples"][0]["price"] = 7
ServerPKs.model_config["json_schema_extra"]["examples"][0]["min_price"] = 7
ServerPKs.model_config["json_schema_extra"]["examples"][0]["min_price_spot"] = 7
ServerPKs.model_config["json_schema_extra"]["examples"][0]["min_price_ondemand"] = 10
ServerPKs.model_config["json_schema_extra"]["examples"][0][
    "min_price_ondemand_monthly"
] = 10 * 730 * 0.9
ServerPKs.model_config["json_schema_extra"]["examples"][0]["score_per_price"] = 42 / 7

Storage.model_config["json_schema_extra"] = {
    "examples": [example_data["storage"].model_dump()]
}
ServerPriceWithMonthly.model_config["json_schema_extra"] = {
    "examples": [example_data["prices"][0].model_dump() | {"price_monthly": 42}]
}
ServerPriceWithPKs.model_config["json_schema_extra"] = {
    "examples": [
        example_data["prices"][0].model_dump()
        | {
            "price_monthly": 42,
            "vendor": example_data["vendor"].model_dump(),
            "region": example_data["region"].model_dump()
            | {"country": example_data["country"].model_dump()},
            "zone": example_data["zone"].model_dump(),
            "server": ServerPKs.model_config["json_schema_extra"]["examples"][0],
        }
    ]
}

Database.model_config["json_schema_extra"] = {
    "examples": [example_data["database"].model_dump()]
}
DatabasePKs.model_config["json_schema_extra"] = {
    "examples": [
        example_data["database"].model_dump()
        | {
            "price": 0.5,
            "min_price": 0.5,
            "min_price_ondemand": 0.5,
            "min_price_ondemand_monthly": 0.5 * 730,
            "vendor": example_data["vendor"].model_dump(),
            "price_breakdown": {
                "compute_min_price": 0.5,
                "compute_min_price_ondemand": 0.5,
                "compute_min_price_ondemand_monthly": 0.5 * 730,
                "extra_storage_hourly": 0.0,
                "extra_storage_monthly": 0.0,
            },
        }
    ]
}
DatabaseStorage.model_config["json_schema_extra"] = {
    "examples": [example_data["database_storage"].model_dump()]
}
DatabasePrice.model_config["json_schema_extra"] = {
    "examples": [example_data["database_prices"][0].model_dump()]
}
DatabaseStoragePriceWithPKs.model_config["json_schema_extra"] = {
    "examples": [
        example_data["database_storage_prices"][0].model_dump()
        | {
            "vendor": example_data["vendor"].model_dump(),
            "region": example_data["region"].model_dump()
            | {"country": example_data["country"].model_dump()},
            "database_storage": example_data["database_storage"].model_dump(),
        }
    ]
}

# ##############################################################################
# API metadata

app = FastAPI(
    title="Spare Cores Navigator API",
    description=files("sc_keeper").joinpath("api_description.md").read_text(),
    version=version("sparecores-keeper"),
    terms_of_service="https://sparecores.com/legal/terms-of-service",
    contact={
        "name": "Spare Cores Team",
        "email": "social@sparecores.com",
    },
    lifespan=lifespan,
    # disable auto-redirect relying on the Host header, since it might be rewritten (e.g. CloudFront fallback)
    redirect_slashes=False,
)


_generate_openapi = app.openapi


def openapi() -> dict:
    """The generated OpenAPI spec with the descriptions of the enum values."""
    if app.openapi_schema is None:
        # FastAPI caches the generated spec in app.openapi_schema
        add_enum_descriptions(_generate_openapi())
    return app.openapi_schema


app.openapi = openapi


@app.get("/redoc", include_in_schema=False)
async def redoc_html():
    return get_redoc_html(
        openapi_url=app.openapi_url,
        title=app.title + " - ReDoc",
        redoc_js_url="https://cdn.jsdelivr.net/npm/redoc@2.5.2/bundles/redoc.standalone.js",
    )


# ##############################################################################
# Middlewares:
# - last added runs first on the request
# - then last added runs last on the response

# auth guard: return 401 early (but after logging and rate-limiting) if token was provided but validation failed
app.add_middleware(AuthGuardMiddleware)

# optional rate limiting: need to run before AuthGuardMiddleware to apply penalty on 401 responses
rate_limiter = create_rate_limiter()
if rate_limiter:
    app.add_middleware(RateLimitMiddleware, default_limiter=rate_limiter)

# GZipMiddleware was removed as compression is handled by CloudFront (compress=True)
# as origin gzip would create separate Accept-Encoding cache variants that can diverge.

# CORS: allows all origins; Sentry headers + Authorization header required for the Angular app;
# needs to wrap AuthGuardMiddleware and RateLimitMiddleware so that early responses (401, 429)
# also get the CORS headers, otherwise the browser would not let the frontend read them
# (e.g. Retry-After); and runs after LogMiddleware so that preflight requests are logged,
# but answered before rate-limiting (no credits charged)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_headers=["Authorization", "sentry-trace", "baggage", "x-application-id"],
    expose_headers=[
        "X-Total-Count",
        "Retry-After",
        "X-RateLimit-Limit",
        "X-RateLimit-Cost",
        "X-RateLimit-Remaining",
        "X-RateLimit-Window",
        "RateLimit-Policy",
        "RateLimit",
        DATA_HASH_HEADER,
        DATA_PUBLISHED_AT_HEADER,
    ],
)

# response handler: set cache control header; needs to wrap CORSMiddleware, RateLimitMiddleware
# and AuthGuardMiddleware so that early responses (preflight, 401, 429) also get the header
app.add_middleware(CacheHeaderMiddleware)

# logging: need to run ASAP for the request (after auth),
# and as late as possible for the response (to log e.g. rate-limit params and results)
app.add_middleware(LogMiddleware)

# extract user early from access token (if provided) and before logging and rate limiting
app.add_middleware(AuthMiddleware)

# data version headers: outermost, so that every response gets them, including early
# responses of the other middlewares (preflight, 401, 429), and the version is captured
# before any query runs
app.add_middleware(DataVersionMiddleware)

# ##############################################################################
# API endpoints


app.include_router(routers.administrative.router, tags=["Administrative Endpoints"])
app.include_router(routers.tables.router, prefix="/table", tags=["Table Dumps"])
app.include_router(routers.table_metadata.router)
app.include_router(routers.snapshot.listing_router, tags=["Table Snapshots"])
app.include_router(
    routers.snapshot.router, prefix="/snapshot", tags=["Table Snapshots"]
)
app.include_router(routers.server.router, tags=["Server Details"])
app.include_router(routers.database.router, tags=["Database Details"])
app.include_router(routers.ai.router, prefix="/ai", tags=["AI Helpers"])


@app.exception_handler(StarletteHTTPException)
async def markdown_http_exception_handler(
    request: Request, exc: StarletteHTTPException
):
    """Errors of the text pages as plain text, the others as JSON."""
    if request.url.path.startswith("/text/"):
        return PlainTextResponse(
            str(exc.detail), status_code=exc.status_code, headers=exc.headers
        )
    return await http_exception_handler(request, exc)


@app.exception_handler(RequestValidationError)
async def markdown_validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    """Invalid parameters of the text pages as plain text, the others as JSON."""
    if request.url.path.startswith("/text/"):
        # without duplicates, as some parameters are used by more than one dependency
        errors = dict.fromkeys(
            f"{'.'.join(str(x) for x in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        return PlainTextResponse("\n".join(errors), status_code=422)
    return await request_validation_exception_handler(request, exc)


app.include_router(
    routers.inspector.router, prefix="/inspector", tags=["Inspector (internal)"]
)


@app.get("/regions", tags=["Query Resources"])
def search_regions(
    vendor: options.vendor = None,
    db: Session = Depends(get_db),
) -> List[RegionPKs]:
    """Regions of the vendors, with their location and vendor details.

    Archived regions are excluded. Filter by `vendor` to list the regions of
    specific vendors. Returns all matching regions in a single response, without
    pagination. Use the returned IDs in the `regions` or `vendor_regions` filters
    of the other search endpoints.
    """
    query = (
        select(Region)
        .options(selectinload(Region.vendor))
        .where(not_archived(Region.status))
    )
    if vendor:
        query = query.where(Region.vendor_id.in_(vendor))
    return db.exec(query).all()


@app.get("/servers", tags=["Query Resources"])
def search_servers(
    request: Request,
    response: Response,
    partial_name_or_id: options.partial_name_or_id = None,
    vcpus_min: options.vcpus_min = 1,
    vcpus_max: options.vcpus_max = None,
    architecture: options.architecture = None,
    cpu_manufacturer: options.cpu_manufacturer = None,
    cpu_family: options.cpu_family = None,
    cpu_allocation: options.cpu_allocation = None,
    cpu_speed_min: options.cpu_speed_min = None,
    cpu_l1d_cache_min: options.cpu_l1d_cache_min = None,
    cpu_l1d_cache_total_min: options.cpu_l1d_cache_total_min = None,
    cpu_l1i_cache_min: options.cpu_l1i_cache_min = None,
    cpu_l1i_cache_total_min: options.cpu_l1i_cache_total_min = None,
    cpu_l2_cache_min: options.cpu_l2_cache_min = None,
    cpu_l2_cache_total_min: options.cpu_l2_cache_total_min = None,
    cpu_l3_cache_min: options.cpu_l3_cache_min = None,
    cpu_l3_cache_total_min: options.cpu_l3_cache_total_min = None,
    hw_virt: options.hw_virt = None,
    cpu_hyperthreading: options.cpu_hyperthreading = None,
    cpu_flags: options.cpu_flags = None,
    benchmark_score_stressng_cpu_min: options.benchmark_score_stressng_cpu_min = None,
    benchmark_score_per_price_stressng_cpu_min: options.benchmark_score_per_price_stressng_cpu_min = None,
    benchmark_id: options.benchmark_id = None,
    benchmark_config: options.benchmark_config = None,
    benchmark_score_min: options.benchmark_score_min = None,
    benchmark_score_max: options.benchmark_score_max = None,
    benchmark_score_per_price_min: options.benchmark_score_per_price_min = None,
    benchmark_score_per_vcpu_min: options.benchmark_score_per_vcpu_min = None,
    memory_min: options.memory_min = None,
    memory_max: options.memory_max = None,
    memory_per_vcpu_min: options.memory_per_vcpu_min = None,
    memory_per_vcpu_max: options.memory_per_vcpu_max = None,
    network_speed_baseline_min: options.network_speed_baseline_min = None,
    network_speed_max_min: options.network_speed_max_min = None,
    only_active: options.only_active = None,
    only_orderable: options.only_orderable = True,
    status: options.status = None,
    categories: options.server_categories = None,
    vendor: options.vendor = None,
    compliance_framework: options.compliance_framework = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    countries: options.countries = None,
    storage_size: options.storage_size = None,
    storage_type: options.storage_type = None,
    storage_count_min: options.storage_count_min = None,
    network_storage_speed_baseline_min: options.network_storage_speed_baseline_min = None,
    network_storage_speed_max_min: options.network_storage_speed_max_min = None,
    monthly_inbound_traffic: options.monthly_inbound_traffic = 0,
    monthly_outbound_traffic: options.monthly_outbound_traffic = 0,
    extra_storage_size: options.extra_storage_size = 0,
    extra_storage_type: options.extra_storage_type = None,
    gpu_min: options.gpu_min = None,
    gpu_max: options.gpu_max = None,
    gpu_memory_min: options.gpu_memory_min = None,
    gpu_memory_total: options.gpu_memory_total = None,
    gpu_manufacturer: options.gpu_manufacturer = None,
    gpu_family: options.gpu_family = None,
    gpu_model: options.gpu_model = None,
    asic_min: options.asic_min = None,
    asic_max: options.asic_max = None,
    asic_memory_min: options.asic_memory_min = None,
    asic_memory_total: options.asic_memory_total = None,
    asic_manufacturer: options.asic_manufacturer = None,
    asic_family: options.asic_family = None,
    asic_model: options.asic_model = None,
    accelerator_type: options.accelerator_type = None,
    accelerator_min: options.accelerator_min = None,
    accelerator_max: options.accelerator_max = None,
    accelerator_memory_min: options.accelerator_memory_min = None,
    accelerator_memory_total: options.accelerator_memory_total = None,
    price_max: options.best_price_max = None,
    currency: options.currency = "USD",
    best_price_allocation: options.best_price_allocation = BestPriceAllocation.ANY,
    limit: options.limit = 25,
    page: options.page = None,
    order_by: options.order_by = "min_price",
    order_dir: options.order_dir = OrderDir.ASC,
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[ServerPKs]:
    """Server types matching the filters, with their best price and benchmark scores.

    Returns one item per server type, with its lowest price (`min_price`) found
    across the selected regions, along with the spot and on-demand minimums and
    a `price_breakdown`. The best price can include the cost of
    `monthly_inbound_traffic`, `monthly_outbound_traffic` and
    `extra_storage_size`, and `best_price_allocation` selects spot, on-demand or
    any allocation. Prices are converted to the requested `currency` (USD by
    default).

    Key filters: `vcpus_min` (1 by default), `memory_min`, `architecture`,
    `gpu_min` and other accelerator filters, `vendor`, `regions`,
    `vendor_regions`, `countries`, `compliance_framework`, and `price_max`.
    Only orderable servers are returned by default (`only_orderable`); set it to
    false to filter for other statuses via `status`. To filter or sort by a
    specific benchmark, set `benchmark_id` (and optionally
    `benchmark_config`, see `/benchmark_configs`) together with
    `benchmark_score_min` or `order_by=selected_benchmark_score`.

    Results are ordered by `min_price` ascending by default. Returns 25 results
    by default: use `limit` and `page` to paginate, and
    `add_total_count_header=true` to get the number of all matching servers in
    the `X-Total-Count` response header.

    For the prices of a single server type in each region and zone, use
    `/server/{vendor}/{server}/prices`.
    """
    check_filter_limits(request, countries, regions, vendor_regions)

    check_currency(currency)

    # compliance frameworks are defined at the vendor level,
    # let's filter for vendors instead of exploding the servers table
    if compliance_framework:
        if not vendor:
            vendor = db.exec(select(Vendor.vendor_id)).all()
        query = select(VendorComplianceLink.vendor_id).where(
            VendorComplianceLink.compliance_framework_id.in_(compliance_framework)
        )
        compliant_vendors = db.exec(query).all()
        vendor = list(set(vendor or []) & set(compliant_vendors))

    # keep track of filter conditions
    conditions = set()

    # extra lookups
    benchmark_query = gen_benchmark_query(benchmark_id, benchmark_config)
    benchmark_filtered = (
        benchmark_score_min is not None
        or benchmark_score_max is not None
        or benchmark_score_per_price_min is not None
        or benchmark_score_per_vcpu_min is not None
    )
    if benchmark_filtered and not benchmark_id:
        raise HTTPException(
            status_code=400,
            detail="benchmark_id is required when filtering by benchmark_score, benchmark_score_per_price or benchmark_score_per_vcpu",
        )
    if (
        order_by in ["selected_benchmark_score", "selected_benchmark_score_per_price"]
    ) and not benchmark_id:
        raise HTTPException(
            status_code=400,
            detail="benchmark_id is required when ordering by benchmark_score or benchmark_score_per_price",
        )

    live_price_query = gen_live_price_query(countries, regions, vendor_regions)
    inbound_traffic_query = (
        gen_traffic_price_query(
            TrafficDirection.IN,
            monthly_inbound_traffic,
            countries,
            regions,
            vendor_regions,
        )
        if monthly_inbound_traffic
        else None
    )
    outbound_traffic_query = (
        gen_traffic_price_query(
            TrafficDirection.OUT,
            monthly_outbound_traffic,
            countries,
            regions,
            vendor_regions,
        )
        if monthly_outbound_traffic
        else None
    )
    storage_query = (
        gen_storage_price_query(
            extra_storage_size, extra_storage_type, countries, regions, vendor_regions
        )
        if extra_storage_size
        else None
    )

    if live_price_query is None:
        best_price_ref = ServerExtra.min_price
        if best_price_allocation == BestPriceAllocation.SPOT_ONLY:
            best_price_ref = ServerExtra.min_price_spot
        if best_price_allocation == BestPriceAllocation.ONDEMAND_ONLY:
            best_price_ref = ServerExtra.min_price_ondemand
        if best_price_allocation == BestPriceAllocation.MONTHLY:
            best_price_ref = ServerExtra.min_price_ondemand_monthly
    else:
        best_price_ref = live_price_query.c.min_price
        if best_price_allocation == BestPriceAllocation.SPOT_ONLY:
            best_price_ref = live_price_query.c.min_price_spot
        if best_price_allocation == BestPriceAllocation.ONDEMAND_ONLY:
            best_price_ref = live_price_query.c.min_price_ondemand
        if best_price_allocation == BestPriceAllocation.MONTHLY:
            best_price_ref = live_price_query.c.min_price_ondemand_monthly

    extra_monthly_sql = None
    if inbound_traffic_query is not None:
        extra_monthly_sql = func.coalesce(
            inbound_traffic_query.c.total_traffic_price, 0.0
        )
    if outbound_traffic_query is not None:
        t = func.coalesce(outbound_traffic_query.c.total_traffic_price, 0.0)
        extra_monthly_sql = (
            extra_monthly_sql + t if extra_monthly_sql is not None else t
        )
    if storage_query is not None:
        s = func.coalesce(storage_query.c.total_storage_price, 0.0)
        extra_monthly_sql = (
            extra_monthly_sql + s if extra_monthly_sql is not None else s
        )
    if extra_monthly_sql is not None:
        if best_price_allocation == BestPriceAllocation.MONTHLY:
            best_price_ref = best_price_ref + extra_monthly_sql
        else:
            best_price_ref = best_price_ref + extra_monthly_sql / 730

    if partial_name_or_id:
        ilike = "%" + partial_name_or_id + "%"
        conditions.add(
            or_(
                Server.server_id.ilike(ilike),
                Server.name.ilike(ilike),
                Server.api_reference.ilike(ilike),
                Server.display_name.ilike(ilike),
            )
        )

    if vcpus_min:
        conditions.add(Server.vcpus >= vcpus_min)
    if vcpus_max:
        conditions.add(Server.vcpus <= vcpus_max)
    if architecture:
        conditions.add(Server.cpu_architecture.in_(architecture))
    if cpu_manufacturer:
        conditions.add(Server.cpu_manufacturer.in_(cpu_manufacturer))
    if cpu_family:
        conditions.add(Server.cpu_family.in_(cpu_family))
    if cpu_allocation:
        conditions.add(Server.cpu_allocation.in_(cpu_allocation))
    if cpu_flags:
        cpu_flag = func.json_each(Server.cpu_flags).table_valued(
            "value", name="cpu_flag"
        )
        requested_flags = list(dict.fromkeys(f.value for f in cpu_flags))
        flag_count = (
            select(func.count())
            .select_from(cpu_flag)
            .where(cpu_flag.c.value.in_(requested_flags))
            .correlate(Server)
            .scalar_subquery()
        )
        conditions.add(flag_count == len(requested_flags))
    if categories:
        category = func.json_each(ServerDescription.categories).table_valued(
            "value", name="category", joins_implicitly=True
        )
        conditions.add(
            exists()
            .where(ServerDescription.vendor_id == Server.vendor_id)
            .where(ServerDescription.server_id == Server.server_id)
            .where(not_archived(ServerDescription.status))
            .where(category.c.value.in_([c.value for c in categories]))
        )
    if cpu_hyperthreading is not None:
        if cpu_hyperthreading:
            conditions.add(Server.vcpus > Server.cpu_cores)
        else:
            conditions.add(Server.vcpus == Server.cpu_cores)
    if cpu_speed_min:
        conditions.add(Server.cpu_speed >= cpu_speed_min)
    if cpu_l1d_cache_min:
        conditions.add(Server.cpu_l1d_cache >= cpu_l1d_cache_min)
    if cpu_l1d_cache_total_min:
        conditions.add(Server.cpu_l1d_cache_total >= cpu_l1d_cache_total_min)
    if cpu_l1i_cache_min:
        conditions.add(Server.cpu_l1i_cache >= cpu_l1i_cache_min)
    if cpu_l1i_cache_total_min:
        conditions.add(Server.cpu_l1i_cache_total >= cpu_l1i_cache_total_min)
    if cpu_l2_cache_min:
        conditions.add(Server.cpu_l2_cache >= cpu_l2_cache_min)
    if cpu_l2_cache_total_min:
        conditions.add(Server.cpu_l2_cache_total >= cpu_l2_cache_total_min)
    # cpu l3 cache is stored in KiB, but l3 filter is in MiB
    if cpu_l3_cache_min:
        conditions.add(Server.cpu_l3_cache >= cpu_l3_cache_min * 1024)
    if cpu_l3_cache_total_min:
        conditions.add(Server.cpu_l3_cache_total >= cpu_l3_cache_total_min * 1024)
    if hw_virt is not None:
        conditions.add(Server.hw_virt.is_(hw_virt))
    if benchmark_score_stressng_cpu_min is not None:
        conditions.add(ServerExtra.score > benchmark_score_stressng_cpu_min)
    if benchmark_score_per_price_stressng_cpu_min is not None:
        conditions.add(
            (ServerExtra.score / best_price_ref)
            > benchmark_score_per_price_stressng_cpu_min
        )
    if benchmark_score_min is not None:
        conditions.add(benchmark_query.c.benchmark_score >= benchmark_score_min)
    if benchmark_score_max is not None:
        conditions.add(benchmark_query.c.benchmark_score <= benchmark_score_max)
    if benchmark_score_per_price_min is not None:
        conditions.add(
            (benchmark_query.c.benchmark_score / best_price_ref)
            >= benchmark_score_per_price_min
        )
    if benchmark_score_per_vcpu_min is not None:
        conditions.add(
            (benchmark_query.c.benchmark_score / Server.vcpus)
            >= benchmark_score_per_vcpu_min
        )
    # memory is stored in MiB, filters are in GB
    if memory_min:
        conditions.add(Server.memory_amount >= memory_min * 1024)
    if memory_max:
        conditions.add(Server.memory_amount <= memory_max * 1024)
    if memory_per_vcpu_min:
        conditions.add(
            Server.memory_amount >= memory_per_vcpu_min * 1024 * Server.vcpus
        )
    if memory_per_vcpu_max:
        conditions.add(
            Server.memory_amount <= memory_per_vcpu_max * 1024 * Server.vcpus
        )
    if network_speed_baseline_min:
        conditions.add(Server.network_speed_baseline >= network_speed_baseline_min)
    if network_speed_max_min:
        conditions.add(Server.network_speed_max >= network_speed_max_min)
    if storage_size:
        conditions.add(Server.storage_size >= storage_size)
    if network_storage_speed_baseline_min:
        conditions.add(
            Server.network_storage_speed_baseline >= network_storage_speed_baseline_min
        )
    if network_storage_speed_max_min:
        conditions.add(
            Server.network_storage_speed_max >= network_storage_speed_max_min
        )
    # GPU filters only match GPU accelerators (e.g. not TPUs)
    if (
        gpu_min
        or gpu_memory_min
        or gpu_memory_total
        or gpu_manufacturer
        or gpu_family
        or gpu_model
    ):
        conditions.add(Server.accelerator_type == AcceleratorType.GPU)
    if gpu_min:
        conditions.add(Server.accelerator_count >= gpu_min)
    # 0 is a valid value to search for servers without GPUs,
    # and servers with non-GPU accelerators have no GPUs
    if gpu_max is not None:
        conditions.add(
            or_(
                Server.accelerator_type.is_(None),
                Server.accelerator_type != AcceleratorType.GPU,
                Server.accelerator_count <= gpu_max,
            )
        )
    if gpu_memory_min:
        conditions.add(Server.accelerator_memory_min >= gpu_memory_min * 1024)
    if gpu_memory_total:
        conditions.add(Server.accelerator_memory_total >= gpu_memory_total * 1024)
    if gpu_manufacturer:
        conditions.add(Server.accelerator_manufacturer.in_(gpu_manufacturer))
    if gpu_family:
        conditions.add(Server.accelerator_family.in_(gpu_family))
    if gpu_model:
        conditions.add(Server.accelerator_model.in_(gpu_model))
    # ASIC filters only match non-GPU accelerators (e.g. TPUs)
    if (
        asic_min
        or asic_memory_min
        or asic_memory_total
        or asic_manufacturer
        or asic_family
        or asic_model
    ):
        conditions.add(Server.accelerator_type != AcceleratorType.GPU)
    if asic_min:
        conditions.add(Server.accelerator_count >= asic_min)
    # 0 is a valid value to search for servers without ASICs,
    # and servers without accelerators or with GPUs have no ASICs
    if asic_max is not None:
        conditions.add(
            or_(
                Server.accelerator_type.is_(None),
                Server.accelerator_type == AcceleratorType.GPU,
                Server.accelerator_count <= asic_max,
            )
        )
    if asic_memory_min:
        conditions.add(Server.accelerator_memory_min >= asic_memory_min * 1024)
    if asic_memory_total:
        conditions.add(Server.accelerator_memory_total >= asic_memory_total * 1024)
    if asic_manufacturer:
        conditions.add(Server.accelerator_manufacturer.in_(asic_manufacturer))
    if asic_family:
        conditions.add(Server.accelerator_family.in_(asic_family))
    if asic_model:
        conditions.add(Server.accelerator_model.in_(asic_model))
    if accelerator_type:
        conditions.add(Server.accelerator_type.in_(accelerator_type))
    if accelerator_min:
        conditions.add(Server.accelerator_count >= accelerator_min)
    # 0 is a valid value to search for servers without accelerators
    if accelerator_max is not None:
        conditions.add(Server.accelerator_count <= accelerator_max)
    if accelerator_memory_min:
        conditions.add(Server.accelerator_memory_min >= accelerator_memory_min * 1024)
    if accelerator_memory_total:
        conditions.add(
            Server.accelerator_memory_total >= accelerator_memory_total * 1024
        )
    if storage_type:
        conditions.add(Server.storage_type.in_(storage_type))
    if storage_count_min:
        conditions.add(func.json_array_length(Server.storages) >= storage_count_min)
    if vendor:
        conditions.add(Server.vendor_id.in_(vendor))
    # best_price_ref is in USD, while price_max is in the requested currency
    if price_max is not None:
        conditions.add(
            best_price_ref <= currency_converter.convert(price_max, currency, "USD")
        )

    conditions.add(not_archived(Server.status))
    if status:
        conditions.add(Server.status.in_(status))
    server_status = status_filter(Server.status, only_active, only_orderable)
    if server_status is not None:
        conditions.add(server_status)
        conditions.add(best_price_ref.isnot(None))
    if best_price_allocation != BestPriceAllocation.ANY:
        conditions.add(best_price_ref.isnot(None))

    # hide servers without value when ordering by the related column
    if order_by == "score_per_price":
        conditions.add(ServerExtra.score.isnot(None))
        conditions.add(best_price_ref.isnot(None))
    if order_by == "min_price":
        conditions.add(best_price_ref.isnot(None))
    if order_by == "min_price_ondemand":
        if live_price_query is not None:
            conditions.add(live_price_query.c.min_price_ondemand.isnot(None))
        else:
            conditions.add(ServerExtra.min_price_ondemand.isnot(None))
    if order_by == "min_price_spot":
        if live_price_query is not None:
            conditions.add(live_price_query.c.min_price_spot.isnot(None))
        else:
            conditions.add(ServerExtra.min_price_spot.isnot(None))
    if order_by == "selected_benchmark_score":
        conditions.add(benchmark_query.c.benchmark_score.isnot(None))
    if order_by == "selected_benchmark_score_per_price":
        conditions.add(benchmark_query.c.benchmark_score.isnot(None))
        conditions.add(best_price_ref.isnot(None))

    _live_price_best_min_price_map = {
        BestPriceAllocation.ANY: "min_price",
        BestPriceAllocation.SPOT_ONLY: "min_price_spot",
        BestPriceAllocation.ONDEMAND_ONLY: "min_price_ondemand",
        BestPriceAllocation.MONTHLY: "min_price_ondemand_monthly",
    }
    _live_price_order_min_price = _live_price_best_min_price_map[best_price_allocation]
    _live_price_order_fields = {
        "min_price": "min_price",
        "min_price_spot": "min_price_spot",
        "min_price_ondemand": "min_price_ondemand",
        "min_price_ondemand_monthly": "min_price_ondemand_monthly",
        "score_per_price": _live_price_order_min_price,
        "selected_benchmark_score_per_price": _live_price_order_min_price,
    }

    # count all records to be returned in header
    if add_total_count_header:
        query = select(func.count()).select_from(Server)
        if (
            only_active
            or only_orderable
            or benchmark_score_stressng_cpu_min is not None
            or benchmark_score_per_price_stressng_cpu_min is not None
            or benchmark_score_per_price_min is not None
            or price_max is not None
            or best_price_allocation != BestPriceAllocation.ANY
            or (
                order_by
                in [
                    "score_per_price",
                    "min_price",
                    "min_price_ondemand",
                    "min_price_spot",
                    "selected_benchmark_score_per_price",
                ]
            )
        ):
            query = query.join(
                ServerExtra,
                (Server.vendor_id == ServerExtra.vendor_id)
                & (Server.server_id == ServerExtra.server_id),
                isouter=True,
            )
        if benchmark_filtered or (
            order_by
            in ["selected_benchmark_score", "selected_benchmark_score_per_price"]
        ):
            query = query.join(
                benchmark_query,
                (Server.vendor_id == benchmark_query.c.vendor_id)
                & (Server.server_id == benchmark_query.c.server_id),
                isouter=True,
            )
        if live_price_query is not None:
            query = query.join(
                live_price_query,
                (Server.vendor_id == live_price_query.c.vendor_id)
                & (Server.server_id == live_price_query.c.server_id),
                isouter=True,
            )
        if inbound_traffic_query is not None:
            query = query.join(
                inbound_traffic_query,
                Server.vendor_id == inbound_traffic_query.c.vendor_id,
            )
        if outbound_traffic_query is not None:
            query = query.join(
                outbound_traffic_query,
                Server.vendor_id == outbound_traffic_query.c.vendor_id,
            )
        if storage_query is not None:
            query = query.join(
                storage_query,
                (Server.vendor_id == storage_query.c.vendor_id)
                & (Server.server_id == storage_query.c.server_id),
            )
        for condition in conditions:
            query = query.where(condition)
        if live_price_query is not None:
            if order_by in _live_price_order_fields:
                query = query.where(
                    getattr(
                        live_price_query.c, _live_price_order_fields[order_by]
                    ).isnot(None)
                )
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    # actual query
    select_cols = [Server, ServerExtra]
    if benchmark_id:
        select_cols.append(benchmark_query.c.benchmark_score)
    if live_price_query is not None:
        select_cols.extend(
            [
                live_price_query.c.min_price,
                live_price_query.c.min_price_spot,
                live_price_query.c.min_price_ondemand,
                live_price_query.c.min_price_ondemand_monthly,
            ]
        )
    if inbound_traffic_query is not None:
        select_cols.extend(
            [
                inbound_traffic_query.c.total_traffic_price,
            ]
        )
    if outbound_traffic_query is not None:
        select_cols.extend(
            [
                outbound_traffic_query.c.total_traffic_price,
            ]
        )
    if storage_query is not None:
        select_cols.extend(
            [
                storage_query.c.total_storage_price,
            ]
        )
    query = select(*select_cols)
    query = query.join(Server.vendor)
    query = query.join(
        ServerExtra,
        (Server.vendor_id == ServerExtra.vendor_id)
        & (Server.server_id == ServerExtra.server_id),
        isouter=True,
    )
    if benchmark_id:
        query = query.join(
            benchmark_query,
            (Server.vendor_id == benchmark_query.c.vendor_id)
            & (Server.server_id == benchmark_query.c.server_id),
            isouter=True,
        )
    if live_price_query is not None:
        query = query.join(
            live_price_query,
            (Server.vendor_id == live_price_query.c.vendor_id)
            & (Server.server_id == live_price_query.c.server_id),
            isouter=True,
        )
    if inbound_traffic_query is not None:
        query = query.join(
            inbound_traffic_query,
            Server.vendor_id == inbound_traffic_query.c.vendor_id,
        )
    if outbound_traffic_query is not None:
        query = query.join(
            outbound_traffic_query,
            Server.vendor_id == outbound_traffic_query.c.vendor_id,
        )
    if storage_query is not None:
        query = query.join(
            storage_query,
            (Server.vendor_id == storage_query.c.vendor_id)
            & (Server.server_id == storage_query.c.server_id),
        )
    query = query.options(contains_eager(Server.vendor))
    for condition in conditions:
        query = query.where(condition)

    # strictly exclude servers with no price in the filtered regions/countries
    if live_price_query is not None:
        if order_by in _live_price_order_fields:
            query = query.where(
                getattr(live_price_query.c, _live_price_order_fields[order_by]).isnot(
                    None
                )
            )

    # ordering
    if order_by:
        if order_by == "selected_benchmark_score":
            order_field = benchmark_query.c.benchmark_score
        elif order_by == "selected_benchmark_score_per_price":
            order_field = benchmark_query.c.benchmark_score / best_price_ref
        elif order_by == "score_per_price":
            order_field = ServerExtra.score / best_price_ref
        elif order_by == "min_price":
            order_field = best_price_ref
        else:
            if (
                live_price_query is not None
                and order_by in _live_price_best_min_price_map.values()
            ):
                order_field = getattr(live_price_query.c, order_by)
            else:
                order_obj = [
                    o
                    for o in [Server, ServerExtra]
                    if mapped_class_has_column(o, order_by)
                ]
                if len(order_obj) == 0:
                    raise HTTPException(
                        status_code=400, detail="Unknown order_by field."
                    )
                order_field = getattr(order_obj[0], order_by)
        if OrderDir(order_dir) == OrderDir.ASC:
            query = query.order_by(order_field)
        else:
            query = query.order_by(order_field.desc())

    # pagination
    if limit > 0:
        query = query.limit(limit)
    # only apply if limit is set
    if page and limit > 0:
        query = query.offset((page - 1) * limit)
    servers = db.exec(query).all()

    # unpack score
    serverlist = []
    for server_items in servers:
        items = iter(server_items)
        server_data = next(items)
        server_extra = next(items)
        benchmark_score = next(items) if benchmark_id else None
        if live_price_query is not None:
            (
                compute_min_price,
                compute_min_price_spot,
                compute_min_price_ondemand,
                compute_min_price_ondemand_monthly,
            ) = (
                next(items),
                next(items),
                next(items),
                next(items),
            )
        else:
            compute_min_price = server_extra.min_price
            compute_min_price_spot = server_extra.min_price_spot
            compute_min_price_ondemand = server_extra.min_price_ondemand
            compute_min_price_ondemand_monthly = server_extra.min_price_ondemand_monthly
        traffic_inbound_monthly_price = (
            next(items) or 0 if inbound_traffic_query is not None else 0
        )
        traffic_outbound_monthly_price = (
            next(items) or 0 if outbound_traffic_query is not None else 0
        )
        extra_storage_monthly_price = (
            next(items) or 0 if storage_query is not None else 0
        )
        traffic_monthly_price = (
            traffic_inbound_monthly_price + traffic_outbound_monthly_price
        )
        traffic_inbound_hourly_price = traffic_inbound_monthly_price / 730
        traffic_outbound_hourly_price = traffic_outbound_monthly_price / 730
        traffic_hourly_price = traffic_monthly_price / 730
        extra_storage_hourly_price = extra_storage_monthly_price / 730
        extra_monthly_price = traffic_monthly_price + extra_storage_monthly_price
        extra_hourly_price = extra_monthly_price / 730

        server = ServerPKs.model_validate(server_data)

        with suppress(Exception):
            server.score = server_extra.score
            server.min_price_spot = add_extra_to_price(
                compute_min_price_spot, extra_hourly_price, _PRICE_NDIGITS
            )
            server.min_price_ondemand = add_extra_to_price(
                compute_min_price_ondemand, extra_hourly_price, _PRICE_NDIGITS
            )
            server.min_price_ondemand_monthly = add_extra_to_price(
                compute_min_price_ondemand_monthly,
                extra_monthly_price,
                _MONTHLY_PRICE_NDIGITS,
            )
            server.min_price = add_extra_to_price(
                compute_min_price, extra_hourly_price, _PRICE_NDIGITS
            )

            if best_price_allocation == BestPriceAllocation.SPOT_ONLY:
                server.min_price = server.min_price_spot
            if best_price_allocation == BestPriceAllocation.ONDEMAND_ONLY:
                server.min_price = server.min_price_ondemand
            if best_price_allocation == BestPriceAllocation.MONTHLY:
                server.min_price = server.min_price_ondemand_monthly
            if server_extra.score and server.min_price:
                server.score_per_price = round(
                    server_extra.score / server.min_price, _PRICE_NDIGITS
                )
            server.selected_benchmark_score = benchmark_score
            if benchmark_score and server.min_price:
                server.selected_benchmark_score_per_price = (
                    benchmark_score / server.min_price
                )
            server.price_breakdown = PriceBreakdown(
                compute_min_price=compute_min_price,
                compute_min_price_spot=compute_min_price_spot,
                compute_min_price_ondemand=compute_min_price_ondemand,
                compute_min_price_ondemand_monthly=compute_min_price_ondemand_monthly,
                traffic_inbound_hourly=round(
                    traffic_inbound_hourly_price, _PRICE_NDIGITS
                ),
                traffic_inbound_monthly=round(
                    traffic_inbound_monthly_price, _MONTHLY_PRICE_NDIGITS
                ),
                traffic_outbound_hourly=round(
                    traffic_outbound_hourly_price, _PRICE_NDIGITS
                ),
                traffic_outbound_monthly=round(
                    traffic_outbound_monthly_price, _MONTHLY_PRICE_NDIGITS
                ),
                traffic_hourly=round(traffic_hourly_price, _PRICE_NDIGITS),
                traffic_monthly=round(traffic_monthly_price, _MONTHLY_PRICE_NDIGITS),
                extra_storage_hourly=round(extra_storage_hourly_price, _PRICE_NDIGITS),
                extra_storage_monthly=round(
                    extra_storage_monthly_price, _MONTHLY_PRICE_NDIGITS
                ),
            )
        # don't convert before "per_price" calculations as those as standardized in USD
        server = update_server_price_currency(server, currency)
        server.price = server.min_price  # legacy
        serverlist.append(server)

    return serverlist


@app.get("/databases", tags=["Query Resources"])
def search_databases(
    request: Request,
    response: Response,
    partial_name_or_id: options.database_partial_name_or_id = None,
    engine_version: options.database_engine_version = None,
    vcpus_min: options.vcpus_min = 1,
    vcpus_max: options.vcpus_max = None,
    architecture: options.architecture = None,
    cpu_allocation: options.cpu_allocation = None,
    memory_min: options.memory_min = None,
    network_speed_baseline_min: options.network_speed_baseline_min = None,
    network_speed_max_min: options.network_speed_max_min = None,
    network_storage_speed_baseline_min: options.network_storage_speed_baseline_min = None,
    network_storage_speed_max_min: options.network_storage_speed_max_min = None,
    benchmark_id: options.benchmark_id = None,
    benchmark_config: options.benchmark_config = None,
    benchmark_score_min: options.database_benchmark_score_min = None,
    benchmark_score_per_price_min: options.database_benchmark_score_per_price_min = None,
    ha: options.database_ha = None,
    ha_strategy: options.database_ha_strategy = None,
    max_read_replicas_min: options.database_max_read_replicas_min = None,
    storage_extra_autosize: options.database_storage_extra_autosize = None,
    disk_encryption: options.database_disk_encryption = None,
    scheduled_backups: options.database_scheduled_backups = None,
    continuous_backups_min: options.database_continuous_backups_min = None,
    connection_pool: options.database_connection_pool = None,
    system_monitoring: options.database_system_monitoring = None,
    database_monitoring: options.database_monitoring = None,
    auto_upgrade_versions: options.database_auto_upgrade_versions = None,
    autotuning_advice: options.database_autotuning_advice = None,
    autotuning_apply: options.database_autotuning_apply = None,
    custom_config: options.database_custom_config = None,
    custom_extensions: options.database_custom_extensions = None,
    security_features: options.database_security_features = None,
    sla_min: options.database_sla_min = None,
    only_active: options.only_active = None,
    only_orderable: options.only_orderable = True,
    status: options.status = None,
    vendor: options.vendor = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    countries: options.countries = None,
    storage_size: options.database_storage_size = None,
    extra_storage_size: options.database_extra_storage_size = 0,
    currency: options.currency = "USD",
    best_price_allocation: options.best_database_price_allocation = (
        BestDatabasePriceAllocation.ANY
    ),
    limit: options.limit = 25,
    page: options.page = None,
    order_by: options.order_by = "min_price",
    order_dir: options.order_dir = OrderDir.ASC,
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[DatabasePKs]:
    """Managed database types matching the filters, with their best price and benchmark scores.

    Returns one item per database type, with its lowest price (`min_price`)
    found across the selected regions, along with the on-demand hourly and
    monthly minimums and a `price_breakdown`. The best price can include the
    cost of `extra_storage_size`, and prices are converted to the requested
    `currency` (USD by default).

    Key filters: `partial_name_or_id`, `engine_version`, `vcpus_min` (1 by
    default), `memory_min`, `ha`, the backup, monitoring and security feature
    filters, `vendor`, `regions`, `vendor_regions` and `countries`. Only
    orderable databases are returned by default (`only_orderable`); set it to
    false to filter for other statuses via `status`. To filter or sort by a
    specific benchmark, set `benchmark_id` (and optionally
    `benchmark_config`, see `/benchmark_configs`).

    Results are ordered by `min_price` ascending by default, and 25 results are
    returned by default (see `limit` and `page`).
    """
    check_filter_limits(request, countries, regions, vendor_regions)
    check_currency(currency)

    conditions = set()

    benchmark_query = (
        gen_benchmark_query(benchmark_id, benchmark_config, ResourceType.DATABASE)
        if benchmark_id
        else None
    )
    if (
        benchmark_score_min is not None or benchmark_score_per_price_min is not None
    ) and not benchmark_id:
        raise HTTPException(
            status_code=400,
            detail="benchmark_id is required when filtering by benchmark_score or benchmark_score_per_price",
        )
    if (
        order_by in ["selected_benchmark_score", "selected_benchmark_score_per_price"]
    ) and not benchmark_id:
        raise HTTPException(
            status_code=400,
            detail="benchmark_id is required when ordering by benchmark_score or benchmark_score_per_price",
        )

    live_price_query = gen_database_live_price_query(countries, regions, vendor_regions)
    storage_query = (
        gen_database_storage_price_query(
            extra_storage_size, countries, regions, vendor_regions
        )
        if extra_storage_size
        else None
    )

    best_price_ref = (
        live_price_query.c.min_price
        if live_price_query is not None
        else DatabaseExtra.min_price
    )
    if best_price_allocation == BestDatabasePriceAllocation.ONDEMAND_ONLY:
        best_price_ref = (
            live_price_query.c.min_price_ondemand
            if live_price_query is not None
            else DatabaseExtra.min_price_ondemand
        )
    if best_price_allocation == BestDatabasePriceAllocation.MONTHLY:
        best_price_ref = (
            live_price_query.c.min_price_ondemand_monthly
            if live_price_query is not None
            else DatabaseExtra.min_price_ondemand_monthly
        )
    if storage_query is not None:
        extra_storage_monthly_sql = func.coalesce(
            storage_query.c.total_storage_price, 0.0
        )
        if best_price_allocation == BestDatabasePriceAllocation.MONTHLY:
            best_price_ref = best_price_ref + extra_storage_monthly_sql
        else:
            best_price_ref = best_price_ref + extra_storage_monthly_sql / 730

    if partial_name_or_id:
        ilike = "%" + partial_name_or_id + "%"
        conditions.add(
            or_(
                Database.database_id.ilike(ilike),
                Database.name.ilike(ilike),
                Database.api_reference.ilike(ilike),
                Database.display_name.ilike(ilike),
            )
        )

    if engine_version:
        je = func.json_each(Database.engine_versions).table_valued("value")
        version_count = (
            select(func.count())
            .select_from(je)
            .where(je.c.value == engine_version)
            .correlate(Database)
            .scalar_subquery()
        )
        conditions.add(version_count >= 1)
    if vcpus_min:
        conditions.add(Database.vcpus >= vcpus_min)
    if vcpus_max:
        conditions.add(Database.vcpus <= vcpus_max)
    if architecture:
        conditions.add(Server.cpu_architecture.in_(architecture))
    if cpu_allocation:
        conditions.add(Server.cpu_allocation.in_(cpu_allocation))
    if memory_min:
        conditions.add(Database.memory_amount >= memory_min * 1024)
    if network_speed_baseline_min:
        conditions.add(Server.network_speed_baseline >= network_speed_baseline_min)
    if network_speed_max_min:
        conditions.add(Server.network_speed_max >= network_speed_max_min)
    if network_storage_speed_baseline_min:
        conditions.add(
            Server.network_storage_speed_baseline >= network_storage_speed_baseline_min
        )
    if network_storage_speed_max_min:
        conditions.add(
            Server.network_storage_speed_max >= network_storage_speed_max_min
        )
    if ha:
        jh = func.json_each(Database.ha).table_valued("value")
        ha_count = (
            select(func.count())
            .select_from(jh)
            .where(jh.c.value.in_([level.value for level in ha]))
            .correlate(Database)
            .scalar_subquery()
        )
        conditions.add(ha_count == len(ha))
    if ha_strategy:
        jhs = func.json_each(Database.ha_strategy).table_valued("value")
        strategy_count = (
            select(func.count())
            .select_from(jhs)
            .where(jhs.c.value.in_([s.value for s in ha_strategy]))
            .correlate(Database)
            .scalar_subquery()
        )
        conditions.add(strategy_count == len(ha_strategy))
    if max_read_replicas_min is not None:
        conditions.add(Database.max_read_replicas >= max_read_replicas_min)
    if storage_extra_autosize is not None:
        conditions.add(Database.storage_extra_autosize.is_(storage_extra_autosize))
    if disk_encryption is not None:
        conditions.add(Database.disk_encryption.is_(disk_encryption))
    if scheduled_backups is not None:
        conditions.add(Database.scheduled_backups.is_(scheduled_backups))
    if continuous_backups_min is not None:
        conditions.add(Database.continuous_backups >= continuous_backups_min)
    if connection_pool is not None:
        conditions.add(Database.connection_pool.is_(connection_pool))
    if system_monitoring is not None:
        conditions.add(Database.system_monitoring.is_(system_monitoring))
    if database_monitoring is not None:
        conditions.add(Database.database_monitoring.is_(database_monitoring))
    if auto_upgrade_versions is not None:
        conditions.add(Database.auto_upgrade_versions.is_(auto_upgrade_versions))
    if autotuning_advice is not None:
        conditions.add(Database.autotuning_advice.is_(autotuning_advice))
    if autotuning_apply is not None:
        conditions.add(Database.autotuning_apply.is_(autotuning_apply))
    if custom_config is not None:
        conditions.add(Database.custom_config.is_(custom_config))
    if custom_extensions is not None:
        conditions.add(Database.custom_extensions.is_(custom_extensions))
    if security_features:
        jf = func.json_each(Database.security_features).table_valued("value")
        feature_count = (
            select(func.count())
            .select_from(jf)
            .where(jf.c.value.in_([f.value for f in security_features]))
            .correlate(Database)
            .scalar_subquery()
        )
        conditions.add(feature_count == len(security_features))
    if sla_min:
        conditions.add(Database.sla >= sla_min)
    if storage_size:
        conditions.add(Database.storage_size >= storage_size)
    if vendor:
        conditions.add(Database.vendor_id.in_(vendor))
    if benchmark_score_min is not None:
        conditions.add(benchmark_query.c.benchmark_score >= benchmark_score_min)
    if benchmark_score_per_price_min is not None:
        conditions.add(
            (benchmark_query.c.benchmark_score / best_price_ref)
            >= benchmark_score_per_price_min
        )

    conditions.add(not_archived(Database.status))
    if status:
        conditions.add(Database.status.in_(status))
    database_status = status_filter(Database.status, only_active, only_orderable)
    if database_status is not None:
        conditions.add(database_status)
        conditions.add(best_price_ref.isnot(None))
    if best_price_allocation != BestDatabasePriceAllocation.ANY:
        conditions.add(best_price_ref.isnot(None))

    if order_by == "min_price":
        conditions.add(best_price_ref.isnot(None))
    if order_by == "min_price_ondemand":
        if live_price_query is not None:
            conditions.add(live_price_query.c.min_price_ondemand.isnot(None))
        else:
            conditions.add(DatabaseExtra.min_price_ondemand.isnot(None))
    if order_by == "min_price_ondemand_monthly":
        if live_price_query is not None:
            conditions.add(live_price_query.c.min_price_ondemand_monthly.isnot(None))
        else:
            conditions.add(DatabaseExtra.min_price_ondemand_monthly.isnot(None))
    if order_by == "selected_benchmark_score":
        conditions.add(benchmark_query.c.benchmark_score.isnot(None))
    if order_by == "selected_benchmark_score_per_price":
        conditions.add(benchmark_query.c.benchmark_score.isnot(None))
        conditions.add(best_price_ref.isnot(None))

    _live_price_best_min_price_map = {
        BestDatabasePriceAllocation.ANY: "min_price",
        BestDatabasePriceAllocation.ONDEMAND_ONLY: "min_price_ondemand",
        BestDatabasePriceAllocation.MONTHLY: "min_price_ondemand_monthly",
    }
    _live_price_order_min_price = _live_price_best_min_price_map[best_price_allocation]
    _live_price_order_fields = {
        "min_price": "min_price",
        "min_price_ondemand": "min_price_ondemand",
        "min_price_ondemand_monthly": "min_price_ondemand_monthly",
        "selected_benchmark_score_per_price": _live_price_order_min_price,
    }

    needs_server_join = bool(
        architecture
        or cpu_allocation
        or network_speed_baseline_min
        or network_speed_max_min
        or network_storage_speed_baseline_min
        or network_storage_speed_max_min
    )

    if add_total_count_header:
        query = select(func.count()).select_from(Database)
        if needs_server_join:
            query = query.join(
                Server,
                (Database.vendor_id == Server.vendor_id)
                & (Database.server_id == Server.server_id),
            )
        if (
            only_active
            or only_orderable
            or benchmark_score_per_price_min is not None
            or order_by
            in [
                "min_price",
                "min_price_ondemand",
                "min_price_ondemand_monthly",
                "selected_benchmark_score_per_price",
            ]
        ):
            query = query.join(
                DatabaseExtra,
                (Database.vendor_id == DatabaseExtra.vendor_id)
                & (Database.database_id == DatabaseExtra.database_id),
                isouter=True,
            )
        if (
            benchmark_score_min is not None or benchmark_score_per_price_min is not None
        ) or (
            order_by
            in ["selected_benchmark_score", "selected_benchmark_score_per_price"]
        ):
            query = query.join(
                benchmark_query,
                (Database.vendor_id == benchmark_query.c.vendor_id)
                & (Database.database_id == benchmark_query.c.database_id),
                isouter=True,
            )
        if live_price_query is not None:
            query = query.join(
                live_price_query,
                (Database.vendor_id == live_price_query.c.vendor_id)
                & (Database.database_id == live_price_query.c.database_id),
                isouter=True,
            )
        if storage_query is not None:
            query = query.join(
                storage_query,
                (Database.vendor_id == storage_query.c.vendor_id)
                & (Database.database_id == storage_query.c.database_id),
            )
        for condition in conditions:
            query = query.where(condition)
        if live_price_query is not None and order_by in _live_price_order_fields:
            query = query.where(
                getattr(live_price_query.c, _live_price_order_fields[order_by]).isnot(
                    None
                )
            )
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    select_cols = [Database, DatabaseExtra]
    if benchmark_query is not None:
        select_cols.append(benchmark_query.c.benchmark_score)
    if live_price_query is not None:
        select_cols.extend(
            [
                live_price_query.c.min_price,
                live_price_query.c.min_price_ondemand,
                live_price_query.c.min_price_ondemand_monthly,
            ]
        )
    if storage_query is not None:
        select_cols.append(storage_query.c.total_storage_price)

    query = select(*select_cols)
    query = query.join(Database.vendor)
    if needs_server_join:
        query = query.join(
            Server,
            (Database.vendor_id == Server.vendor_id)
            & (Database.server_id == Server.server_id),
        )
    query = query.join(
        DatabaseExtra,
        (Database.vendor_id == DatabaseExtra.vendor_id)
        & (Database.database_id == DatabaseExtra.database_id),
        isouter=True,
    )
    if benchmark_query is not None:
        query = query.join(
            benchmark_query,
            (Database.vendor_id == benchmark_query.c.vendor_id)
            & (Database.database_id == benchmark_query.c.database_id),
            isouter=True,
        )
    if live_price_query is not None:
        query = query.join(
            live_price_query,
            (Database.vendor_id == live_price_query.c.vendor_id)
            & (Database.database_id == live_price_query.c.database_id),
            isouter=True,
        )
    if storage_query is not None:
        query = query.join(
            storage_query,
            (Database.vendor_id == storage_query.c.vendor_id)
            & (Database.database_id == storage_query.c.database_id),
        )
    query = query.options(contains_eager(Database.vendor))
    for condition in conditions:
        query = query.where(condition)

    if live_price_query is not None and order_by in _live_price_order_fields:
        query = query.where(
            getattr(live_price_query.c, _live_price_order_fields[order_by]).isnot(None)
        )

    if order_by:
        if order_by == "min_price":
            order_field = best_price_ref
        elif order_by == "selected_benchmark_score":
            order_field = benchmark_query.c.benchmark_score
        elif order_by == "selected_benchmark_score_per_price":
            order_field = benchmark_query.c.benchmark_score / best_price_ref
        else:
            if (
                live_price_query is not None
                and order_by in _live_price_best_min_price_map.values()
            ):
                order_field = getattr(live_price_query.c, order_by)
            else:
                order_obj = [
                    o
                    for o in [Database, DatabaseExtra]
                    if mapped_class_has_column(o, order_by)
                ]
                if len(order_obj) == 0:
                    raise HTTPException(
                        status_code=400, detail="Unknown order_by field."
                    )
                order_field = getattr(order_obj[0], order_by)
        if OrderDir(order_dir) == OrderDir.ASC:
            query = query.order_by(order_field)
        else:
            query = query.order_by(order_field.desc())

    if limit > 0:
        query = query.limit(limit)
    if page and limit > 0:
        query = query.offset((page - 1) * limit)

    databases = db.exec(query).all()

    databaselist = []
    for database_items in databases:
        items = iter(database_items)
        database_data = next(items)
        database_extra = next(items)
        benchmark_score = next(items) if benchmark_query is not None else None
        if live_price_query is not None:
            (
                compute_min_price,
                compute_min_price_ondemand,
                compute_min_price_ondemand_monthly,
            ) = next(items), next(items), next(items)
        else:
            compute_min_price = database_extra and database_extra.min_price
            compute_min_price_ondemand = (
                database_extra and database_extra.min_price_ondemand
            )
            compute_min_price_ondemand_monthly = (
                database_extra and database_extra.min_price_ondemand_monthly
            )
        extra_storage_monthly_price = (
            next(items) or 0 if storage_query is not None else 0
        )
        extra_storage_hourly_price = extra_storage_monthly_price / 730

        database = DatabasePKs.model_validate(database_data)

        with suppress(Exception):
            database.min_price_ondemand = add_extra_to_price(
                compute_min_price_ondemand,
                extra_storage_hourly_price,
                _PRICE_NDIGITS,
            )
            database.min_price_ondemand_monthly = add_extra_to_price(
                compute_min_price_ondemand_monthly,
                extra_storage_monthly_price,
                _MONTHLY_PRICE_NDIGITS,
            )
            database.min_price = add_extra_to_price(
                compute_min_price,
                extra_storage_hourly_price,
                _PRICE_NDIGITS,
            )

            if best_price_allocation == BestDatabasePriceAllocation.ONDEMAND_ONLY:
                database.min_price = database.min_price_ondemand
            if best_price_allocation == BestDatabasePriceAllocation.MONTHLY:
                database.min_price = database.min_price_ondemand_monthly
            if benchmark_score is not None:
                database.selected_benchmark_score = benchmark_score
                if database.min_price:
                    database.selected_benchmark_score_per_price = (
                        benchmark_score / database.min_price
                    )
            database.price_breakdown = DatabasePriceBreakdown(
                compute_min_price=compute_min_price,
                compute_min_price_ondemand=compute_min_price_ondemand,
                compute_min_price_ondemand_monthly=compute_min_price_ondemand_monthly,
                extra_storage_hourly=round(extra_storage_hourly_price, _PRICE_NDIGITS),
                extra_storage_monthly=round(
                    extra_storage_monthly_price, _MONTHLY_PRICE_NDIGITS
                ),
            )

        database = update_database_price_currency(database, currency)
        database.price = database.min_price
        databaselist.append(database)

    return databaselist


MAX_MARKDOWN_LIST = 1000
"""The most servers or databases in a Markdown table."""


def check_markdown_list(
    limit: options.limit = 25,
    page: options.page = None,
    currency: options.currency = "USD",
) -> None:
    """Refuse a Markdown table longer than `MAX_MARKDOWN_LIST` rows, of an invalid page,
    or with prices not in USD as its headers say, before the search."""
    # 0 means no limit in the searches
    if limit < 1 or limit > MAX_MARKDOWN_LIST:
        raise HTTPException(
            status_code=422,
            detail=f"limit must be between 1 and {MAX_MARKDOWN_LIST}.",
        )
    if page is not None and page < 1:
        raise HTTPException(status_code=422, detail="page must be at least 1.")
    if currency != "USD":
        raise HTTPException(
            status_code=422, detail="Only USD is supported in the text pages."
        )


PRICE_EXTRAS = {
    "monthly_inbound_traffic": "the selected inbound traffic",
    "monthly_outbound_traffic": "the selected outbound traffic",
    "extra_storage_size": "the selected extra storage",
}
"""Parameters of the searches that add to the prices of the servers or databases."""


def _describe_search(request: Request, response: Response, search, count: int) -> str:
    """The filters, order and page of the results of a `search` function."""
    params = signature(search).parameters
    query = request.query_params

    def used(name: str):
        return query.get(name, params[name].default)

    filters = [
        f"`{name}={value.replace('`', '')}`"
        for name, value in query.multi_items()
        if name in params
        and name
        not in ("limit", "page", "order_by", "order_dir", "add_total_count_header")
    ]
    if "only_orderable" not in query:  # the only default that hides results
        filters.append("`only_orderable=true` (default)")
    limit, page = int(used("limit")), int(used("page") or 1)
    results = f"{count} on page {page}"
    # counted only when asked for, with add_total_count_header
    if total := response.headers.get("X-Total-Count"):
        results += f", {total} in total"
    if count == limit:
        results += f"; use `limit` (max. {MAX_MARKDOWN_LIST}) and `page` for more"
    order = "none"
    if used("order_by"):
        direction = OrderDir(used("order_dir")).value
        order = f"`{markdown_escape(used('order_by'))}`, {direction}"
    lines = [
        f"- Filters: {markdown_escape(', '.join(filters))}",
        f"- Order: {order}",
        f"- Results: {results}",
    ]
    extras = [
        text for name, text in PRICE_EXTRAS.items() if query.get(name, "0") != "0"
    ]
    if extras:
        lines.append(f"- Prices: include the cost of {' and '.join(extras)}")
    return "\n".join(lines)


def _list_response(
    text: str, search_response: Response
) -> routers.markdown.MarkdownResponse:
    """The Markdown of a list, with the total count header set by the search, as FastAPI
    drops the headers of the injected response when another one is returned."""
    response = routers.markdown.markdown_response(text)
    if total := search_response.headers.get("X-Total-Count"):
        response.headers["X-Total-Count"] = total
    return response


@app.get(
    "/text/servers",
    tags=["Web Pages as Text"],
    response_class=routers.markdown.MarkdownResponse,
    dependencies=[Depends(check_markdown_list), Depends(heavy_job_dep)],
)
def search_servers_markdown(
    request: Request,
    response: Response,
    best_price_allocation: options.best_price_allocation = BestPriceAllocation.ANY,
    benchmark_id: options.benchmark_id = None,
    servers: List[ServerPKs] = Depends(search_servers),
) -> routers.markdown.MarkdownResponse:
    """The servers matching the filters of `/servers`, as a Markdown table, in the
    order of the search (cheapest first by default). `limit` is at most 1000, and
    `add_total_count_header=true` adds the number of all matching servers.

    Used for the curated server lists of sparecores.com, which add their own title and
    `Link` header."""
    search = _describe_search(request, response, search_servers, len(servers))
    text = markdown_pages.server_list(
        servers, search, best_price_allocation, benchmark_id
    )
    return _list_response(text, response)


@app.get(
    "/text/databases",
    tags=["Web Pages as Text"],
    response_class=routers.markdown.MarkdownResponse,
    dependencies=[Depends(check_markdown_list), Depends(heavy_job_dep)],
)
def search_databases_markdown(
    request: Request,
    response: Response,
    benchmark_id: options.benchmark_id = None,
    extra_storage_size: options.database_extra_storage_size = 0,
    databases: List[DatabasePKs] = Depends(search_databases),
    db: Session = Depends(get_db),
) -> routers.markdown.MarkdownResponse:
    """The databases matching the filters of `/databases`, as a Markdown table, in
    the order of the search (cheapest first by default). `limit` is at most 1000, and
    `add_total_count_header=true` adds the number of all matching databases."""
    table = routers.markdown.databases_table(
        db, databases, with_vendor=True, sort=False, benchmark=benchmark_id
    )
    search = _describe_search(request, response, search_databases, len(databases))
    text = markdown_pages.database_list(table, search, bool(extra_storage_size))
    return _list_response(text, response)


# included after the search endpoints, so the tag follows "Query Resources" in the docs
app.include_router(routers.markdown.router, prefix="/text", tags=["Web Pages as Text"])


@app.get(
    "/server_prices",
    tags=["Query Resources"],
    dependencies=[Depends(heavy_job_dep)],
    deprecated=True,
)
def search_server_prices(
    response: Response,
    partial_name_or_id: options.partial_name_or_id = None,
    # although it's relatively expensive to set a dummy filter,
    # but this is needed not to mess on the frontend (slider without value)
    vcpus_min: options.vcpus_min = 1,
    vcpus_max: options.vcpus_max = None,
    architecture: options.architecture = None,
    cpu_manufacturer: options.cpu_manufacturer = None,
    cpu_family: options.cpu_family = None,
    cpu_allocation: options.cpu_allocation = None,
    hw_virt: options.hw_virt = None,
    benchmark_score_stressng_cpu_min: options.benchmark_score_stressng_cpu_min = None,
    benchmark_score_per_price_stressng_cpu_min: options.benchmark_score_per_price_stressng_cpu_min = None,
    memory_min: options.memory_min = None,
    price_max: options.price_max = None,
    only_active: options.only_active = True,
    green_energy: options.green_energy = None,
    allocation: options.allocation = None,
    vendor: options.vendor = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    compliance_framework: options.compliance_framework = None,
    storage_size: options.storage_size = None,
    storage_type: options.storage_type = None,
    countries: options.countries = None,
    gpu_min: options.gpu_min = None,
    gpu_memory_min: options.gpu_memory_min = None,
    gpu_memory_total: options.gpu_memory_total = None,
    gpu_manufacturer: options.gpu_manufacturer = None,
    gpu_family: options.gpu_family = None,
    gpu_model: options.gpu_model = None,
    limit: options.limit250 = 25,
    page: options.page = None,
    order_by: options.order_by = "price",
    order_dir: options.order_dir = OrderDir.ASC,
    currency: options.currency = "USD",
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[ServerPriceWithPKs]:
    """Prices of server types per region, zone and allocation (deprecated).

    **Deprecated:** this endpoint will be removed, so do not build new
    integrations on it. Use `/servers` to search server types with their best
    price, `/server/{vendor}/{server}/prices` for the prices of a single server
    type, and the `/table/server_prices` dump or the `/snapshot` files (API key
    required) for all prices.

    Returns one item per server type, zone and allocation (spot or on-demand)
    combination, so a single server type can have many results. Prices are
    hourly, converted to the requested `currency` (USD by default), and include
    the monthly price (`price_monthly`) where available.

    Key filters: `partial_name_or_id`, `vcpus_min` (1 by default),
    `memory_min`, `architecture`, `gpu_min`, `allocation`, `price_max`,
    `green_energy`, `vendor`, `regions`, `vendor_regions`, `countries` and
    `compliance_framework`. Only active prices are returned by default
    (`only_active`).

    Results are ordered by `price` ascending by default. Returns 25 results by
    default and at most 250 per page: use `limit` and `page` to paginate, and
    `add_total_count_header=true` to get the number of all matching prices in
    the `X-Total-Count` response header. Concurrent requests are limited, and a
    503 response is returned when the limit is reached.
    """
    check_currency(currency)

    # compliance frameworks are defined at the vendor level,
    # let's filter for vendors instead of exploding the prices table
    if compliance_framework:
        if not vendor:
            vendor = db.exec(select(Vendor.vendor_id)).all()
        query = select(VendorComplianceLink.vendor_id).where(
            VendorComplianceLink.compliance_framework_id.in_(compliance_framework)
        )
        compliant_vendors = db.exec(query).all()
        vendor = list(set(vendor or []) & set(compliant_vendors))

    # keep track of tables to be joins and filter conditions
    joins = set()
    conditions = set()

    if partial_name_or_id:
        ilike = "%" + partial_name_or_id + "%"
        joins.add(ServerPrice.server)
        conditions.add(
            or_(
                ServerPrice.server_id.ilike(ilike),
                Server.name.ilike(ilike),
                Server.api_reference.ilike(ilike),
                Server.display_name.ilike(ilike),
            )
        )

    if vcpus_min:
        joins.add(ServerPrice.server)
        conditions.add(Server.vcpus >= vcpus_min)
    if vcpus_max:
        joins.add(ServerPrice.server)
        conditions.add(Server.vcpus <= vcpus_max)
    if architecture:
        joins.add(ServerPrice.server)
        conditions.add(Server.cpu_architecture.in_(architecture))
    if cpu_manufacturer:
        joins.add(ServerPrice.server)
        conditions.add(Server.cpu_manufacturer.in_(cpu_manufacturer))
    if cpu_family:
        joins.add(ServerPrice.server)
        conditions.add(Server.cpu_family.in_(cpu_family))
    if cpu_allocation:
        joins.add(ServerPrice.server)
        conditions.add(Server.cpu_allocation.in_(cpu_allocation))
    if hw_virt is not None:
        joins.add(ServerPrice.server)
        conditions.add(Server.hw_virt.is_(hw_virt))
    if benchmark_score_stressng_cpu_min is not None:
        conditions.add(ServerExtra.score > benchmark_score_stressng_cpu_min)
    if benchmark_score_per_price_stressng_cpu_min is not None:
        # needs special handling in filtering
        pass
    if memory_min:
        joins.add(ServerPrice.server)
        conditions.add(Server.memory_amount >= memory_min * 1024)
    if storage_size:
        joins.add(ServerPrice.server)
        conditions.add(Server.storage_size >= storage_size)
    if gpu_min:
        joins.add(ServerPrice.server)
        conditions.add(Server.accelerator_count >= gpu_min)
    if gpu_memory_min:
        joins.add(ServerPrice.server)
        conditions.add(Server.accelerator_memory_min >= gpu_memory_min * 1024)
    if gpu_memory_total:
        joins.add(ServerPrice.server)
        conditions.add(Server.accelerator_memory_total >= gpu_memory_total * 1024)
    if gpu_manufacturer:
        conditions.add(Server.accelerator_manufacturer.in_(gpu_manufacturer))
    if gpu_family:
        conditions.add(Server.accelerator_family.in_(gpu_family))
    if gpu_model:
        conditions.add(Server.accelerator_model.in_(gpu_model))
    conditions.add(not_archived(ServerPrice.status))
    if only_active:
        joins.add(ServerPrice.server)
        conditions.add(Server.status == Status.ACTIVE)
    if green_energy is not None:
        joins.add(ServerPrice.region)
        conditions.add(Region.green_energy == green_energy)
    if allocation:
        conditions.add(ServerPrice.allocation == allocation)
    if storage_type:
        joins.add(ServerPrice.server)
        conditions.add(Server.storage_type.in_(storage_type))
    if vendor:
        conditions.add(ServerPrice.vendor_id.in_(vendor))
    if regions:
        conditions.add(ServerPrice.region_id.in_(regions))
    if vendor_regions:
        conditions.add(vendor_region_filter(vendor_regions, ServerPrice))
    if countries:
        joins.add(ServerPrice.region)
        conditions.add(Region.country_id.in_(countries))

    # hide servers without value when ordering by the related column
    if order_by in ["score", "score_per_price"]:
        conditions.add(ServerExtra.score.isnot(None))

    # count all records to be returned in header
    if add_total_count_header:
        query = select(func.count()).select_from(ServerPrice)
        for j in joins:
            query = query.join(j)
        if (
            benchmark_score_stressng_cpu_min is not None
            or benchmark_score_per_price_stressng_cpu_min is not None
            or order_by in ["score", "score_per_price"]
        ):
            query = query.join(
                ServerExtra,
                (Server.vendor_id == ServerExtra.vendor_id)
                & (Server.server_id == ServerExtra.server_id),
                isouter=True,
            )
        if price_max:
            query = query.join(
                Currency,
                (ServerPrice.currency == Currency.base) & (Currency.quote == currency),
            )
        for condition in conditions:
            query = query.where(condition)
        if benchmark_score_per_price_stressng_cpu_min is not None:
            query = query.where(ServerExtra.score.isnot(None)).where(
                ServerExtra.score / ServerPrice.price
                > benchmark_score_per_price_stressng_cpu_min
            )
        if price_max:
            query = query.where((ServerPrice.price * Currency.rate) <= price_max)
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    # actual query
    query = select(ServerPrice, ServerExtra)

    for j in joins:
        query = query.join(j)
    query = query.join(
        ServerExtra,
        (Server.vendor_id == ServerExtra.vendor_id)
        & (Server.server_id == ServerExtra.server_id),
        isouter=True,
    )
    if price_max:
        query = query.join(
            Currency,
            (ServerPrice.currency == Currency.base) & (Currency.quote == currency),
        )

    for condition in conditions:
        query = query.where(condition)
    if benchmark_score_per_price_stressng_cpu_min is not None:
        query = query.where(ServerExtra.score.isnot(None)).where(
            ServerExtra.score / ServerPrice.price
            > benchmark_score_per_price_stressng_cpu_min
        )
    if price_max:
        query = query.where((ServerPrice.price * Currency.rate) <= price_max)

    # ordering
    if order_by:
        # special handling for price_per_score as not being a table column
        if order_by == "score_per_price":
            if OrderDir(order_dir) == OrderDir.ASC:
                query = query.order_by(ServerExtra.score / ServerPrice.price)
            else:
                query = query.order_by(ServerExtra.score / ServerPrice.price * -1)
        else:
            order_obj = [
                o
                for o in [ServerPrice, Server, Region, ServerExtra]
                if mapped_class_has_column(o, order_by)
            ]
            if len(order_obj) == 0:
                raise HTTPException(status_code=400, detail="Unknown order_by field.")
            if len(order_obj) > 1:
                raise HTTPException(status_code=400, detail="Ambiguous order_by field.")
            order_field = getattr(order_obj[0], order_by)
            if OrderDir(order_dir) == OrderDir.ASC:
                query = query.order_by(order_field)
            else:
                query = query.order_by(order_field.desc())

    # pagination
    if limit > 0:
        query = query.limit(limit)
    # only apply if limit is set
    if page and limit > 0:
        query = query.offset((page - 1) * limit)

    # load extra objects/columns _after_ the subquery filtering
    subquery = query.subquery()
    subquery_aliased = aliased(ServerPrice, subquery.alias("filtered_server_price"))
    query = select(
        subquery_aliased,
        ServerExtra,
        case(
            (
                subquery_aliased.price.isnot(None),
                ServerExtra.score / subquery_aliased.price,
            ),
            else_=None,
        ).label("price_per_score"),
    )
    joins = [
        subquery_aliased.vendor,
        subquery_aliased.region,
        subquery_aliased.zone,
        subquery_aliased.server,
    ]
    for j in joins:
        query = query.join(j, isouter=True)
    query = query.join(
        ServerExtra,
        (subquery_aliased.vendor_id == ServerExtra.vendor_id)
        & (subquery_aliased.server_id == ServerExtra.server_id),
        isouter=True,
    )
    region_alias = Region
    query = query.join(region_alias.country)
    # avoid n+1 queries
    query = query.options(contains_eager(subquery_aliased.vendor))
    query = query.options(
        contains_eager(subquery_aliased.region).contains_eager(region_alias.country)
    )
    query = query.options(contains_eager(subquery_aliased.zone))
    query = query.options(contains_eager(subquery_aliased.server))
    # reorder again after the above joins
    if order_by:
        if order_by == "score_per_price":
            if OrderDir(order_dir) == OrderDir.ASC:
                query = query.order_by(ServerExtra.score / subquery_aliased.price)
            else:
                query = query.order_by(ServerExtra.score / subquery_aliased.price * -1)
        else:
            order_obj = [
                o
                for o in [subquery_aliased, Server, Region, ServerExtra]
                if mapped_class_has_column(o, order_by)
            ]
            if len(order_obj) == 0:
                raise HTTPException(status_code=400, detail="Unknown order_by field.")
            if len(order_obj) > 1:
                raise HTTPException(status_code=400, detail="Ambiguous order_by field.")
            order_field = getattr(order_obj[0], order_by)
            if OrderDir(order_dir) == OrderDir.ASC:
                query = query.order_by(order_field)
            else:
                query = query.order_by(order_field.desc())

    results = db.exec(query).all()

    # unpack score
    prices = []
    for result in results:
        price = ServerPriceWithPKs.model_validate(result[0])
        price.price_monthly = result[0].price_monthly
        with suppress(Exception):
            price.server.score = result[1].score
            price.server.min_price = result[1].min_price
            price.server.min_price_spot = result[1].min_price_spot
            price.server.min_price_ondemand = result[1].min_price_ondemand
            # note this is not the server's but the server price's score_per_price
            price.server.score_per_price = round(result[2], 6)
            price.server.price = price.server.min_price  # legacy
        prices.append(price)

    return [update_server_price_currency(price, currency) for price in prices]


@app.get("/storage_prices", tags=["Query Resources"])
def search_storage_prices(
    response: Response,
    vendor: options.vendor = None,
    green_energy: options.green_energy = None,
    storage_min: options.storage_size = None,
    storage_type: options.storage_type = None,
    compliance_framework: options.compliance_framework = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    countries: options.countries = None,
    limit: options.limit = 10,
    page: options.page = None,
    order_by: options.order_by = "price",
    order_dir: options.order_dir = OrderDir.ASC,
    currency: options.currency = "USD",
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[StoragePriceWithPKs]:
    """Prices of block storage types per region, with storage, vendor and region details.

    Prices are per GB per month. Key filters: `storage_min` (minimum size), `storage_type`, `green_energy`,
    `vendor`, `regions`, `vendor_regions`, `countries` and
    `compliance_framework`. Prices are converted to the requested `currency`
    (USD by default).

    Results are ordered by `price` ascending by default, and 10 results are
    returned by default (see `limit` and `page`).
    """
    # compliance frameworks are defined at the vendor level,
    # let's filter for vendors instead of exploding the storages table
    if compliance_framework:
        if not vendor:
            vendor = db.exec(select(Vendor.vendor_id)).all()
        query = select(VendorComplianceLink.vendor_id).where(
            VendorComplianceLink.compliance_framework_id.in_(compliance_framework)
        )
        compliant_vendors = db.exec(query).all()
        vendor = list(set(vendor or []) & set(compliant_vendors))

    # keep track of tables to be joins and filter conditions
    joins = set()
    conditions = set()

    # always filter for ACTIVE prices
    conditions.add(StoragePrice.status == Status.ACTIVE)

    if vendor:
        conditions.add(StoragePrice.vendor_id.in_(vendor))

    if storage_type:
        joins.add(StoragePrice.storage)
        conditions.add(Storage.storage_type.in_(storage_type))

    if storage_min:
        joins.add(StoragePrice.storage)
        conditions.add(Storage.min_size <= storage_min)
        conditions.add(Storage.max_size >= storage_min)

    if regions:
        conditions.add(StoragePrice.region_id.in_(regions))

    if vendor_regions:
        conditions.add(vendor_region_filter(vendor_regions, StoragePrice))

    if countries:
        joins.add(StoragePrice.region)
        conditions.add(Region.country_id.in_(countries))

    if green_energy is not None:
        joins.add(StoragePrice.region)
        conditions.add(Region.green_energy == green_energy)

    # count all records to be returned in header
    if add_total_count_header:
        query = select(func.count()).select_from(StoragePrice)
        for j in joins:
            query = query.join(j)
        for condition in conditions:
            query = query.where(condition)
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    region_alias = Region
    query = (
        select(StoragePrice)
        .join(StoragePrice.vendor)
        .options(contains_eager(StoragePrice.vendor))
        .join(StoragePrice.region)
        .join(region_alias.country)
        .options(
            contains_eager(StoragePrice.region).contains_eager(region_alias.country)
        )
        .join(StoragePrice.storage)
        .options(contains_eager(StoragePrice.storage))
    )
    for condition in conditions:
        query = query.where(condition)

    # ordering
    if order_by:
        order_obj = [
            o
            for o in [StoragePrice, Region, Storage]
            if mapped_class_has_column(o, order_by)
        ]
        if len(order_obj) == 0:
            raise HTTPException(status_code=400, detail="Unknown order_by field.")
        if len(order_obj) > 1:
            raise HTTPException(status_code=400, detail="Ambiguous order_by field.")
        order_field = getattr(order_obj[0], order_by)
        if OrderDir(order_dir) == OrderDir.ASC:
            query = query.order_by(order_field)
        else:
            query = query.order_by(order_field.desc())

    # pagination
    if limit > 0:
        query = query.limit(limit)
    # only apply if limit is set
    if page and limit > 0:
        query = query.offset((page - 1) * limit)

    prices = db.exec(query).all()

    # update prices to currency requested
    for price in prices:
        if currency:
            if hasattr(price, "price") and hasattr(price, "currency"):
                if price.currency != currency:
                    db.expunge(price)
                    try:
                        price.price = round(
                            currency_converter.convert(
                                price.price, price.currency, currency
                            ),
                            6,
                        )
                    except ValueError as e:
                        raise HTTPException(
                            status_code=400, detail="Invalid currency code"
                        ) from e
                    price.currency = currency

    return prices


@app.get("/database_storage_prices", tags=["Query Resources"])
def search_database_storage_prices(
    response: Response,
    vendor: options.vendor = None,
    green_energy: options.green_energy = None,
    storage_min: options.storage_size = None,
    compliance_framework: options.compliance_framework = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    countries: options.countries = None,
    limit: options.limit = 10,
    page: options.page = None,
    order_by: options.order_by = "price",
    order_dir: options.order_dir = OrderDir.ASC,
    currency: options.currency = "USD",
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[DatabaseStoragePriceWithPKs]:
    """Prices of managed database storage types per region, with storage, vendor and region details.

    Prices are per GB per month. Key filters: `storage_min` (minimum size), `green_energy`, `vendor`,
    `regions`, `vendor_regions`, `countries` and `compliance_framework`. Prices
    are converted to the requested `currency` (USD by default).

    Results are ordered by `price` ascending by default, and 10 results are
    returned by default (see `limit` and `page`).
    """
    # compliance frameworks are defined at the vendor level,
    # let's filter for vendors instead of exploding the storages table
    if compliance_framework:
        if not vendor:
            vendor = db.exec(select(Vendor.vendor_id)).all()
        query = select(VendorComplianceLink.vendor_id).where(
            VendorComplianceLink.compliance_framework_id.in_(compliance_framework)
        )
        compliant_vendors = db.exec(query).all()
        vendor = list(set(vendor or []) & set(compliant_vendors))

    # keep track of tables to be joins and filter conditions
    joins = set()
    conditions = set()

    # always filter for ACTIVE prices
    conditions.add(DatabaseStoragePrice.status == Status.ACTIVE)

    if vendor:
        conditions.add(DatabaseStoragePrice.vendor_id.in_(vendor))

    if storage_min:
        joins.add(DatabaseStoragePrice.database_storage)
        conditions.add(DatabaseStorage.min_size <= storage_min)
        conditions.add(DatabaseStorage.max_size >= storage_min)

    if regions:
        conditions.add(DatabaseStoragePrice.region_id.in_(regions))

    if vendor_regions:
        conditions.add(vendor_region_filter(vendor_regions, DatabaseStoragePrice))

    if countries:
        joins.add(DatabaseStoragePrice.region)
        conditions.add(Region.country_id.in_(countries))

    if green_energy is not None:
        joins.add(DatabaseStoragePrice.region)
        conditions.add(Region.green_energy == green_energy)

    # count all records to be returned in header
    if add_total_count_header:
        query = select(func.count()).select_from(DatabaseStoragePrice)
        for j in joins:
            query = query.join(j)
        for condition in conditions:
            query = query.where(condition)
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    region_alias = Region
    query = (
        select(DatabaseStoragePrice)
        .join(DatabaseStoragePrice.vendor)
        .options(contains_eager(DatabaseStoragePrice.vendor))
        .join(DatabaseStoragePrice.region)
        .join(region_alias.country)
        .options(
            contains_eager(DatabaseStoragePrice.region).contains_eager(
                region_alias.country
            )
        )
        .join(DatabaseStoragePrice.database_storage)
        .options(contains_eager(DatabaseStoragePrice.database_storage))
    )
    for condition in conditions:
        query = query.where(condition)

    # ordering
    if order_by:
        order_obj = [
            o
            for o in [DatabaseStoragePrice, Region, DatabaseStorage]
            if mapped_class_has_column(o, order_by)
        ]
        if len(order_obj) == 0:
            raise HTTPException(status_code=400, detail="Unknown order_by field.")
        if len(order_obj) > 1:
            raise HTTPException(status_code=400, detail="Ambiguous order_by field.")
        order_field = getattr(order_obj[0], order_by)
        if OrderDir(order_dir) == OrderDir.ASC:
            query = query.order_by(order_field)
        else:
            query = query.order_by(order_field.desc())

    # pagination
    if limit > 0:
        query = query.limit(limit)
    # only apply if limit is set
    if page and limit > 0:
        query = query.offset((page - 1) * limit)

    prices = db.exec(query).all()

    # update prices to currency requested
    for price in prices:
        if currency:
            if hasattr(price, "price") and hasattr(price, "currency"):
                if price.currency != currency:
                    db.expunge(price)
                    try:
                        price.price = round(
                            currency_converter.convert(
                                price.price, price.currency, currency
                            ),
                            6,
                        )
                    except ValueError as e:
                        raise HTTPException(
                            status_code=400, detail="Invalid currency code"
                        ) from e
                    price.currency = currency

    return prices


@app.get("/traffic_prices", tags=["Query Resources"])
def search_traffic_prices(
    response: Response,
    vendor: options.vendor = None,
    green_energy: options.green_energy = None,
    compliance_framework: options.compliance_framework = None,
    regions: options.regions = None,
    vendor_regions: options.vendor_regions = None,
    countries: options.countries = None,
    direction: options.direction = [TrafficDirection.OUT],
    monthly_traffic: options.monthly_traffic = 1,
    limit: options.limit = 10,
    page: options.page = None,
    order_by: options.order_by = "price",
    order_dir: options.order_dir = OrderDir.ASC,
    currency: options.currency = "USD",
    add_total_count_header: options.add_total_count_header = False,
    db: Session = Depends(get_db),
) -> List[TrafficPriceWithPKsWithMonthlyTraffic]:
    """Internet traffic prices per region, with the total cost of the given monthly traffic.

    Returns the (possibly tiered) per-GB prices of each region, and
    `price_monthly_traffic`, the cost of `monthly_traffic` GBs (1 by default)
    calculated from the price tiers. Filter by `direction` (outbound by
    default), `green_energy`, `vendor`, `regions`, `vendor_regions`,
    `countries` and `compliance_framework`. Prices are converted to the
    requested `currency` (USD by default).

    Results are ordered by `price` ascending by default, and 10 results are
    returned by default (see `limit` and `page`).
    """
    # compliance frameworks are defined at the vendor level,
    # let's filter for vendors instead of exploding the storages table
    if compliance_framework:
        if not vendor:
            vendor = db.exec(select(Vendor.vendor_id)).all()
        query = select(VendorComplianceLink.vendor_id).where(
            VendorComplianceLink.compliance_framework_id.in_(compliance_framework)
        )
        compliant_vendors = db.exec(query).all()
        vendor = list(set(vendor or []) & set(compliant_vendors))

    # keep track of tables to be joins and filter conditions
    joins = set()
    conditions = set()

    # always filter for ACTIVE prices
    conditions.add(TrafficPrice.status == Status.ACTIVE)

    if vendor:
        conditions.add(TrafficPrice.vendor_id.in_(vendor))

    if regions:
        conditions.add(TrafficPrice.region_id.in_(regions))

    if vendor_regions:
        conditions.add(vendor_region_filter(vendor_regions, TrafficPrice))

    if countries:
        joins.add(TrafficPrice.region)
        conditions.add(Region.country_id.in_(countries))

    if green_energy is not None:
        joins.add(TrafficPrice.region)
        conditions.add(Region.green_energy == green_energy)

    if direction:
        conditions.add(TrafficPrice.direction.in_(direction))

    # count all records to be returned in header
    if add_total_count_header:
        query = select(func.count()).select_from(TrafficPrice)
        for j in joins:
            query = query.join(j)
        for condition in conditions:
            query = query.where(condition)
        response.headers["X-Total-Count"] = str(db.exec(query).one())

    region_alias = Region
    query = (
        select(TrafficPrice)
        .join(TrafficPrice.vendor)
        .options(contains_eager(TrafficPrice.vendor))
        .join(TrafficPrice.region)
        .join(region_alias.country)
        .options(
            contains_eager(TrafficPrice.region).contains_eager(region_alias.country)
        )
    )
    for condition in conditions:
        query = query.where(condition)

    # ordering
    if order_by:
        order_obj = [
            o for o in [TrafficPrice, Region] if mapped_class_has_column(o, order_by)
        ]
        if len(order_obj) == 0:
            raise HTTPException(status_code=400, detail="Unknown order_by field.")
        if len(order_obj) > 1:
            raise HTTPException(status_code=400, detail="Ambiguous order_by field.")
        order_field = getattr(order_obj[0], order_by)
        if OrderDir(order_dir) == OrderDir.ASC:
            query = query.order_by(order_field)
        else:
            query = query.order_by(order_field.desc())

    # pagination
    if limit > 0:
        query = query.limit(limit)
    # only apply if limit is set
    if page and limit > 0:
        query = query.offset((page - 1) * limit)

    prices = db.exec(query).all()

    # update model to include the monthly traffic price field
    for i, p in enumerate(prices):
        prices[i] = TrafficPriceWithPKsWithMonthlyTraffic.model_validate(p)

    # update prices per tiers and to currency requested
    for price in prices:

        def rounder(p):
            return round(p, 6)

        def local_price(p, from_currency):
            try:
                return rounder(currency_converter.convert(p, from_currency, currency))
            except ValueError as e:
                raise HTTPException(
                    status_code=400, detail="Invalid currency code"
                ) from e

        if currency:
            if hasattr(price, "price") and hasattr(price, "currency"):
                if price.currency != currency:
                    price.price = local_price(price.price, price.currency)
                    for i, tier in enumerate(price.price_tiered):
                        price.price_tiered[i].price = local_price(
                            tier.price, price.currency
                        )
                    price.currency = currency

        monthly_price = calculate_tiered_price(
            price_tiers=price.price_tiered if price.price_tiered else [],
            usage=monthly_traffic,
            fallback_unit_price=price.price,
            round_digits=6,
        )
        price.price_monthly_traffic = monthly_price if monthly_price else 0

    return prices


# the /benchmark_configs response only changes with the data, so it's built once per
# data version: it scans all active benchmark scores
_benchmark_configs_cache: dict[tuple, list[dict]] = {}


@app.get("/benchmark_configs", tags=["Query Resources"])
def search_benchmark_configs(
    db: Session = Depends(get_db),
) -> List[BenchmarkConfig]:
    """Benchmark IDs and configs with active scores, with their category and subcategory.

    Returns all pairs of `benchmark_id` and `config` (as a JSON string) that
    have active benchmark scores, ordered by category, subcategory, benchmark
    and config. From the stress-ng benchmarks, only the `stress_ng:best*` scores
    are included. Use the returned values in the `benchmark_id` and
    `benchmark_config` parameters of `/servers` and `/databases` to filter or
    sort by a benchmark score.
    """
    data_version = (request_version.get() or session.version).cache_key
    configs = _benchmark_configs_cache.get(data_version)
    if configs is None:
        query = (
            select(
                BenchmarkScore.benchmark_id,
                Benchmark.category,
                Benchmark.subcategory,
                func.cast(BenchmarkScore.config, String),
            )
            .distinct()
            .join(Benchmark)
            .where(BenchmarkScore.status == Status.ACTIVE)
            # need only stress_ng:best* from stress-ng category
            .where(
                (Benchmark.category != "stress-ng")
                | BenchmarkScore.benchmark_id.startswith("stress_ng:best")
            )
        )
        results = db.exec(query).all()

        for i, result in enumerate(results):
            result = result._asdict()
            result["original_order"] = i
            results[i] = result

        configs = sorted(results, key=get_sort_key_for_benchmark_configs)
        # keep only the latest version, older ones are no longer served
        _benchmark_configs_cache.clear()
        _benchmark_configs_cache[data_version] = configs
    return configs
