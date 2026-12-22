"""Tests of the text pages (/text) and the server FAQ, on the live sc-data.

The data changes with every sc-data update, so these check the structure of the
pages, not their numbers.
"""

import re

import pytest
from fastapi.testclient import TestClient
from sc_crawler.table_fields import ResourceType, Status, TrafficDirection
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    Database,
    Region,
    Server,
    ServerPrice,
    TrafficPrice,
    Vendor,
)
from sqlmodel import func, select

from sc_keeper.api import app
from sc_keeper.database import session
from sc_keeper.markdown.benchmark_tables import (
    EXCLUDED_BENCHMARKS,
    Resource,
    assign_benchmarks,
    render_benchmarks,
)
from sc_keeper.markdown.faq import Faq, Link
from sc_keeper.markdown.format import MAX_WIDTH, escape, front_matter, table

client = TestClient(app)

SERVER = "/text/server/aws/m7g.2xlarge"


def _first(query):
    with session.sessionmaker as db:
        return db.exec(query.limit(1)).first()


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def test_escape_keeps_cells_on_one_line():
    assert escape("a | b\nc") == "a \\| b c"


def test_table_aligns_numbers_right_and_caps_padding():
    long = "c" * (MAX_WIDTH + 10)
    text = table(["name", "value"], [["a", "1"], ["bb", "22"], [long, "3"]])
    lines = text.splitlines()
    assert lines[1] == "| " + "-" * MAX_WIDTH + " | ----: |"
    assert lines[2] == "| " + "a".ljust(MAX_WIDTH) + " |     1 |"
    # a cell longer than the cap overflows without padding the column
    assert lines[4].startswith("| " + long + " |")


def test_front_matter_quotes_values():
    text = front_matter({"title": 'a: "b" # c', "status": Status.ACTIVE})
    assert text.splitlines()[1] == 'title: "a: \\"b\\" # c"'
    assert 'status: "active"' in text


def test_faq_writers():
    faq = Faq(
        "x",
        "Q?",
        ["See <b> ", Link("a & b", "https://x.test/a", "https://x.test/a.md"), "."],
    )
    assert faq.text() == "See <b> a & b."
    assert faq.html() == 'See &lt;b&gt; <a href="https://x.test/a">a &amp; b</a>.'
    assert faq.markdown() == "See <b> [a & b](https://x.test/a.md)."


# ---------------------------------------------------------------------------
# Benchmark map
# ---------------------------------------------------------------------------


def test_every_benchmark_is_rendered_or_excluded():
    """A new benchmark needs a place in BENCHMARK_SECTIONS (or EXCLUDED_BENCHMARKS)."""
    with session.sessionmaker as db:
        meta = {
            b.benchmark_id: b
            for b in db.exec(select(Benchmark).where(Benchmark.status == Status.ACTIVE))
        }
    assigned = [
        i
        for _, blocks in assign_benchmarks(meta, meta)
        for _, ids in blocks
        for i in ids
    ]
    assert len(assigned) == len(set(assigned)), "a benchmark is shown twice"
    missing = set(meta) - set(assigned) - EXCLUDED_BENCHMARKS
    assert not missing, f"not in BENCHMARK_SECTIONS: {sorted(missing)}"


def test_render_benchmarks_handles_missing_config_values():
    with session.sessionmaker as db:
        meta = {b.benchmark_id: b for b in db.exec(select(Benchmark))}
    scores = [
        {"benchmark_id": "compression_text:ratio", "score": 1.0, "config": c}
        for c in (
            {"algo": "zstd", "compression_level": 1, "cores": "single"},
            {"algo": "bzip3", "compression_level": None, "cores": "single"},
            {"algo": "bzip3", "block_size": 1048576, "cores": "multi"},
        )
    ]
    text = render_benchmarks([Resource(None, scores)], meta)
    assert "#### cores: single" in text
    assert "#### cores: multi" in text
    # a missing config value is shown as "-", and sorts last
    rows = [line.split("|")[1:4] for line in text.splitlines() if "bzip3" in line]
    assert [c.strip() for c in rows[0]] == ["bzip3", "-", "-"]


