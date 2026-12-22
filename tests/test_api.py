from collections import ChainMap
from json import dumps
from statistics import stdev
from time import time

import pytest
from fastapi.testclient import TestClient
from sc_crawler.table_fields import Allocation, Status
from sc_crawler.tables import Server, ServerPrice
from sqlalchemy.engine import Engine
from sqlmodel import func, select

from sc_keeper import api
from sc_keeper.api import app
from sc_keeper.database import DataVersion, get_db, session

client = TestClient(app)


def params_id_func(param):
    """Used to convert param1, param2 etc nodeids to human-readable ids."""
    return dumps(param, sort_keys=True, separators=(",", ":"))


def bool_total_header(b):
    return {"add_total_count_header": b}


def test_healthcheck():
    response = client.get("/healthcheck")
    assert response.status_code == 200
    # updated recently
    assert response.json()["database_last_updated"] > time() - 60
    assert response.json()["database_last_updated"] < time()
    # only overlaid with the GitHub version at Docker build time
    assert response.json()["inspector_rules"] == "pypi"


def test_debug():
    response = client.get("/debug")
    assert response.status_code == 200
    data = response.json()
    assert "stress_ng" in data["benchmark_families"]
    aws = next(v for v in data["vendors"] if v["vendor_id"] == "aws")
    assert aws["all"] == aws["active"] + aws["inactive"]
    assert aws["active"] == aws["evaluated"] + aws["missing"]
    server = next(s for s in data["servers"] if s["server_id"] == "t3.nano")
    assert server["has_benchmarks"] and server["benchmarks"]["stress_ng"]
    # built once per data version, then served from memory
    response = client.get("/debug")
    assert response.json() == data
    assert response.elapsed.total_seconds() < 0.1


def test_benchmark_configs():
    response = client.get("/benchmark_configs")
    assert response.status_code == 200
    data = response.json()
    benchmark_ids = {item["benchmark_id"] for item in data}
    assert {"stress_ng:best1", "stress_ng:bestn"} <= benchmark_ids
    # only the best* scores from the stress-ng benchmarks
    assert not any(
        b.startswith("stress_ng:") and not b.startswith("stress_ng:best")
        for b in benchmark_ids
    )
    # built once per data version, then served from memory
    response = client.get("/benchmark_configs")
    assert response.json() == data
    assert response.elapsed.total_seconds() < 0.1


def test_benchmark_configs_cache_per_data_version(monkeypatch):
    client.get("/benchmark_configs")
    current = session.version
    assert list(api._benchmark_configs_cache) == [current.cache_key]
    # a new data version (on the same file) is served from a new cache entry
    new = DataVersion(hash="another", published_at=None, engine=current.engine)
    monkeypatch.setattr(session, "version", new)
    response = client.get("/benchmark_configs")
    assert response.status_code == 200
    assert list(api._benchmark_configs_cache) == [new.cache_key]
    # keyed without the engine, so the cache never keeps an engine alive
    assert not any(isinstance(part, Engine) for part in new.cache_key)


def test_stats():
    def stats(**params):
        response = client.get("/stats", params=params)
        assert response.status_code == 200
        return response.json()

    everything = stats()
    azure = stats(vendor="azure")
    aws = stats(vendor="aws")
    both = stats(vendor=["azure", "aws"])
    azure_active = stats(vendor="azure", only_active=True)
    assert azure["total_vendors"] == 1
    for key, total in everything.items():
        assert azure[key] + aws[key] == both[key] <= total
        assert azure_active[key] <= azure[key]
    assert azure["total_benchmark_scores"] > 0
    # exact counts, so that broken status filters are caught too
    db = next(get_db())
    servers = select(func.count()).select_from(Server)
    not_archived = db.exec(servers.where(Server.status != Status.ARCHIVED)).one()
    assert everything["total_servers"] == not_archived < db.exec(servers).one()
    azure_servers = servers.where(Server.vendor_id == "azure")
    active = db.exec(azure_servers.where(Server.status == Status.ACTIVE)).one()
    assert azure_active["total_servers"] == active < azure["total_servers"]
    # only the requested tables are counted
    subset = stats(vendor="azure", tables=["zones", "servers"])
    assert subset == {k: azure[k] for k in ["total_zones", "total_servers"]}
    response = client.get("/stats", params={"tables": "unknown"})
    assert response.status_code == 422


test_general_params = [
    {},
    {"vendor": ["hcloud"]},
    {"vendor": ["hcloud", "gcp"]},
]

test_region_params = [
    {"green_energy": True},
]

