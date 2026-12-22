from contextlib import suppress
from dataclasses import dataclass
from typing import Annotated, List, Literal

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Path,
    Request,
)
from sc_crawler.table_bases import ServerBase
from sc_crawler.table_fields import ResourceType, Status
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    Region,
    Server,
    ServerDescription,
    ServerPrice,
    Vendor,
)
from sqlalchemy.orm import contains_eager
from sqlmodel import Session, and_, func, not_, select

from sc_keeper.views import ServerExtra

from .. import parameters as options
from ..database import get_db
from ..helpers import (
    get_server_dict,
    get_server_pks,
    get_sort_key_for_benchmark_configs,
    not_archived,
    update_server_price_currency,
    vendor_region_filter,
)
from ..markdown.faq import Faq, build_server_faqs
from ..markdown.format import region_name
from ..queries import gen_benchmark_query, gen_live_price_query
from ..references import (
    BestPriceAllocation,
    ServerFaq,
    ServerPKs,
    ServerPriceWithMonthly,
)
from ..validators import check_currency, check_filter_limits

router = APIRouter()

# other servers needed in a series to list it instead of the (broader) family
MIN_SAME_SERIES_SERVERS = 3

MAX_SAME_FAMILY_SERVERS = 25
"""The most servers listed of a family, which can have hundreds, on the page of a server;
a series is always listed in full."""


@router.get("/v2/server/{vendor}/{server}")
def get_server_without_relations(server_args: options.server_args) -> ServerBase:
    """Query a single server by its vendor id and either the server id or its API reference."""
    vendor_id, server_id = server_args
    return get_server_dict(vendor_id, server_id)


def _get_score(server: Server, db: Session) -> float | None:
    """The multi-core SCore of a server."""
    extra = db.get(ServerExtra, (server.vendor_id, server.server_id))
    return extra.score if extra else None