# ---------------------------------------------------------------------------
# Server page
# ---------------------------------------------------------------------------


def test_server_page():
    response = client.get(SERVER)
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/markdown; charset=utf-8"
    assert (
        response.headers["link"]
        == '<https://sparecores.com/server/aws/m7g.2xlarge>; rel="canonical"'
    )
    assert response.headers["cache-control"].startswith("public, max-age=900")
    text = response.text
    assert text.startswith("---\ntitle: ")
    headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
    assert headings[:3] == ["Summary", "Description", "Specifications"]
    for heading in ("Prices", "Benchmarks", "Similar servers", "FAQ"):
        assert heading in headings
    for section in ("### SCore", "### OpenSSL", "### Workload Profiles"):
        assert section in text
    assert "Score breakdown:" in text
    assert re.search(r"^\| Component +\| Unit .*\| Note +\|$", text, re.MULTILINE)
    # stay well below what an agent can read in one go
    assert len(response.content) < 150_000


def test_server_page_by_api_reference_and_id_is_the_same():
    server = _first(
        select(Server).where(
            Server.server_id != Server.api_reference, Server.status == Status.ACTIVE
        )
    )
    by_id = client.get(f"/text/server/{server.vendor_id}/{server.server_id}")
    by_reference = client.get(f"/text/server/{server.vendor_id}/{server.api_reference}")
    assert by_id.status_code == by_reference.status_code == 200
    assert by_id.text == by_reference.text
    assert (
        f"/server/{server.vendor_id}/{server.api_reference}>" in by_id.headers["link"]
    )


def test_traffic_prices_link_lists_all_regions():
    path = re.search(r"\S+(/traffic_prices\?\S+)", client.get(SERVER).text).group(1)
    prices = client.get(path).json()
    with session.sessionmaker as db:
        expected = db.exec(
            select(func.count())
            .select_from(TrafficPrice)
            .where(TrafficPrice.vendor_id == "aws")
            .where(TrafficPrice.direction == TrafficDirection.OUT)
            .where(TrafficPrice.status == Status.ACTIVE)
        ).one()
    assert len(prices) == expected > 10


def test_prices_show_the_api_reference_of_the_regions():
    """The region IDs of gcp are internal numbers, e.g. 1000 for us-central1."""
    with session.sessionmaker as db:
        price, region, server = db.exec(
            select(ServerPrice, Region, Server)
            .join(
                Region,
                (Region.vendor_id == ServerPrice.vendor_id)
                & (Region.region_id == ServerPrice.region_id),
            )
            .join(
                Server,
                (Server.vendor_id == ServerPrice.vendor_id)
                & (Server.server_id == ServerPrice.server_id),
            )
            .where(ServerPrice.status == Status.ACTIVE)
            .where(Region.region_id != Region.api_reference)
            .limit(1)
        ).first()
    text = client.get(f"/text/server/{server.vendor_id}/{server.api_reference}").text
    prices = text.split("## Prices")[1].split("\n## ")[0]
    cells = {c.strip() for line in prices.splitlines() for c in line.split("|")}
    assert region.api_reference in cells
    assert region.region_id not in cells
    assert not re.search(r"^- Cheapest .*\(\d+\)$", text, re.MULTILINE)


def test_inactive_server_page_shows_last_known_prices():
    server = _first(select(Server).where(Server.status == Status.INACTIVE))
    response = client.get(f"/text/server/{server.vendor_id}/{server.api_reference}")
    assert response.status_code == 200
    assert "not available to order" in response.text


def test_server_without_active_prices_is_not_available():
    """The prices tell if a server can be ordered, whatever its status says."""
    active_price = (
        select(ServerPrice.server_id)
        .where(ServerPrice.vendor_id == Server.vendor_id)
        .where(ServerPrice.server_id == Server.server_id)
        .where(ServerPrice.status == Status.ACTIVE)
    )
    any_price = (
        select(ServerPrice.server_id)
        .where(ServerPrice.vendor_id == Server.vendor_id)
        .where(ServerPrice.server_id == Server.server_id)
    )
    server = _first(
        select(Server)
        .where(Server.status == Status.ACTIVE)
        .where(~active_price.exists())
        .where(any_price.exists())
    )
    if server is None:
        pytest.skip("no active server with only inactive prices in this sc-data")
    faqs = client.get(f"/server/{server.vendor_id}/{server.api_reference}/faq").json()
    price = next(faq for faq in faqs if faq["id"] == "price")["answer"]
    assert "currently not available to order" in price


