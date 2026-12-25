import logging
from typing import Any, List, Union

from sc_crawler.table_bases import ScModel
from sc_crawler.table_fields import Allocation, PriceTier, Status
from sc_crawler.tables import DatabasePrice, ServerPrice
from sqlalchemy.engine import Engine
from sqlalchemy.orm import column_property
from sqlmodel import Column, Float, Session, func, select, text

logger = logging.getLogger(__name__)


def calculate_tiered_price(
    price_tiers: Union[List[PriceTier], List[dict]],
    usage: float,
    fallback_unit_price: float | None = None,
    round_digits: int = 4,
) -> float | None:
    """
    Calculate price from tiered pricing structure based on usage.

    Generic function that works for any unit, e.g. to compute the monthly price
    of a server or the price of x amount of traffic.

    Args:
        price_tiers: List of [PriceTier][sc_crawler.table_fields.PriceTier]
            objects or dicts with `lower`, `upper`, and `price` keys.
            Can be empty list if no tiers are available.
        usage: Amount of usage (e.g., 730 hours/month, 1000 GB traffic).
        fallback_unit_price: Unit price to use if tiered pricing is empty or None.
            Will be multiplied by usage to get total price.
        round_digits: Number of decimal places to round the result to (default: 4).

    Returns:
        Calculated total price or None if no pricing is available
    """
    if not price_tiers:
        if fallback_unit_price is not None:
            return round(fallback_unit_price * usage, round_digits)
        else:
            return None

    def _get(tier, key):
        return tier[key] if isinstance(tier, dict) else getattr(tier, key)

    total_cost = 0.0
    usage_remaining = usage

    sorted_tiers = sorted(price_tiers, key=lambda x: float(_get(x, "lower")))
    for tier in sorted_tiers:
        if usage_remaining <= 0:
            break
        tier_usage = min(
            usage_remaining, float(_get(tier, "upper")) - float(_get(tier, "lower"))
        )
        total_cost += tier_usage * float(_get(tier, "price"))
        usage_remaining -= tier_usage

    return round(total_cost, round_digits)


class NewColumn:
    name: str
    sqlite_type: str
    sqlalchemy_type: type
    nullable: bool = True
    default: Any = None

    def __init__(
        self,
        name: str,
        sqlite_type: str,
        sqlalchemy_type: type,
        nullable: bool = True,
        default: Any = None,
    ):
        self.name = name
        self.sqlite_type = sqlite_type
        self.sqlalchemy_type = sqlalchemy_type
        if nullable is False and default is None:
            raise ValueError("default value must be set if a column is not nullable")
        self.nullable = nullable
        self.default = default


