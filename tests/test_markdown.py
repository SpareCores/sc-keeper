"""Tests of the text pages (/text) and the server FAQ, on the live sc-data.

The data changes with every sc-data update, so these check the structure of the
pages, not their numbers.
"""

import re
from collections import Counter
from itertools import dropwhile, takewhile
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from sc_crawler.table_fields import (
    DatabaseHaStrategy,
    ResourceType,
    Status,
    TrafficDirection,
)
from sc_crawler.tables import (
    Benchmark,
    BenchmarkScore,
    Database,
    DatabasePrice,
    Region,
    Server,
    ServerDescription,
    ServerPrice,
    TrafficPrice,
    Vendor,
)
from sqlmodel import func, select

from sc_keeper.api import app
from sc_keeper.database import session
from sc_keeper.helpers import get_database_dicts, get_server_dicts
from sc_keeper.markdown.benchmark_tables import (
    EXCLUDED_BENCHMARKS,
    Resource,
    assign_benchmarks,
    render_benchmarks,
)
from sc_keeper.markdown.faq import Faq, Link
from sc_keeper.markdown.format import MAX_WIDTH, escape, front_matter, price, table
from sc_keeper.views import ServerExtra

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


def _has_active_price():
    return (
        select(ServerPrice.server_id)
        .where(ServerPrice.vendor_id == Server.vendor_id)
        .where(ServerPrice.server_id == Server.server_id)
        .where(ServerPrice.status == Status.ACTIVE)
        .exists()
    )


def test_inactive_server_page_shows_last_known_prices():
    has_price = (
        select(ServerPrice.server_id)
        .where(ServerPrice.vendor_id == Server.vendor_id)
        .where(ServerPrice.server_id == Server.server_id)
        .where(ServerPrice.status != Status.ARCHIVED)
    )
    has_description = (
        select(ServerDescription.server_id)
        .where(ServerDescription.vendor_id == Server.vendor_id)
        .where(ServerDescription.server_id == Server.server_id)
    )
    server = _first(
        select(Server)
        .where(Server.status == Status.INACTIVE)
        .where(has_price.exists(), ~has_description.exists())
        .where(~_has_active_price())
    )
    path = f"/server/{server.vendor_id}/{server.api_reference}"
    text = client.get(f"/text{path}").text
    assert "not available to order" in text
    assert "- Last known cheapest " in text
    assert "- Cheapest " not in text
    assert f"The {server.display_name} server is available" not in text
    # the JSON links work: the prices are not empty, and there is no description
    json_links = re.search(r"^- JSON: (.*)$", text, re.MULTILINE).group(1).split(", ")
    prices = next(link for link in json_links if "/prices" in link)
    assert client.get("/" + prices.split("/", 3)[3]).json()
    assert not any(link.endswith("/descriptions") for link in json_links)


def test_inbound_traffic_is_free():
    """As the pages say (INBOUND_TRAFFIC_NOTE)."""
    charged = _first(
        select(TrafficPrice)
        .where(TrafficPrice.direction == TrafficDirection.IN)
        .where(TrafficPrice.status == Status.ACTIVE)
        .where(TrafficPrice.price > 0)
    )
    assert charged is None


def test_monthly_price_is_the_same_as_in_the_api():
    """The monthly cap of hcloud is not 730 times the rounded hourly price."""
    for server in client.get(
        "/servers", params={"vendor": "hcloud", "limit": 3}
    ).json():
        text = client.get(f"/text/server/hcloud/{server['api_reference']}").text
        monthly = re.search(r"^- Cheapest monthly price: (\S+)", text, re.MULTILINE)
        assert monthly.group(1) == price(server["min_price_ondemand_monthly"])


def test_efficiency_tells_the_price_used():
    text = client.get(SERVER).text
    line = re.search(r"^- \$ Efficiency .*$", text, re.MULTILINE).group()
    # best price first
    assert re.search(r": \d+ at the cheapest spot price, \d+ at the .* on-demand", line)
    assert "| $ Efficiency |" in text
    assert "usually the spot price" in text


def test_disks_are_grouped():
    text = client.get("/text/server/alicloud/ecs.d1.2xlarge").text
    assert re.search(r"^- Storages: 4x \d+ GB hdd", text, re.MULTILINE)


def test_shared_benchmark_text_is_shown_once():
    text = client.get(SERVER).text
    assert text.count("using a static HTTP server") == 1
    assert text.count("A weighted average (geometric mean)") == 1
    assert text.count("Effects multiply") == 1
    assert text.count("The score is calibrated against a baseline score") == 1