def test_unknown_server_is_plain_text_404():
    response = client.get("/text/server/aws/no-such-server")
    assert response.status_code == 404
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "Server not found"
    assert response.headers["cache-control"].startswith("public, max-age=300")


# ---------------------------------------------------------------------------
# FAQ
# ---------------------------------------------------------------------------


def test_server_faq():
    response = client.get("/server/aws/m7g.2xlarge/faq")
    assert response.status_code == 200
    faqs = response.json()
    ids = [faq["id"] for faq in faqs]
    assert ids[:2] == ["what", "specs"]
    assert {"provider", "price", "regions", "family", "similar"} <= set(ids)
    for faq in faqs:
        assert faq["question"] and faq["answer"]
        assert "<a " not in faq["answer"]
    family = next(faq for faq in faqs if faq["id"] == "family")
    assert '<a href="https://sparecores.com/server/aws/' in family["answer_html"]


def test_server_faq_has_no_enum_names():
    for server in ("aws/g5.2xlarge", "aws/m7g.2xlarge"):
        for faq in client.get(f"/server/{server}/faq").json():
            assert not re.search(r"\b[A-Z][a-zA-Z]+\.[A-Z_]+\b", faq["answer"]), faq
            assert not re.search(r"\b\d+\.0 ", faq["answer"]), faq


def test_server_faq_lists_all_other_sizes_of_the_series():
    with session.sessionmaker as db:
        others = db.exec(
            select(func.count())
            .select_from(Server)
            .where(Server.vendor_id == "aws", Server.series == "m7g")
            .where(Server.status == Status.ACTIVE, Server.server_id != "m7g.2xlarge")
        ).one()
    faqs = client.get("/server/aws/m7g.2xlarge/faq").json()
    family = next(faq for faq in faqs if faq["id"] == "family")
    assert family["question"].endswith("in the m7g series?")
    assert f"includes {others} other sizes" in family["answer"]


def test_server_faq_counts_regions_and_zones_once():
    faqs = client.get("/server/aws/m7g.2xlarge/faq").json()
    price = next(faq for faq in faqs if faq["id"] == "price")["answer"]
    regions = next(faq for faq in faqs if faq["id"] == "regions")["answer"]
    zone_count, region_count = re.search(
        r"available in (\d+) availability zones? of the following (\d+) regions?",
        regions,
    ).groups()
    assert f"{region_count} regions ({zone_count} zones)" in price


# ---------------------------------------------------------------------------
# Database, vendor and list pages
# ---------------------------------------------------------------------------


def test_database_page():
    with session.sessionmaker as db:
        database = db.exec(
            select(Database)
            .join(
                BenchmarkScore,
                (BenchmarkScore.vendor_id == Database.vendor_id)
                & (BenchmarkScore.resource_id == Database.database_id)
                & (BenchmarkScore.resource_type == ResourceType.DATABASE),
            )
            .where(Database.status == Status.ACTIVE)
            .limit(1)
        ).first()
    response = client.get(
        f"/text/database/{database.vendor_id}/{database.api_reference}"
    )
    assert response.status_code == 200
    assert response.headers["link"].endswith('rel="canonical"')
    headings = re.findall(r"^## (.+)$", response.text, re.MULTILINE)
    assert headings[:2] == ["Summary", "Specifications"]
    assert "Prices" in headings
    assert "### PostgreSQL (pgbench)" in response.text