@router.get("/server/{vendor}/{server}/similar_servers/{by}/{num}")
def get_similar_servers(
    request: Request,
    vendor: Annotated[str, Path(description="Vendor ID.")],
    server: Annotated[str, Path(description="Server ID or API reference.")],
    by: Annotated[
        Literal[
            "family",
            "specs",
            "score",
            "score_per_price",
            "benchmark_score",
            "benchmark_score_per_price",
        ],
        Path(description="Algorithm to look for similar servers."),
    ],
    num: Annotated[
        int,
        Path(description="Number of servers to get.", le=100),
    ],
    server_region: options.server_region = None,
    countries: options.countries = None,
    vendor_regions: options.vendor_regions = None,
    best_price_allocation: options.best_price_allocation = BestPriceAllocation.ANY,
    benchmark_id: options.benchmark_id = None,
    benchmark_config: options.benchmark_config = None,
    currency: options.currency = "USD",
    db: Session = Depends(get_db),
) -> List[ServerPKs]:
    """Search similar servers to the provided one.

    The "family" method returns the servers from the same series of
    the same vendor (e.g. "t2d" or "m8g"), so the other sizes of the
    same instance type. When the series of the provided server is
    unknown or has only a few other servers, it falls back to the
    servers from the same family (e.g. "General Purpose"), which is a
    broader category. Without a known family, no servers are returned.

    The "specs" approach will prioritize the number of
    GPUs, then CPUs, lastly the amount of memory. Servers with
    equally close specs are ordered by how close their multi-core
    SCore is, the ones without a SCore last.

    The "score" method will find the servers with the closest
    performance using the multi-core SCore.

    The "score_per_price" method is similar to "score", but
    instead of using the multi-core SCore, it uses the SCore
    per price.
    """
    check_filter_limits(
        request, countries, vendor_regions=vendor_regions, benchmark_id=benchmark_id
    )

    check_currency(currency)

    serverobj = get_server_pks(vendor, server, db)

    live_price_query = gen_live_price_query(countries, vendor_regions=vendor_regions)

    benchmark_query = gen_benchmark_query(benchmark_id, benchmark_config)

    _best_min_price_map = {
        BestPriceAllocation.ANY: "min_price",
        BestPriceAllocation.SPOT_ONLY: "min_price_spot",
        BestPriceAllocation.ONDEMAND_ONLY: "min_price_ondemand",
        BestPriceAllocation.MONTHLY: "min_price_ondemand_monthly",
    }
    _best_min_price_attr = _best_min_price_map[best_price_allocation]

    select_entities = [Server, ServerExtra]
    if live_price_query is not None:
        select_entities.extend(
            [
                live_price_query.c.min_price,
                live_price_query.c.min_price_spot,
                live_price_query.c.min_price_ondemand,
                live_price_query.c.min_price_ondemand_monthly,
            ]
        )
    if benchmark_id:
        select_entities.append(benchmark_query.c.benchmark_score)

    query = select(*select_entities)

    query = query.join(Server.vendor).options(contains_eager(Server.vendor))
    query = query.join(
        ServerExtra,
        (Server.vendor_id == ServerExtra.vendor_id)
        & (Server.server_id == ServerExtra.server_id),
        isouter=True,
    )
    if live_price_query is not None:
        query = query.join(
            live_price_query,
            (Server.vendor_id == live_price_query.c.vendor_id)
            & (Server.server_id == live_price_query.c.server_id),
        )
    if benchmark_id:
        query = query.join(
            benchmark_query,
            (Server.vendor_id == benchmark_query.c.vendor_id)
            & (Server.server_id == benchmark_query.c.server_id),
            isouter=True,
        )

    query = query.where(
        not_(
            and_(
                Server.vendor_id == serverobj.vendor_id,
                Server.server_id == serverobj.server_id,
            )
        )
    ).where(Server.status == Status.ACTIVE)

    if by == "family":
        same_series = and_(
            Server.vendor_id == serverobj.vendor_id,
            Server.series == serverobj.series,
        )
        use_series = False
        if serverobj.series:
            # count the other active servers of the series that the final
            # query could return, so the region filters must apply here too
            series_count_query = (
                select(func.count())
                .select_from(Server)
                .where(same_series)
                .where(Server.status == Status.ACTIVE)
                .where(
                    not_(
                        and_(
                            Server.vendor_id == serverobj.vendor_id,
                            Server.server_id == serverobj.server_id,
                        )
                    )
                )
            )
            if live_price_query is not None:
                series_count_query = series_count_query.join(
                    live_price_query,
                    (Server.vendor_id == live_price_query.c.vendor_id)
                    & (Server.server_id == live_price_query.c.server_id),
                )
            use_series = db.exec(series_count_query).one() >= MIN_SAME_SERIES_SERVERS
        if not use_series and not serverobj.family:
            return []
        query = (
            query.where(Server.vendor_id == serverobj.vendor_id)
            .where(same_series if use_series else Server.family == serverobj.family)
            .order_by(Server.vcpus, Server.accelerator_count, Server.memory_amount)
        )

    if by == "specs":
        query = query.order_by(
            func.abs(Server.accelerator_count - serverobj.accelerator_count) * 10e6
            + func.abs(Server.vcpus - serverobj.vcpus) * 10e3
            + func.abs(Server.memory_amount - serverobj.memory_amount) / 1e03,
            ServerExtra.score.is_(None),
            func.abs(ServerExtra.score - _get_score(serverobj, db)),
        )

    if by == "score":
        baseline_score = _get_score(serverobj, db)
        if baseline_score is None:
            return []
        query = query.where(ServerExtra.score.isnot(None)).order_by(
            func.abs(ServerExtra.score - baseline_score)
        )

    if by == "score_per_price":
        if server_region is not None:
            baseline_live_price_query = gen_live_price_query(
                vendor_regions=[f"{serverobj.vendor_id}~{server_region}"]
            )
            baseline_score_per_price = db.exec(
                select(
                    func.round(
                        ServerExtra.score
                        / baseline_live_price_query.c[_best_min_price_attr],
                        4,
                    )
                )
                .select_from(ServerExtra)
                .join(
                    baseline_live_price_query,
                    (ServerExtra.vendor_id == baseline_live_price_query.c.vendor_id)
                    & (ServerExtra.server_id == baseline_live_price_query.c.server_id),
                )
                .where(ServerExtra.vendor_id == serverobj.vendor_id)
                .where(ServerExtra.server_id == serverobj.server_id)
            ).first()
        else:
            baseline_score_per_price = db.exec(
                select(
                    func.round(
                        ServerExtra.score / getattr(ServerExtra, _best_min_price_attr),
                        4,
                    )
                ).where(
                    and_(
                        ServerExtra.vendor_id == serverobj.vendor_id,
                        ServerExtra.server_id == serverobj.server_id,
                    )
                )
            ).first()
        if baseline_score_per_price is None:
            return []
        if live_price_query is not None:
            query = (
                query.where(ServerExtra.score.isnot(None))
                .where(live_price_query.c[_best_min_price_attr].isnot(None))
                .order_by(
                    func.abs(
                        func.round(
                            ServerExtra.score
                            / live_price_query.c[_best_min_price_attr],
                            4,
                        )
                        - baseline_score_per_price
                    )
                )
            )
        else:
            query = (
                query.where(ServerExtra.score.isnot(None))
                .where(getattr(ServerExtra, _best_min_price_attr).isnot(None))
                .order_by(
                    func.abs(
                        func.round(
                            ServerExtra.score
                            / getattr(ServerExtra, _best_min_price_attr),
                            4,
                        )
                        - baseline_score_per_price
                    )
                )
            )

    if by == "benchmark_score":
        if benchmark_id is None:
            raise HTTPException(
                status_code=400,
                detail="Ordering by benchmark_score requires a benchmark_id.",
            )
        baseline_score = db.exec(
            select(benchmark_query.c.benchmark_score)
            .select_from(benchmark_query)
            .where(benchmark_query.c.vendor_id == serverobj.vendor_id)
            .where(benchmark_query.c.server_id == serverobj.server_id)
        ).first()
        if baseline_score is None:
            return []
        query = query.where(benchmark_query.c.benchmark_score.isnot(None)).order_by(
            func.abs(benchmark_query.c.benchmark_score - baseline_score)
        )

    if by == "benchmark_score_per_price":
        if benchmark_id is None:
            raise HTTPException(
                status_code=400,
                detail="Ordering by benchmark_score_per_price requires a benchmark_id.",
            )
        if server_region is not None:
            baseline_live_price_query = gen_live_price_query(
                vendor_regions=[f"{serverobj.vendor_id}~{server_region}"]
            )
            baseline_score_per_price = db.exec(
                select(
                    func.round(
                        benchmark_query.c.benchmark_score
                        / baseline_live_price_query.c[_best_min_price_attr],
                        4,
                    )
                )
                .select_from(benchmark_query)
                .join(
                    baseline_live_price_query,
                    (
                        benchmark_query.c.vendor_id
                        == baseline_live_price_query.c.vendor_id
                    )
                    & (
                        benchmark_query.c.server_id
                        == baseline_live_price_query.c.server_id
                    ),
                )
                .where(benchmark_query.c.vendor_id == serverobj.vendor_id)
                .where(benchmark_query.c.server_id == serverobj.server_id)
            ).first()
        else:
            baseline_score_per_price = db.exec(
                select(
                    func.round(
                        benchmark_query.c.benchmark_score
                        / getattr(ServerExtra, _best_min_price_attr),
                        4,
                    )
                )
                .select_from(benchmark_query)
                .join(
                    ServerExtra,
                    (benchmark_query.c.vendor_id == ServerExtra.vendor_id)
                    & (benchmark_query.c.server_id == ServerExtra.server_id),
                )
                .where(benchmark_query.c.vendor_id == serverobj.vendor_id)
                .where(benchmark_query.c.server_id == serverobj.server_id)
            ).first()
        if baseline_score_per_price is None:
            return []
        if live_price_query is not None:
            query = (
                query.where(benchmark_query.c.benchmark_score.isnot(None))
                .where(live_price_query.c[_best_min_price_attr].isnot(None))
                .order_by(
                    func.abs(
                        func.round(
                            benchmark_query.c.benchmark_score
                            / live_price_query.c[_best_min_price_attr],
                            4,
                        )
                        - baseline_score_per_price
                    )
                )
            )
        else:
            query = query.where(
                benchmark_query.c.benchmark_score.isnot(None)
                & getattr(ServerExtra, _best_min_price_attr).isnot(None)
            ).order_by(
                func.abs(
                    benchmark_query.c.benchmark_score
                    / getattr(ServerExtra, _best_min_price_attr)
                    - baseline_score_per_price
                )
            )

    servers = db.exec(query.limit(num)).all()

    serverlist = []
    for server in servers:
        serveri = ServerPKs.model_validate(server[0])
        with suppress(Exception):
            serveri.score = server[1].score
            if live_price_query is not None:
                serveri.min_price = server[2]
                serveri.min_price_spot = server[3]
                serveri.min_price_ondemand = server[4]
                serveri.min_price_ondemand_monthly = server[5]
            else:
                serveri.min_price = server[1].min_price
                serveri.min_price_spot = server[1].min_price_spot
                serveri.min_price_ondemand = server[1].min_price_ondemand
                serveri.min_price_ondemand_monthly = server[
                    1
                ].min_price_ondemand_monthly
            serveri.score_per_price = round(
                serveri.score / getattr(serveri, _best_min_price_attr), 4
            )
            if benchmark_id:
                serveri.selected_benchmark_score = server[-1]
                serveri.selected_benchmark_score_per_price = round(
                    serveri.selected_benchmark_score
                    / getattr(serveri, _best_min_price_attr),
                    4,
                )
        serveri = update_server_price_currency(serveri, currency)
        serveri.price = serveri.min_price  # legacy
        serverlist.append(serveri)
    return serverlist