def test_server_without_active_prices_is_not_available():
    """The prices tell if a server can be ordered, whatever its status says."""
    any_price = (
        select(ServerPrice.server_id)
        .where(ServerPrice.vendor_id == Server.vendor_id)
        .where(ServerPrice.server_id == Server.server_id)
    )
    server = _first(
        select(Server)
        .where(Server.status == Status.ACTIVE)
        .where(~_has_active_price())
        .where(any_price.exists())
    )
    if server is None:
        pytest.skip("no active server with only inactive prices in this sc-data")
    faqs = client.get(f"/server/{server.vendor_id}/{server.api_reference}/faq").json()
    price = next(faq for faq in faqs if faq["id"] == "price")["answer"]
    assert "currently not available to order" in price


@pytest.mark.parametrize(
    "status,note,price_note,regions_note",
    [
        (
            Status.RETIRED,
            "new ones cannot be ordered, the prices are for those still running",
            "but there are still prices for the customers running them",
            "cannot be ordered anymore, but still has prices in",
        ),
        (
            Status.INACTIVE,
            "currently not available to order, although prices are still published",
            "although their prices are still published",
            "currently cannot be ordered, but still has prices in",
        ),
    ],
)
def test_server_with_prices_that_cannot_be_ordered(
    status, note, price_note, regions_note
):
    """Retired servers still have prices for a while, for the customers running them, and
    inactive ones might be available again."""
    server = _first(
        select(Server).where(Server.status == status).where(_has_active_price())
    )
    if server is None:
        pytest.skip(f"no {status.value} server with active prices in this sc-data")
    path = f"/server/{server.vendor_id}/{server.api_reference}"
    text = client.get(f"/text{path}").text
    assert f"- Status: {status.value} ({note})\n" in text
    assert re.search(r"^- Cheapest ", text, re.MULTILINE)
    faqs = {f["id"]: f["answer"] for f in client.get(f"{path}/faq").json()}
    assert price_note in faqs["price"]
    assert regions_note in faqs["regions"]


def test_block_storage_is_mentioned_only_if_it_can_be_attached():
    for condition, expected in (
        (func.json_array_length(Server.compatible_storage_ids) > 0, True),
        (func.json_array_length(Server.compatible_storage_ids) == 0, False),
    ):
        server = _first(
            select(Server).where(condition, Server.status != Status.ARCHIVED)
        )
        path = f"/server/{server.vendor_id}/{server.api_reference}/faq"
        specs = next(f["answer"] for f in client.get(path).json() if f["id"] == "specs")
        assert ("Additional block storage can be attached" in specs) == expected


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
    # the text page lists the similar servers in tables instead
    text = client.get(SERVER).text
    for faq in faqs:
        assert (faq["question"] in text) == (faq["id"] not in ("family", "similar"))


def test_server_faq_similar_performance():
    def similar(server):
        faqs = client.get(f"/server/{server.vendor_id}/{server.api_reference}/faq")
        return next(f["answer"] for f in faqs.json() if f["id"] == "similar")

    with_score = _first(
        select(Server)
        .join(
            ServerExtra,
            (Server.vendor_id == ServerExtra.vendor_id)
            & (Server.server_id == ServerExtra.server_id),
        )
        .where(Server.status == Status.ACTIVE, ServerExtra.score.isnot(None))
    )
    without_score = _first(
        select(Server)
        .join(
            ServerExtra,
            (Server.vendor_id == ServerExtra.vendor_id)
            & (Server.server_id == ServerExtra.server_id),
        )
        .where(Server.status == Status.ACTIVE, ServerExtra.score.is_(None))
    )
    assert "closest performance, measured by the multi-core SCore" in similar(
        with_score
    )
    assert "similar specs" in similar(without_score)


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


def test_long_families_are_limited_to_the_closest_sizes():
    """A server with a few other sizes in its series falls back to its family."""
    with session.sessionmaker as db:
        servers = db.exec(
            select(Server.vendor_id, Server.family, Server.series, Server.api_reference)
            .where(Server.status == Status.ACTIVE)
            .where(Server.family.isnot(None), Server.series.isnot(None))
        ).all()
    families = Counter((s.vendor_id, s.family) for s in servers)
    series = Counter((s.vendor_id, s.series) for s in servers)
    server = next(
        s
        for s in servers
        if series[s.vendor_id, s.series] <= 3 and families[s.vendor_id, s.family] > 50
    )
    path = f"/server/{server.vendor_id}/{server.api_reference}"
    text = client.get(f"/text{path}").text
    others = re.search(r"^The closest 25 in size of the (\d+)\.$", text, re.MULTILINE)
    # the family might have servers without a series too
    assert int(others.group(1)) >= families[server.vendor_id, server.family] - 1
    faqs = client.get(f"{path}/faq").json()
    answer = next(f["answer_html"] for f in faqs if f["id"] == "family")
    assert f"{others.group(1)} other sizes, the closest 25 in size being" in answer
    assert answer.count("<a ") == 25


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


