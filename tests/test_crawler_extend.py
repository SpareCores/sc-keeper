import pytest
from sc_crawler.table_fields import Allocation, Status
from sc_crawler.tables import DatabasePrice, ServerPrice
from sqlmodel import func, select

from sc_keeper.crawler_extend import calculate_tiered_price
from sc_keeper.database import session


def _monthly_prices(table, has_tiers: bool):
    """Hourly price, tiers and monthly price of active on-demand prices."""
    tier_count = func.json_array_length(table.price_tiered)
    with session.sessionmaker as db:
        return db.exec(
            select(table.price, table.price_tiered, table.price_monthly)
            .where(table.status == Status.ACTIVE)
            .where(table.allocation == Allocation.ONDEMAND)
            .where(tier_count > 0 if has_tiers else tier_count == 0)
            .limit(5000)
        ).all()


@pytest.mark.parametrize("table", [ServerPrice, DatabasePrice])
def test_price_monthly_without_tiers(table):
    prices = _monthly_prices(table, has_tiers=False)
    assert prices
    for price, _, price_monthly in prices:
        assert price_monthly == pytest.approx(price * 730, abs=0.02)


@pytest.mark.parametrize("table", [ServerPrice, DatabasePrice])
def test_price_monthly_with_tiers(table):
    prices = _monthly_prices(table, has_tiers=True)
    assert prices
    for _, price_tiered, price_monthly in prices:
        expected = calculate_tiered_price(price_tiered, usage=730, round_digits=2)
        assert price_monthly == pytest.approx(expected, abs=0.02)
    # some are capped below the price of 730 hours
    assert any(monthly < price * 730 - 1 for price, _, monthly in prices)