def test_underlying_server_is_shown_by_api_reference():
    with session.sessionmaker as db:
        database, server = db.exec(
            select(Database, Server)
            .join(
                Server,
                (Server.vendor_id == Database.vendor_id)
                & (Server.server_id == Database.server_id),
            )
            .where(Database.status == Status.ACTIVE)
            .where(Server.server_id != Server.api_reference)
            .limit(1)
        ).first()
    vendor = client.get(f"/text/vendor/{database.vendor_id}").text
    assert re.search(r"^## Databases \([1-9]\d*\)$", vendor, re.MULTILINE)
    row = next(
        line for line in vendor.splitlines() if f"/{database.api_reference}.md" in line
    )
    assert server.api_reference in [c.strip() for c in row.split("|")]
    compare = client.get(
        "/text/databases/compare",
        params={"database": f"{database.vendor_id}/{database.api_reference}"},
    ).text
    assert re.search(
        rf"^\| Underlying server +\| {re.escape(server.api_reference)} ",
        compare,
        re.MULTILINE,
    )


def test_database_prices_only_active():
    with session.sessionmaker as db:
        database = db.exec(
            select(Database).where(Database.status == Status.INACTIVE).limit(1)
        ).first()
    path = f"/database/{database.vendor_id}/{database.database_id}/prices"
    active = client.get(path).json()
    all_prices = client.get(path, params={"only_active": False}).json()
    assert all(p["status"] == "active" for p in active)
    assert len(all_prices) >= len(active)


def _first_table(text):
    """The rows of the first table of a page as dicts."""
    header, _, *rows = [
        [c.strip() for c in line.split("|")[1:-1]]
        for line in text.splitlines()
        if line.startswith("|")
    ]
    return [dict(zip(header, row, strict=True)) for row in rows]


def test_vendors_page():
    response = client.get("/text/vendors")
    assert response.status_code == 200
    assert (
        response.headers["link"] == '<https://sparecores.com/vendors>; rel="canonical"'
    )
    vendors = {v["Vendor ID"]: v for v in _first_table(response.text)}
    with session.sessionmaker as db:
        vendor_ids = db.exec(
            select(Vendor.vendor_id).where(Vendor.status != Status.ARCHIVED)
        ).all()
        servers = db.exec(
            select(ServerPrice.server_id)
            .where(ServerPrice.vendor_id == "hcloud")
            .where(ServerPrice.status == Status.ACTIVE)
            .distinct()
        ).all()
    assert set(vendors) == set(vendor_ids)
    assert vendors["hcloud"]["Servers"] == str(len(servers))
    assert "ISO 27001" in vendors["hcloud"]["Compliance"]
    assert vendors["hcloud"]["Page"] == "https://sparecores.com/vendor/hcloud.md"


def test_regions_page():
    response = client.get("/text/regions")
    assert response.status_code == 200
    assert (
        response.headers["link"] == '<https://sparecores.com/regions>; rel="canonical"'
    )
    regions = _first_table(response.text)
    with session.sessionmaker as db:
        expected = db.exec(
            select(Region.vendor_id, Region.api_reference).where(
                Region.status != Status.ARCHIVED
            )
        ).all()
    assert sorted((r["Vendor"], r["API reference"]) for r in regions) == sorted(
        (vendor_id, reference) for vendor_id, reference in expected
    )
    # the same numbers as on the page of the vendor
    vendor = client.get("/text/vendor/hcloud").text.split("## Regions")[1]
    assert [
        {k: v for k, v in r.items() if k != "Vendor"}
        for r in regions
        if r["Vendor"] == "hcloud"
    ] == _first_table(vendor.split("\n## ")[0])


def test_vendor_page():
    response = client.get("/text/vendor/hcloud")
    assert response.status_code == 200
    text = response.text
    assert text.startswith("---\ntitle: ")
    assert "\n- Compliance: ISO 27001\n" in text
    assert re.search(r"^## Regions \(\d+\)$", text, re.MULTILINE)
    # the number of servers available in a region matches the server prices
    region = _first_table(text.split("## Regions")[1].split("\n## ")[0])[0]
    with session.sessionmaker as db:
        servers = db.exec(
            select(ServerPrice.server_id)
            .where(ServerPrice.vendor_id == "hcloud")
            .where(ServerPrice.region_id == region["Region ID"])
            .where(ServerPrice.status == Status.ACTIVE)
            .distinct()
        ).all()
    assert int(region["Servers"]) == len(servers) > 0
    assert re.fullmatch(r"-?\d+\.\d\d", region["Latitude"])
    assert re.search(r"^## Servers \(\d+\)$", text, re.MULTILINE)
    assert "https://sparecores.com/server/hcloud/" in text
    assert response.headers["link"].startswith("<https://sparecores.com/vendor/hcloud>")
    assert client.get("/text/vendor/no-such-vendor").status_code == 404