def test_database_prices_without_ha():
    found = _first(
        select(DatabasePrice)
        .where(DatabasePrice.status == Status.ACTIVE)
        .where(DatabasePrice.ha_strategy == DatabaseHaStrategy.NONE)
    )
    database = f"{found.vendor_id}/{found.database_id}"
    for page in (
        client.get(f"/text/database/{database}").text,
        client.get("/text/databases/compare", params={"database": database}).text,
    ):
        assert "no HA $/hour" in page
        assert "none $/hour" not in page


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


def test_database_page_shows_the_exact_sla_and_retirement_date():
    database = _first(select(Database).where(Database.sla > 99.99))
    text = client.get(
        f"/text/database/{database.vendor_id}/{database.api_reference}"
    ).text
    assert f"- SLA: {database.sla}%\n" in text
    database = _first(select(Database).where(Database.retirement_date.isnot(None)))
    path = f"{database.vendor_id}/{database.api_reference}"
    retirement = str(database.retirement_date)
    assert (
        f"- Retirement date: {retirement}" in client.get(f"/text/database/{path}").text
    )
    compare = client.get("/text/databases/compare", params={"database": path}).text
    assert re.search(rf"^\| Retirement date +\| {retirement}", compare, re.MULTILINE)


def _unavailable_database():
    """A database with last known prices only."""
    has_active_price = (
        select(DatabasePrice.database_id)
        .where(DatabasePrice.vendor_id == Database.vendor_id)
        .where(DatabasePrice.database_id == Database.database_id)
        .where(DatabasePrice.status == Status.ACTIVE)
    )
    has_inactive_price = (
        select(DatabasePrice.database_id)
        .where(DatabasePrice.vendor_id == Database.vendor_id)
        .where(DatabasePrice.database_id == Database.database_id)
        .where(DatabasePrice.status == Status.INACTIVE)
    )
    return _first(
        select(Database)
        .where(Database.status != Status.ARCHIVED)
        .where(~has_active_price.exists(), has_inactive_price.exists())
    )


def test_database_prices_only_active():
    database = _unavailable_database()
    path = f"/database/{database.vendor_id}/{database.database_id}/prices"
    assert client.get(path).json() == []
    prices = client.get(path, params={"only_active": False}).json()
    assert prices
    assert all(p["status"] != "active" for p in prices)


def test_compare_databases_shows_current_prices_only():
    unavailable = _unavailable_database()
    available = _first(
        select(DatabasePrice).where(DatabasePrice.status == Status.ACTIVE)
    )
    ids = [f"{d.vendor_id}/{d.database_id}" for d in (unavailable, available)]
    text = client.get("/text/databases/compare", params={"database": ids}).text
    rows = _first_table(text.split("### Prices")[1])
    assert rows
    for row in rows:
        _, unavailable_price, available_price = row.values()
        assert unavailable_price == "-"
        assert float(available_price) > 0