test_servers_params = [
    *test_general_params,
    {"partial_name_or_id": "cx"},
    {"vcpus_min": 32},
    {"vcpus_max": 64},
    {"architecture": "x86_64"},
    {"cpu_manufacturer": ["AMD"]},
    {"cpu_family": ["EPYC"]},
    {"benchmark_score_stressng_cpu_min": 5e5},
    {"memory_min": 32000},
    {"compliance_framework": ["hipaa"]},
    {"storage_size": 100},
    {"storage_type": "ssd"},
    {"gpu_min": 0.25},
    {"gpu_min": 1},
    {"gpu_memory_min": 1},
    {"gpu_memory_total": 128},
    {"gpu_manufacturer": ["NVIDIA"]},
    {"gpu_family": ["Turing"]},
    {"gpu_model": ["A100"]},
    {"countries": ["DE"]},
    {"regions": ["us-west-2", "eu-central-1"]},
    {"vendor_regions": ["aws~us-west-2", "aws~eu-central-1"]},
    {"benchmark_id": "bogomips", "benchmark_score_min": 5000},
]

test_server_prices_params = (
    # selected benchmark params not supported by server_prices
    test_servers_params[:-1]
    + [
        {"price_max": 1},
        {"allocation": "spot"},
        *test_region_params,
    ]
)
# merge some params together for more complex queries
for mix in [
    [2, 4],
    [2, 4, 5],
    [3, 4, 5, 6, 10],
    list(range(1, len(test_server_prices_params))),
]:
    test_server_prices_params += [
        dict(ChainMap(*[test_server_prices_params[m] for m in mix]))
    ]

test_storage_prices_params = [
    *test_general_params,
    *test_region_params,
    {"storage_type": ["ssd"]},
    {"storage_min": 100},
]

test_traffic_prices_params = [
    {"direction": ["inbound", "outbound"]},
    *test_general_params,
    *test_region_params,
    {"direction": ["inbound"]},
]


@pytest.mark.parametrize(
    "totals", [False, True], ids=lambda t: params_id_func(bool_total_header(t))
)
@pytest.mark.parametrize("params", test_servers_params, ids=params_id_func)
def test_servers_with_params(params, totals):
    response = client.get("/servers", params=params | bool_total_header(totals))
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    if totals:
        # if params is empty, this is the full count
        if params == {}:
            global count
            count = int(response.headers["x-total-count"])
        else:
            # filtered list should have fewer items than full search
            assert int(response.headers["x-total-count"]) < count


@pytest.mark.parametrize(
    "totals", [False, True], ids=lambda t: params_id_func(bool_total_header(t))
)
@pytest.mark.parametrize("params", test_server_prices_params, ids=params_id_func)
def test_server_prices_with_params(params, totals):
    response = client.get("/server_prices", params=params | bool_total_header(totals))
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 2
    if totals:
        # if params is empty, this is the full count
        if params == {}:
            global count
            count = int(response.headers["x-total-count"])
        else:
            # filtered list should have fewer items than full search
            assert int(response.headers["x-total-count"]) < count


@pytest.mark.parametrize(
    "param",
    [
        "benchmark_score_stressng_cpu_min",
        "benchmark_score_per_price_stressng_cpu_min",
    ],
)
def test_server_prices_stressng_score_min_zero(param):
    """Zero is a valid lower bound: drops the prices of servers without SCore."""
    # a vendor with priced servers both with and without SCore
    params = {"vendor": ["oci"], "limit": -1, "add_total_count_header": True}

    def price_key(p):
        return (p["server_id"], p["region_id"], p["zone_id"], p["allocation"])

    all_prices = client.get("/server_prices", params=params).json()
    response = client.get("/server_prices", params=params | {param: 0})
    assert response.status_code == 200
    data = response.json()
    expected = {price_key(p) for p in all_prices if p["server"]["score"] is not None}
    assert expected
    assert len(expected) < len(all_prices)
    assert {price_key(p) for p in data} == expected
    assert int(response.headers["x-total-count"]) == len(data)


def test_server_prices_with_inactive():
    # only_active is True by default on /server_prices
    params = {"only_active": False}
    response = client.get(
        "/server_prices", params=params | {"add_total_count_header": True}
    )
    assert int(response.headers["x-total-count"]) > count


def test_server_v2():
    response = client.get("/v2/server/aws/t3.nano")
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    assert response.json()["vendor_id"]
    with pytest.raises(KeyError):
        assert response.json()["vendor"]


@pytest.mark.parametrize("currency", [None, "USD", "EUR"])
def test_server_prices(currency):
    response = client.get(
        "/server/aws/t3.nano/prices", params={"currency": currency} if currency else {}
    )
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    assert len(response.json()) > 10
    assert response.json()[1]["zone_id"]
    with pytest.raises(KeyError):
        assert response.json()[1]["zone"]
    if currency:
        assert response.json()[1]["currency"] == currency