@router.get("/server/{vendor}/{server}/prices")
def get_server_prices(
    request: Request,
    server_args: options.server_args,
    countries: options.countries = None,
    vendor_regions: options.vendor_regions = None,
    currency: options.currency = "USD",
    only_active: options.only_active = True,
    db: Session = Depends(get_db),
) -> List[ServerPriceWithMonthly]:
    """Query the prices of a single server by its vendor id and server id.

    On-demand prices include the monthly price (`price_monthly`), which considers the
    price tiers, e.g. the monthly cap of some vendors."""
    vendor_id, server_id = server_args

    check_currency(currency)

    check_filter_limits(request, countries, vendor_regions=vendor_regions)

    query = (
        select(ServerPrice)
        .where(ServerPrice.vendor_id == vendor_id)
        .where(ServerPrice.server_id == server_id)
    )
    if only_active:
        query = query.where(ServerPrice.status == Status.ACTIVE)
    else:
        query = query.where(not_archived(ServerPrice.status))
    if countries:
        query = query.join(ServerPrice.region)
        query = query.where(Region.country_id.in_(countries))
    if vendor_regions:
        query = query.where(vendor_region_filter(vendor_regions, ServerPrice))
    results = db.exec(query).all()

    prices = []
    for price in results:
        # model_dump copies the price tiers, as the currency conversion updates them in
        # place; it leaves out price_monthly, which is added by sc-keeper
        price = ServerPriceWithMonthly.model_validate(
            price.model_dump() | {"price_monthly": price.price_monthly}
        )
        prices.append(update_server_price_currency(price, currency))

    return prices