def _first_table(text):
    """The rows of the first table of a page as dicts."""
    lines = dropwhile(lambda line: not line.startswith("|"), text.splitlines())
    header, _, *rows = [
        [c.strip() for c in line.split("|")[1:-1]]
        for line in takewhile(lambda line: line.startswith("|"), lines)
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
    # retired servers and databases are not available, even if they still have prices
    for name, table_name in (("Servers", "servers"), ("Databases", "databases")):
        for vendor_id, vendor in vendors.items():
            response = client.get(
                f"/{table_name}",
                params={
                    "vendor": vendor_id,
                    "limit": 1,
                    "add_total_count_header": True,
                },
            )
            assert vendor[name] == response.headers["X-Total-Count"], vendor_id
    # the same number of zones as in the table of the regions
    regions = _first_table(client.get("/text/regions").text)
    for vendor_id, vendor in vendors.items():
        zones = [int(r["Zones"]) for r in regions if r["Vendor"] == vendor_id]
        assert int(vendor["Zones"]) == sum(zones), vendor_id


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
    lines = response.text.splitlines()
    assert lines[0] == "## Servers"
    assert lines[2:5] == [
        "- Filters: `vcpus_min=64`, `only_orderable=true` (default)",
        "- Order: `min_price`, asc",
        "- Results: 5 on page 1; use `limit` (max. 1000) and `page` for more",
    ]


def test_list_describes_the_search():
    params = {
        "vendor": ["aws", "hcloud"],
        "best_price_allocation": "ONDEMAND_ONLY",
        "order_by": "score",
        "order_dir": "desc",
        "add_total_count_header": True,
        "unknown": "not a filter",
        "limit": 5,
    }
    response = client.get("/text/servers", params=params)
    text = response.text
    total = client.get("/servers", params=params).headers["X-Total-Count"]
    assert response.headers["X-Total-Count"] == total
    assert "`vendor=aws`, `vendor=hcloud`, `best_price_allocation=" in text
    assert "- Order: `score`, desc" in text
    assert f"- Results: 5 on page 1, {total} in total" in text
    assert "not a filter" not in text
    assert "divided by the cheapest hourly on-demand price in USD" in text


def test_list_tells_the_extra_costs_in_the_prices():
    params = {"monthly_outbound_traffic": 1000, "extra_storage_size": 500, "limit": 1}
    note = "the selected outbound traffic and the selected extra storage"
    servers = client.get("/text/servers", params=params).text
    assert f"- Prices: include the cost of {note}\n" in servers
    storage = "Storage might be billed separately"
    databases = client.get("/text/databases", params={"extra_storage_size": 500}).text
    assert "- Prices: include the cost of the selected extra storage\n" in databases
    assert storage not in databases
    databases = client.get("/text/databases", params={"extra_storage_size": 0}).text
    assert "- Prices: " not in databases
    assert storage in databases


@pytest.mark.parametrize(
    "path,benchmark",
    [
        ("/text/servers", "stress_ng:bestn"),
        ("/text/databases", "pgbench:heavy_read_only:peak"),
    ],
)
def test_list_shows_the_selected_benchmark(path, benchmark):
    params = {
        "benchmark_id": benchmark,
        "order_by": "selected_benchmark_score",
        "order_dir": "desc",
        "limit": 5,
    }
    rows = _first_table(client.get(path, params=params).text)
    scores = [float(row[benchmark]) for row in rows]
    assert len(scores) == 5
    assert scores == sorted(scores, reverse=True)
    assert all(float(row[f"{benchmark} per USD (best price)"]) > 0 for row in rows)


def test_server_list_ordered_by_monthly_price():
    params = {"best_price_allocation": "MONTHLY", "vendor": "hcloud"}
    rows = _first_table(client.get("/text/servers", params=params).text)
    prices = [float(row["On-demand $/month"]) for row in rows]
    assert prices == sorted(prices)


def test_unordered_list():
    text = client.get("/text/servers", params={"order_by": ""}).text
    assert "\n- Order: none\n" in text


def test_list_describes_the_default_filter_only_when_used():
    text = client.get("/text/databases", params={"only_orderable": False}).text
    assert "- Filters: `only_orderable=false`\n" in text


@pytest.mark.parametrize("path", ["/text/servers", "/text/databases"])
@pytest.mark.parametrize("params", [{"currency": "EUR"}, {"page": 0}, {"page": -1}])
def test_list_refuses_other_currencies_and_invalid_pages(path, params):
    assert client.get(path, params=params).status_code == 422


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
    for version in ("best price", "on-demand", "spot"):
        assert f"| $ Efficiency ({version})" in response.text
    # why a score is lower than expected, e.g. a missing component
    assert "- aws/m7g.2xlarge, LLM Inference: penalized: " in response.text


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


def test_compare_servers_dropped_by_a_data_update():
    """The lookup of the names is cached, so it might have servers not in the database."""
    dropped = {"server_id": "dropped"}
    with patch.dict(get_server_dicts()["aws"], dropped=dropped):
        response = client.get(
            "/text/servers/compare", params={"server": ["aws/m7g.large", "aws/dropped"]}
        )
    assert response.status_code == 404
    assert response.text == "Unknown server(s): aws/dropped"


def test_database_dropped_by_a_data_update():
    with patch.dict(get_database_dicts()["aws"], dropped={"database_id": "dropped"}):
        for path in (
            "/text/database/aws/dropped",
            "/text/databases/compare?database=aws/dropped",
        ):
            response = client.get(path)
            assert response.status_code == 404
            assert response.text == "Database not found"


def test_validation_errors_are_shown_once():
    response = client.get("/text/servers", params={"limit": "x"})
    assert response.status_code == 422
    assert response.text.startswith("query.limit: ")
    assert len(response.text.splitlines()) == 1


def test_compare_databases():
    with session.sessionmaker as db:
        databases = db.exec(
            select(Database)
            .where(Database.vendor_id == "aws", Database.status == Status.ACTIVE)
            .order_by(Database.database_id)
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