def test_server_prices_monthly():
    with session.sessionmaker as db:
        capped = db.exec(
            select(ServerPrice)
            .where(ServerPrice.vendor_id == "hcloud")
            .where(ServerPrice.status == Status.ACTIVE)
            .where(ServerPrice.allocation == Allocation.ONDEMAND)
            .where(ServerPrice.price_monthly < ServerPrice.price * 730 * 0.99)
            .limit(1)
        ).one()
    path = f"/server/hcloud/{capped.server_id}/prices"
    prices = client.get(path, params={"currency": capped.currency}).json()
    price = next(
        p
        for p in prices
        if (p["region_id"], p["zone_id"], p["allocation"])
        == (capped.region_id, capped.zone_id, "ondemand")
    )
    assert price["price_monthly"] == capped.price_monthly
    # the monthly price is converted along with the hourly one
    converted = next(
        p
        for p in client.get(path, params={"currency": "HUF"}).json()
        if (p["region_id"], p["zone_id"], p["allocation"])
        == (capped.region_id, capped.zone_id, "ondemand")
    )
    assert converted["price_monthly"] / price["price_monthly"] == pytest.approx(
        converted["price"] / price["price"], rel=0.01
    )


def test_server_prices_monthly_is_for_ondemand():
    prices = client.get("/server/aws/t3.nano/prices").json()
    assert {p["allocation"] for p in prices} == {"ondemand", "spot"}
    for p in prices:
        assert (p["price_monthly"] is not None) == (p["allocation"] == "ondemand")


def test_server_benchmarks():
    response = client.get("/server/aws/t3.nano/benchmarks")
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    assert len(response.json()) > 10
    assert response.json()[1]["benchmark_id"]


def test_server_similar_family():
    response = client.get("/server/aws/t3.nano/similar_servers/family/3")
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    data = response.json()
    assert len(data) == 3
    for i in range(2):
        assert data[i]["server_id"]
        assert data[i]["vendor_id"] == data[2]["vendor_id"]
        assert data[i]["family"] == data[2]["family"]
        assert data[i]["server_id"] != data[2]["server_id"]


def test_server_similar_series():
    response = client.get("/server/aws/t3.nano/similar_servers/family/3")
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    data = response.json()
    assert len(data) == 3
    for server in data:
        assert server["vendor_id"] == "aws"
        assert server["series"] == "t3"


def test_server_similar_specs():
    response = client.get("/server/aws/t3.nano/similar_servers/specs/5")
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    data = response.json()
    assert len(data) == 5
    for i in range(5):
        assert data[i]["server_id"]


def test_server_similar_score():
    response = client.get("/server/aws/t3.nano/similar_servers/score/10")
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 1
    # make sure expected fields are (not) returned
    data = response.json()
    assert len(data) == 10
    for i in range(10):
        assert data[i]["server_id"]
        assert data[i]["score"]
    assert stdev([data[i]["score"] for i in range(10)]) < 100


@pytest.mark.parametrize("params", test_storage_prices_params)
def test_storage_prices_with_params(params):
    response = client.get("/storage_prices", params=params | {"limit": -1})
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 5
    # if params is empty, this is the full count
    if params == {}:
        global count
        count = len(response.json())
    else:
        # filtered list should have fewer items than full search
        assert len(response.json()) < count


@pytest.mark.parametrize("params", test_traffic_prices_params)
def test_traffic_prices_with_params(params):
    response = client.get("/traffic_prices", params=params | {"limit": -1})
    # expect OK status within a reasonable time
    assert response.status_code == 200
    assert response.elapsed.total_seconds() < 5
    # if params is empty, this is the full count
    if params == {"direction": ["inbound", "outbound"]}:
        global count
        count = len(response.json())
    else:
        # filtered list should have fewer items than full search
        assert len(response.json()) < count


def test_ping():
    """/ping is async and has no dependencies: it needs no thread of the pool that
    the other endpoints share."""
    import inspect

    from sc_keeper.routers.administrative import ping

    assert inspect.iscoroutinefunction(ping)
    assert not inspect.signature(ping).parameters
    response = client.get("/ping")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize("path", ["/ping/", "/regions/", "/table/vendor/"])
def test_no_trailing_slash_redirect(path):
    """A trailing slash is a 404, not a redirect built from the (maybe rewritten)
    Host header."""
    response = client.get(path, follow_redirects=False)
    assert response.status_code == 404
    assert "location" not in response.headers
    assert client.get(path.rstrip("/")).status_code == 200