@router.get("/server/{vendor}/{server}/benchmarks")
def get_server_benchmarks(
    server_args: options.server_args,
    db: Session = Depends(get_db),
) -> List[BenchmarkScore]:
    """Query the current benchmark scores of a single server."""
    vendor_id, server_id = server_args

    results = db.exec(
        select(BenchmarkScore, Benchmark.category, Benchmark.subcategory)
        .join(Benchmark, isouter=True)
        .where(BenchmarkScore.resource_type == ResourceType.SERVER)
        .where(BenchmarkScore.status == Status.ACTIVE)
        .where(BenchmarkScore.vendor_id == vendor_id)
        .where(BenchmarkScore.server_id == server_id)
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


@router.get("/server/{vendor}/{server}/descriptions")
def get_server_descriptions(
    server_args: options.server_args,
    db: Session = Depends(get_db),
) -> ServerDescription:
    """Query the descriptions of a single server."""
    vendor_id, server_id = server_args

    description = db.exec(
        select(ServerDescription)
        .where(ServerDescription.vendor_id == vendor_id)
        .where(ServerDescription.server_id == server_id)
        .where(not_archived(ServerDescription.status))
    ).one_or_none()

    if description is None:
        raise HTTPException(status_code=404, detail="Server description not found")

    return description


@dataclass
class ServerDetails:
    """Everything shown on the page of a server, from the route functions above."""

    server: dict
    vendor: Vendor
    prices: List[ServerPriceWithMonthly]
    """Prices in USD: the active ones, or the last known ones when none is active."""
    last_known_prices: bool
    benchmarks: List[dict]
    description: ServerDescription | None
    similar_by_family: List[ServerPKs]
    """The other sizes in the series, or the closest ones in the family."""
    family_size: int
    """Number of all other sizes in the series or family."""
    similar_by_specs: List[ServerPKs]
    similar_by_score: List[ServerPKs]
    """Servers with the closest multi-core SCore (none if the server has no SCore)."""
    regions: dict[str, Region]
    """The regions of the vendor by ID."""

    def faqs(self) -> List[Faq]:
        region_ids = {p.region_id for p in self.prices}
        region_names = sorted(
            region_name(self.regions[r]) for r in region_ids if r in self.regions
        )
        zone_count = len({(p.region_id, p.zone_id) for p in self.prices})
        return build_server_faqs(
            self.server,
            self.vendor,
            self.prices,
            not self.last_known_prices,
            self.benchmarks,
            region_names,
            zone_count,
            self.similar_by_family,
            self.family_size,
            self.similar_by_specs,
            self.similar_by_score,
        )


def _closest_sizes(server: dict, others: List[ServerPKs]) -> List[ServerPKs]:
    """All servers of the same series, or the ones of the family with the closest number
    of vCPUs and amount of memory, in the original order."""
    if server["series"] and all(o.series == server["series"] for o in others):
        return others
    closest = sorted(
        others,
        key=lambda o: (
            abs((o.vcpus or 0) - (server["vcpus"] or 0)),
            abs((o.memory_amount or 0) - (server["memory_amount"] or 0)),
        ),
    )[:MAX_SAME_FAMILY_SERVERS]
    return [o for o in others if o in closest]


def get_server_details(
    request: Request, vendor_id: str, server_id: str, db: Session
) -> ServerDetails:
    """Collect the data of a server page, for its FAQ and its Markdown copy."""
    server = get_server_dict(vendor_id, server_id)
    server_args = (vendor_id, server["server_id"])
    prices = get_server_prices(request, server_args, only_active=False, db=db)
    active_prices = [p for p in prices if p.status == Status.ACTIVE]
    # all other sizes (num=None is no limit), unlike on the web page
    family = get_similar_servers(
        request, vendor_id, server["server_id"], "family", None, db=db
    )
    try:
        description = get_server_descriptions(server_args, db=db)
    except HTTPException:
        description = None
    return ServerDetails(
        server=server,
        vendor=db.get(Vendor, vendor_id),
        prices=active_prices or prices,
        last_known_prices=not active_prices and bool(prices),
        benchmarks=get_server_benchmarks(server_args, db=db),
        description=description,
        similar_by_family=_closest_sizes(server, family),
        family_size=len(family),
        similar_by_specs=get_similar_servers(
            request, vendor_id, server["server_id"], "specs", 7, db=db
        ),
        similar_by_score=get_similar_servers(
            request, vendor_id, server["server_id"], "score", 7, db=db
        ),
        regions={
            r.region_id: r
            for r in db.exec(select(Region).where(Region.vendor_id == vendor_id))
        },
    )


@router.get("/server/{vendor}/{server}/faq")
def get_server_faq(
    request: Request,
    server_args: options.server_args,
    db: Session = Depends(get_db),
) -> List[ServerFaq]:
    """Frequently asked questions about a server, as on its sparecores.com page.

    The `id` of each question is stable: `what`, `specs`, `speed`, `price`,
    `provider`, `regions`, `family` and `similar`; questions without data (e.g. no
    benchmarks or prices) are left out. `answer` is plain text, and `answer_html`
    is the same with links (`<a href>` with absolute URLs) and no other markup.
    """
    details = get_server_details(request, *server_args, db)
    return [
        ServerFaq(
            id=faq.id, question=faq.question, answer=faq.text(), answer_html=faq.html()
        )
        for faq in details.faqs()
    ]
