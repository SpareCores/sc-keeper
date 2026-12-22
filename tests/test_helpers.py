"""Tests for helper functions."""

import pytest
from fastapi import HTTPException

from sc_keeper.helpers import (
    get_database_dict,
    get_database_dicts,
    get_server_dict,
    get_server_dicts,
    get_sort_key_for_benchmark_configs,
)


@pytest.mark.parametrize(
    "lookup,cached",
    [(get_server_dict, get_server_dicts), (get_database_dict, get_database_dicts)],
)
def test_unknown_names_are_not_cached(lookup, cached):
    for vendor, name in (("no-such-vendor", "x"), ("aws", "no-such-name")):
        with pytest.raises(HTTPException):
            lookup(vendor, name)
    assert "no-such-vendor" not in cached()
    assert "no-such-name" not in cached()["aws"]


def _sorted(items):
    items = [item | {"original_order": i} for i, item in enumerate(items)]
    return sorted(items, key=get_sort_key_for_benchmark_configs)


def test_benchmark_configs_category_order():
    """Listed categories first, then unlisted ones alphabetically, "Other" last."""
    items = [
        {
            "benchmark_id": "llm_speed:text_generation",
            "category": "LLM inference speed",
        },
        {"benchmark_id": "unknown", "category": None},
        {"benchmark_id": "foo", "category": "Unlisted B"},
        {"benchmark_id": "redis:rps", "category": "Database"},
        {"benchmark_id": "bar", "category": "Unlisted A"},
        {"benchmark_id": "compression_text:ratio", "category": "Compression algos"},
        {"benchmark_id": "openssl", "category": "Cryptography"},
    ]
    assert [item["category"] for item in _sorted(items)] == [
        "Cryptography",
        "Compression algos",
        "Database",
        "LLM inference speed",
        "Unlisted A",
        "Unlisted B",
        None,
    ]


def test_benchmark_configs_subcategory_and_benchmark_order():
    """Subcategories group benchmarks, main scores come first within them."""
    items = [
        {"benchmark_id": "passmark:memory_read_cached", "subcategory": "Memory"},
        {"benchmark_id": "passmark:cpu_prime_numbers_test", "subcategory": "CPU"},
        {"benchmark_id": "passmark:memory_mark", "subcategory": "Memory"},
        {"benchmark_id": "passmark:cpu_mark", "subcategory": "CPU"},
        {"benchmark_id": "passmark:cpu_compression_test", "subcategory": "CPU"},
    ]
    items = [item | {"category": "Passmark"} for item in items]
    assert [item["benchmark_id"] for item in _sorted(items)] == [
        "passmark:cpu_mark",
        "passmark:cpu_compression_test",
        "passmark:cpu_prime_numbers_test",
        "passmark:memory_mark",
        "passmark:memory_read_cached",
    ]


def test_benchmark_configs_config_order_within_benchmark():
    """Configs of the same benchmark keep the config based ordering."""
    items = [
        {"benchmark_id": "pgbench:heavy_read_only", "config": {"concurrency": "peak"}},
        {"benchmark_id": "openssl", "config": {"algo": "sha256", "block_size": 16}},
        {"benchmark_id": "openssl", "config": {"algo": "md5", "block_size": 1024}},
        {"benchmark_id": "openssl", "config": {"algo": "md5", "block_size": 16}},
        {
            "benchmark_id": "pgbench:heavy_read_only",
            "config": {"concurrency": "single"},
        },
    ]
    assert [(item["benchmark_id"], item["config"]) for item in _sorted(items)] == [
        ("openssl", {"algo": "md5", "block_size": 16}),
        ("openssl", {"algo": "md5", "block_size": 1024}),
        ("openssl", {"algo": "sha256", "block_size": 16}),
        ("pgbench:heavy_read_only", {"concurrency": "single"}),
        ("pgbench:heavy_read_only", {"concurrency": "peak"}),
    ]


def test_status_filter_never_returns_archived():
    from sc_crawler.table_fields import Status
    from sc_crawler.tables import Region
    from sqlalchemy import create_engine
    from sqlmodel import Session, select

    from sc_keeper.helpers import not_archived, status_filter

    engine = create_engine("sqlite://")
    Region.__table__.create(engine)
    with Session(engine) as db:
        for status in Status:
            db.execute(
                Region.__table__.insert().values(
                    vendor_id="v",
                    region_id=status.name,
                    name=status.name,
                    api_reference=status.name,
                    display_name=status.name,
                    aliases=[],
                    country_id="US",
                    lon=0,
                    lat=0,
                    status=status,
                )
            )

        def ids(cond):
            return {r.region_id for r in db.exec(select(Region).where(cond)).all()}

        assert "ARCHIVED" not in ids(not_archived(Region.status))
        assert status_filter(Region.status, False, False) is None
        assert ids(status_filter(Region.status, True, False)) == {"ACTIVE"}
        assert "ARCHIVED" not in ids(status_filter(Region.status, False, True))