def test_server_list():
    response = client.get("/text/servers", params={"vcpus_min": 64, "limit": 5})
    assert response.status_code == 200
    rows = [line for line in response.text.splitlines() if line.startswith("| ")][2:]
    assert len(rows) == 5
    # the URL of the page is in the last column, so it doesn't break the alignment
    assert all(
        re.search(r"\| https://sparecores\.com/server/[^ ]+\.md +\|$", row)
        for row in rows
    )
    assert len({row.rindex("| https://") for row in rows}) == 1
    assert response.text.startswith("Showing 5 items")


@pytest.mark.parametrize("path", ["/text/servers", "/text/databases"])
@pytest.mark.parametrize("limit", [-1, 0, 1001])
def test_list_limit(path, limit):
    # -1 and 0 mean no limit in the searches
    assert client.get(path, params={"limit": limit}).status_code == 422


def test_database_list():
    response = client.get("/text/databases", params={"limit": 3})
    assert response.status_code == 200
    rows = [line for line in response.text.splitlines() if line.startswith("| ")][2:]
    assert len(rows) == 3
    assert all("| https://sparecores.com/database/" in row for row in rows)


# ---------------------------------------------------------------------------
# Compare pages
# ---------------------------------------------------------------------------


def test_compare_servers():
    response = client.get(
        "/text/servers/compare",
        params={"server": ["aws/m7g.2xlarge", "aws/m7g.xlarge", "aws/m7g.2xlarge"]},
    )
    assert response.status_code == 200
    assert "link" not in response.headers
    header = next(
        line for line in response.text.splitlines() if line.startswith("| Field")
    )
    # duplicates are dropped, the order is kept
    assert [c.strip() for c in header.split("|")[2:-1]] == [
        "aws/m7g.2xlarge",
        "aws/m7g.xlarge",
    ]
    assert "## Benchmarks" in response.text


def test_compare_servers_errors():
    unknown = client.get(
        "/text/servers/compare", params={"server": ["aws/m7g.2xlarge", "aws/nope"]}
    )
    assert unknown.status_code == 404
    assert unknown.text == "Unknown server(s): aws/nope"
    with session.sessionmaker as db:
        servers = db.exec(
            select(Server).where(Server.vendor_id == "aws").limit(11)
        ).all()
    too_many = client.get(
        "/text/servers/compare",
        params={"server": [f"aws/{s.server_id}" for s in servers]},
    )
    assert too_many.status_code == 422
    assert too_many.headers["content-type"].startswith("text/plain")
    assert client.get("/text/servers/compare").status_code == 422


def test_compare_databases():
    with session.sessionmaker as db:
        databases = db.exec(
            select(Database)
            .where(Database.vendor_id == "aws", Database.status == Status.ACTIVE)
            .order_by(func.random())
            .limit(2)
        ).all()
    response = client.get(
        "/text/databases/compare",
        params={"database": [f"aws/{d.api_reference}" for d in databases]},
    )
    assert response.status_code == 200
    assert "### Engine" in response.text


@pytest.mark.parametrize(
    "path,cost",
    [
        (SERVER, 3),
        ("/text/database/aws/x", 3),
        ("/text/vendor/aws", 5),
        ("/text/vendors", 3),
        ("/text/regions", 3),
        ("/text/servers", 5),
        ("/text/servers/compare", 10),
        ("/text/databases/compare", 10),
    ],
)
def test_rate_limit_costs(path, cost):
    from sc_keeper.rate_limit import CUSTOM_RATE_LIMIT_COSTS

    matched = next(
        c for prefix, c in CUSTOM_RATE_LIMIT_COSTS.items() if path.startswith(prefix)
    )
    assert matched == cost