def _sql_default(value: Any) -> str:
    """Format any value for SQL DEFAULT clause."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return f"DEFAULT {1 if value else 0}"
    if isinstance(value, (int, float)):
        return f"DEFAULT {value}"
    # quote and escape string and other types
    escaped = str(value).replace("'", "''")
    return f"DEFAULT '{escaped}'"


def sql_add_column(table_name: str, column: NewColumn):
    """Generate SQL to add a column to a table."""
    return text(f"""
        ALTER TABLE {table_name}
        ADD COLUMN {column.name} {column.sqlite_type}
        {"" if column.nullable else "NOT NULL"}
        {_sql_default(column.default)}
    """)


class TableExtender:
    """Base class for extending existing sc_crawler tables with new columns.

    This is quite a hack to add new columns to the existing database tables and
    their SQLAlchemy/SQLModel model metadata to enrich the database file at
    startup/database refresh for easy querying.

    Note that it comes with some limitations:

    - The new columns are registered as SQLModel column_property attributes,
      which are only available for reading, not for writing. So although you can
      easily access the values of the extra columns, you need to update their
      values in the database via manual SQL statements.
    - Pydantic models don't know about the new columns (haven't found a way to
      inject that yet), so e.g. `model_dump` will not include the new columns by
      default. When you need to return a dict including the new columns (e.g.
      FastAPI response), you need to return a custom Pydantic model. We already
      do this in the `references.py`, so probably not a huge issue.

    To extend a table, you need to:

    - Create a subclass of this class.
    - Define the table reference as the SQLModel class along with the new
      columns to add using the `NewColumn` class.
    - Implement the `update` method to update the new columns with new values at
      the startup time or when database is refreshed.
    """

    table: ScModel
    new_columns: List[NewColumn]

    def __init__(self):
        self.table_name = self.table.__table__

    def add_columns(self, engine: Engine):
        """Make sure the new_columns are in the database and registered in the model metadata."""
        with Session(engine) as session:
            # add new columns to the database if they don't exist
            cols = session.exec(text(f"PRAGMA table_info({self.table_name})")).all()
            colnames = {c[1] for c in cols}
            for new_column in self.new_columns:
                if new_column.name not in colnames:
                    logger.debug(f"Add {new_column.name} to {self.table_name}")
                    session.exec(sql_add_column(self.table_name, new_column))
                    session.commit()
            # register the new columns in the model metadata
            for new_column in self.new_columns:
                if new_column.name not in self.table.__table__.c:
                    logger.debug(f"Register {new_column.name} in {self.table.__name__}")
                    # add column to table metadata
                    col = Column(
                        new_column.name,
                        new_column.sqlalchemy_type,
                        nullable=new_column.nullable,
                    )
                    self.table.__table__.append_column(col)
                    # add as class attribute for native access
                    setattr(self.table, new_column.name, column_property(col))

    def update(self, engine: Engine):
        """Optional method to update the new column(s) with new values."""
        pass


class ServerPriceExtender(TableExtender):
    table = ServerPrice
    new_columns = [
        NewColumn(
            name="price_monthly",
            sqlite_type="FLOAT",
            sqlalchemy_type=Float,
        ),
    ]

    def update(self, engine: Engine):
        """Calculate price_monthly for each ServerPrice row."""
        with Session(engine) as session:
            # set baseline for 730 hours per month (covers most cases)
            session.execute(
                text(
                    "UPDATE server_price SET price_monthly = ROUND(price * 730, 2) WHERE status = :status AND allocation = :allocation"
                ).bindparams(
                    status=Status.ACTIVE.name,
                    allocation=Allocation.ONDEMAND.name,
                )
            )
            # then calculate actual monthly capped prices based on tiers and update baseline if necessary;
            # loading only the prices with tiers, as this runs next to serving requests
            prices = session.exec(
                select(ServerPrice)
                .where(ServerPrice.status == Status.ACTIVE)
                .where(ServerPrice.allocation == Allocation.ONDEMAND)
                .where(func.json_array_length(ServerPrice.price_tiered) > 0)
            ).all()
            for price in prices:
                monthly_price = calculate_tiered_price(
                    price_tiers=price.price_tiered,
                    usage=730.0,
                    fallback_unit_price=price.price,
                    round_digits=2,
                )
                # avoid exact match due to SQL/Python rounding behavior
                if monthly_price is not None and (
                    price.price_monthly is None
                    or abs(monthly_price - price.price_monthly) > 0.02
                ):
                    logger.debug(
                        f"Updating price_monthly for {price.vendor_id}/{price.region_id}/{price.zone_id}/{price.server_id} from {price.price_monthly} to {monthly_price}"
                    )
                    session.execute(
                        text(
                            "UPDATE server_price SET price_monthly = :monthly_price WHERE vendor_id = :vendor_id AND region_id = :region_id AND zone_id = :zone_id AND server_id = :server_id AND allocation = :allocation"
                        ).bindparams(
                            monthly_price=monthly_price,
                            vendor_id=price.vendor_id,
                            region_id=price.region_id,
                            zone_id=price.zone_id,
                            server_id=price.server_id,
                            allocation=price.allocation.name,
                        )
                    )
            session.commit()


class DatabasePriceExtender(TableExtender):
    table = DatabasePrice
    new_columns = [
        NewColumn(
            name="price_monthly",
            sqlite_type="FLOAT",
            sqlalchemy_type=Float,
        ),
    ]

    def update(self, engine: Engine):
        """Calculate price_monthly for each DatabasePrice row."""
        with Session(engine) as session:
            session.execute(
                text(
                    "UPDATE database_price SET price_monthly = ROUND(price * 730, 2) WHERE status = :status AND allocation = :allocation"
                ).bindparams(
                    status=Status.ACTIVE.name,
                    allocation=Allocation.ONDEMAND.name,
                )
            )
            prices = session.exec(
                select(DatabasePrice)
                .where(DatabasePrice.status == Status.ACTIVE)
                .where(DatabasePrice.allocation == Allocation.ONDEMAND)
                .where(func.json_array_length(DatabasePrice.price_tiered) > 0)
            ).all()
            for price in prices:
                monthly_price = calculate_tiered_price(
                    price_tiers=price.price_tiered,
                    usage=730.0,
                    fallback_unit_price=price.price,
                    round_digits=2,
                )
                if monthly_price is not None and (
                    price.price_monthly is None
                    or abs(monthly_price - price.price_monthly) > 0.02
                ):
                    logger.debug(
                        "Updating price_monthly for %s/%s/%s/%s/%s from %s to %s",
                        price.vendor_id,
                        price.region_id,
                        price.database_id,
                        price.ha.name,
                        price.ha_strategy.name,
                        price.price_monthly,
                        monthly_price,
                    )
                    session.execute(
                        text(
                            """
                            UPDATE database_price
                            SET price_monthly = :monthly_price
                            WHERE vendor_id = :vendor_id
                              AND region_id = :region_id
                              AND database_id = :database_id
                              AND allocation = :allocation
                              AND ha = :ha
                              AND ha_strategy = :ha_strategy
                            """
                        ).bindparams(
                            monthly_price=monthly_price,
                            vendor_id=price.vendor_id,
                            region_id=price.region_id,
                            database_id=price.database_id,
                            allocation=price.allocation.name,
                            ha=price.ha.name,
                            ha_strategy=price.ha_strategy.name,
                        )
                    )
            session.commit()


extenders: List[TableExtender] = [
    e()
    for e in globals().values()
    if isinstance(e, type) and issubclass(e, TableExtender) and e is not TableExtender
]
