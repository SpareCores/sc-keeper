from typing import List, Optional

from sc_crawler.insert import insert_items
from sc_crawler.table_bases import (
    HasDatabasePK,
    HasServerPK,
    HasVendorPKFK,
    ScModel,
)
from sc_crawler.table_fields import Allocation, ResourceType, Status
from sc_crawler.tables import (
    BenchmarkScore,
    DatabasePrice,
    Server,
    ServerPrice,
    is_table,
)
from sqlmodel import Field, Session, case, func, select

from .currency import currency_converter as cc


class CurrencyBase(ScModel):
    base: str = Field(primary_key=True, description="Base currency, e.g. USD.")
    quote: str = Field(primary_key=True, description="Quote currency, e.g. HUF.")
    rate: float = Field(description="Exchange rate of base and quote currencies.")


class Currency(CurrencyBase, table=True):
    """Currency symbol pairs exchange rates."""

    @classmethod
    def insert(cls, session: Session):
        currencies = cc.converter.currencies
        items = []
        for base in currencies:
            for quote in currencies:
                items.append(
                    {
                        "base": base,
                        "quote": quote,
                        "rate": cc.convert(1, base, quote),
                    }
                )
        insert_items(cls, items, session=session)


class ServerExtraBase(HasServerPK, HasVendorPKFK):
    score: Optional[float]
    score_per_price: Optional[float]
    score1: Optional[float]
    min_price: Optional[float]
    min_price_spot: Optional[float]
    min_price_ondemand: Optional[float]
    min_price_ondemand_monthly: Optional[float]


class ServerExtra(ServerExtraBase, table=True):
    """Poor man's materialized view on the SCore and min prices of servers standardized to USD."""

    @staticmethod
    def query():
        score1 = (
            select(
                BenchmarkScore.vendor_id,
                BenchmarkScore.server_id,
                BenchmarkScore.score.label("score1"),
            )
            .where(BenchmarkScore.status == Status.ACTIVE)
            .where(BenchmarkScore.resource_type == ResourceType.SERVER)
            .where(BenchmarkScore.benchmark_id == "stress_ng:best1")
            .subquery()
        )
        scoren = (
            select(
                BenchmarkScore.vendor_id,
                BenchmarkScore.server_id,
                BenchmarkScore.score.label("score"),
            )
            .where(BenchmarkScore.status == Status.ACTIVE)
            .where(BenchmarkScore.resource_type == ResourceType.SERVER)
            .where(BenchmarkScore.benchmark_id == "stress_ng:bestn")
            .subquery()
        )
        price = (
            select(
                ServerPrice.vendor_id,
                ServerPrice.server_id,
                func.round(func.min(ServerPrice.price * Currency.rate), 4).label(
                    "min_price"
                ),
                func.min(
                    case(
                        (
                            ServerPrice.allocation == Allocation.SPOT,
                            func.round(ServerPrice.price * Currency.rate, 4),
                        )
                    )
                ).label("min_price_spot"),
                func.min(
                    case(
                        (
                            ServerPrice.allocation == Allocation.ONDEMAND,
                            func.round(ServerPrice.price * Currency.rate, 4),
                        )
                    )
                ).label("min_price_ondemand"),
                func.min(
                    case(
                        (
                            ServerPrice.allocation == Allocation.ONDEMAND,
                            func.round(ServerPrice.price_monthly * Currency.rate, 2),
                        )
                    )
                ).label("min_price_ondemand_monthly"),
            )
            .where(ServerPrice.status == Status.ACTIVE)
            .join(
                Currency,
                (ServerPrice.currency == Currency.base) & (Currency.quote == "USD"),
            )
            .group_by(ServerPrice.vendor_id, ServerPrice.server_id)
            .order_by(ServerPrice.vendor_id, ServerPrice.server_id)
            .subquery()
        )
        # all servers, as some have scores but no active price, or the other way round
        query = select(
            Server.vendor_id,
            Server.server_id,
            scoren.c.score,
            case(
                ((price.c.min_price.is_(None)) | (price.c.min_price == 0), None),
                else_=func.round(scoren.c.score / price.c.min_price, 4),
            ).label("score_per_price"),
            score1.c.score1,
            price.c.min_price,
            price.c.min_price_spot,
            price.c.min_price_ondemand,
            price.c.min_price_ondemand_monthly,
        )
        for subquery in (price, score1, scoren):
            query = query.join(
                subquery,
                (Server.vendor_id == subquery.c.vendor_id)
                & (Server.server_id == subquery.c.server_id),
                isouter=True,
            )

        return query


class ServerBenchmarkFamilyBase(HasServerPK, HasVendorPKFK):
    benchmark_family: str = Field(
        primary_key=True,
        description="Benchmark ID before the colon, e.g. stress_ng.",
    )


class ServerBenchmarkFamily(ServerBenchmarkFamilyBase, table=True):
    """Materialized view on the benchmark families with scores for each server."""

    @staticmethod
    def query():
        benchmark_family = case(
            (
                func.instr(BenchmarkScore.benchmark_id, ":") > 0,
                func.substr(
                    BenchmarkScore.benchmark_id,
                    1,
                    func.instr(BenchmarkScore.benchmark_id, ":") - 1,
                ),
            ),
            else_=BenchmarkScore.benchmark_id,
        )
        return (
            select(
                BenchmarkScore.vendor_id,
                BenchmarkScore.server_id,
                benchmark_family,
            )
            .where(BenchmarkScore.status == Status.ACTIVE)
            .where(BenchmarkScore.resource_type == ResourceType.SERVER)
            .where(BenchmarkScore.score.isnot(None))
            .group_by(
                BenchmarkScore.vendor_id,
                BenchmarkScore.server_id,
                benchmark_family,
            )
        )


class DatabaseExtraBase(HasDatabasePK, HasVendorPKFK):
    min_price: Optional[float]
    min_price_ondemand: Optional[float]
    min_price_ondemand_monthly: Optional[float]


class DatabaseExtra(DatabaseExtraBase, table=True):
    """Materialized view on min prices of databases standardized to USD."""

    @staticmethod
    def query():
        price = (
            select(
                DatabasePrice.vendor_id,
                DatabasePrice.database_id,
                # TODO: when spot (or other) allocations exist, drop the ONDEMAND-only
                # filter and differentiate aggregates like ServerExtra / gen_live_price_query.
                func.round(func.min(DatabasePrice.price * Currency.rate), 4).label(
                    "min_price"
                ),
                func.round(func.min(DatabasePrice.price * Currency.rate), 4).label(
                    "min_price_ondemand"
                ),
                func.round(
                    func.min(DatabasePrice.price_monthly * Currency.rate), 2
                ).label("min_price_ondemand_monthly"),
            )
            .where(DatabasePrice.status == Status.ACTIVE)
            .where(DatabasePrice.allocation == Allocation.ONDEMAND)
            .join(
                Currency,
                (DatabasePrice.currency == Currency.base) & (Currency.quote == "USD"),
            )
            .group_by(DatabasePrice.vendor_id, DatabasePrice.database_id)
            .order_by(DatabasePrice.vendor_id, DatabasePrice.database_id)
            .subquery()
        )
        return select(
            price.c.vendor_id,
            price.c.database_id,
            price.c.min_price,
            price.c.min_price_ondemand,
            price.c.min_price_ondemand_monthly,
        ).select_from(price)


views: List[ScModel] = [
    o for o in globals().values() if is_table(o) and o.__module__ == "sc_keeper.views"
]
