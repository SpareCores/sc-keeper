"""Unit tests for /servers endpoint focusing on response data correctness."""

import pytest
from fastapi.testclient import TestClient
from sc_crawler.table_fields import Allocation, Status
from sc_crawler.tables import Region, ServerPrice
from sqlmodel import select

from sc_keeper.api import app
from sc_keeper.database import session

client = TestClient(app)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_servers(**params):
    """Shortcut that returns parsed JSON list and the raw response."""
    resp = client.get("/servers", params=params)
    assert resp.status_code == 200
    return resp.json(), resp


# ---------------------------------------------------------------------------
# Basic response structure
# ---------------------------------------------------------------------------


class TestResponseStructure:
    def test_default_returns_list(self):
        data, _ = get_servers()
        assert isinstance(data, list)
        assert len(data) > 0

    def test_default_limit(self):
        data, _ = get_servers()
        assert len(data) <= 25

    def test_custom_limit(self):
        data, _ = get_servers(limit=5)
        assert len(data) <= 5

    def test_server_has_required_fields(self):
        data, _ = get_servers(limit=1)
        server = data[0]
        for field in [
            "vendor_id",
            "server_id",
            "vcpus",
            "memory_amount",
            "min_price",
            "vendor",
        ]:
            assert field in server, f"Missing field: {field}"

    def test_vendor_nested(self):
        data, _ = get_servers(limit=1)
        vendor = data[0]["vendor"]
        assert "vendor_id" in vendor
        assert "name" in vendor

    def test_no_price_breakdown_without_extras(self):
        """price_breakdown is always present on every response (part of ServerPKs)."""
        data, _ = get_servers(limit=1)
        assert "price_breakdown" in data[0]

    def test_price_breakdown_empty_without_extras(self):
        """Without traffic/storage params all traffic/storage breakdown fields should be zero."""
        data, _ = get_servers(limit=1)
        pb = data[0]["price_breakdown"]
        for field in [
            "traffic_hourly",
            "traffic_monthly",
            "extra_storage_hourly",
            "extra_storage_monthly",
        ]:
            assert (pb.get(field) or 0) == 0, f"Expected {field} to be 0 without extras"


# ---------------------------------------------------------------------------
# Ordering
# ---------------------------------------------------------------------------


class TestOrdering:
    def test_order_by_min_price_asc(self):
        data, _ = get_servers(limit=10, order_by="min_price", order_dir="asc")
        prices = [s["min_price"] for s in data if s["min_price"] is not None]
        assert prices == sorted(prices)

    def test_order_by_min_price_desc(self):
        data, _ = get_servers(limit=10, order_by="min_price", order_dir="desc")
        prices = [s["min_price"] for s in data if s["min_price"] is not None]
        assert prices == sorted(prices, reverse=True)

    def test_order_by_vcpus(self):
        data, _ = get_servers(limit=10, order_by="vcpus", order_dir="asc")
        vcpus = [s["vcpus"] for s in data]
        assert vcpus == sorted(vcpus)

    def test_order_by_memory(self):
        data, _ = get_servers(limit=10, order_by="memory_amount", order_dir="asc")
        mem = [s["memory_amount"] for s in data]
        assert mem == sorted(mem)


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


class TestFiltering:
    def test_vendor_filter(self):
        data, _ = get_servers(vendor=["aws"], limit=10)
        assert all(s["vendor_id"] == "aws" for s in data)

    def test_multi_vendor_filter(self):
        data, _ = get_servers(vendor=["aws", "hcloud"], limit=50)
        vendor_ids = {s["vendor_id"] for s in data}
        assert vendor_ids <= {"aws", "hcloud"}

    def test_vcpus_min(self):
        data, _ = get_servers(vcpus_min=8, limit=10)
        assert all(s["vcpus"] >= 8 for s in data)

    def test_vcpus_max(self):
        data, _ = get_servers(vcpus_max=4, limit=10)
        assert all(s["vcpus"] <= 4 for s in data)

    def test_vcpus_range(self):
        data, _ = get_servers(vcpus_min=4, vcpus_max=8, limit=10)
        assert all(4 <= s["vcpus"] <= 8 for s in data)

    def test_memory_min(self):
        data, _ = get_servers(memory_min=16, limit=10)
        assert data
        assert all(s["memory_amount"] >= 16 * 1024 for s in data)

    def test_architecture(self):
        data, _ = get_servers(architecture="arm64", limit=10)
        assert all(s["cpu_architecture"] == "arm64" for s in data)

    def test_cpu_flags_filter(self):
        data, _ = get_servers(limit=50, order_by="vcpus")
        sample = next((s for s in data if len(s.get("cpu_flags") or []) >= 2), None)
        assert sample is not None, "expected at least one server with 2+ cpu_flags"
        flag_a, flag_b = sample["cpu_flags"][:2]

        one, _ = get_servers(cpu_flags=[flag_a], limit=25)
        assert one
        assert all(flag_a in (s.get("cpu_flags") or []) for s in one)

        dup, _ = get_servers(cpu_flags=[flag_a, flag_a], limit=25)
        assert {s["server_id"] for s in dup} == {s["server_id"] for s in one}

        both, _ = get_servers(cpu_flags=[flag_a, flag_b], limit=25)
        assert both
        assert all(
            flag_a in (s.get("cpu_flags") or [])
            and flag_b in (s.get("cpu_flags") or [])
            for s in both
        )
        assert len(both) <= len(one)

    def test_categories_filter(self):
        def server_categories(s):
            resp = client.get(f"/server/{s['vendor_id']}/{s['server_id']}/descriptions")
            assert resp.status_code == 200
            return resp.json()["categories"]

        gpu, _ = get_servers(categories=["GPU Accelerated"], limit=10)
        assert gpu
        assert all("GPU Accelerated" in server_categories(s) for s in gpu)

        either, _ = get_servers(
            categories=["GPU Accelerated", "Burstable & Budget"], limit=25
        )
        assert either
        assert all(
            {"GPU Accelerated", "Burstable & Budget"} & set(server_categories(s))
            for s in either
        )
        _, gpu_resp = get_servers(
            categories=["GPU Accelerated"], add_total_count_header=True, limit=1
        )
        _, either_resp = get_servers(
            categories=["GPU Accelerated", "Burstable & Budget"],
            add_total_count_header=True,
            limit=1,
        )
        assert int(either_resp.headers["x-total-count"]) > int(
            gpu_resp.headers["x-total-count"]
        )

        resp = client.get("/servers", params={"categories": "No Such Category"})
        assert resp.status_code == 422

    def test_cpu_hyperthreading_filter(self):
        enabled, _ = get_servers(cpu_hyperthreading=True, limit=25)
        assert enabled
        for s in enabled:
            assert s["cpu_cores"] is not None
            assert s["vcpus"] > s["cpu_cores"]

        disabled, _ = get_servers(cpu_hyperthreading=False, limit=25)
        assert disabled
        for s in disabled:
            assert s["cpu_cores"] is not None
            assert s["vcpus"] == s["cpu_cores"]

    def test_partial_name_or_id(self):
        data, _ = get_servers(partial_name_or_id="t3", vendor=["aws"], limit=10)
        assert all(
            any(
                "t3" in (s.get(f) or "").lower()
                for f in ("server_id", "name", "api_reference", "display_name")
            )
            for s in data
        )

    def test_gpu_min(self):
        data, _ = get_servers(gpu_min=1, limit=10, order_by="vcpus")
        assert all(s["accelerator_count"] >= 1 for s in data)

    def test_gpu_max(self):
        data, _ = get_servers(gpu_min=1, gpu_max=2, limit=10, order_by="vcpus")
        assert data
        assert all(1 <= s["accelerator_count"] <= 2 for s in data)

    def test_gpu_max_zero(self):
        data, _ = get_servers(
            gpu_max=0, limit=25, order_by="accelerator_count", order_dir="desc"
        )
        assert data
        # servers with non-GPU accelerators have no GPUs
        assert all(
            s["accelerator_count"] == 0 or s["accelerator_type"] != "GPU" for s in data
        )

    @pytest.mark.parametrize(
        "params",
        [
            {"gpu_min": 1},
            {"gpu_memory_min": 1},
            {"gpu_memory_total": 1},
            {"gpu_manufacturer": ["NVIDIA"]},
        ],
    )
    def test_gpu_filters_only_gpus(self, params):
        data, _ = get_servers(**params, limit=100, order_by="vcpus")
        assert data
        assert all(s["accelerator_type"] == "GPU" for s in data)

    def test_gpu_min_excludes_non_gpus(self):
        data, _ = get_servers(gpu_min=1, accelerator_type=["NPU"], only_orderable=False)
        assert data == []

    def test_accelerator_type(self):
        data, _ = get_servers(accelerator_type=["NPU"], limit=100, only_orderable=False)
        assert data
        assert all(s["accelerator_type"] == "NPU" for s in data)

    def test_accelerator_min_includes_non_gpus(self):
        data, _ = get_servers(accelerator_min=1, limit=500, only_orderable=False)
        assert all(s["accelerator_count"] >= 1 for s in data)
        types = {s["accelerator_type"] for s in data}
        assert "GPU" in types
        assert types - {"GPU"}, "non-GPU accelerators should be included"

    def test_accelerator_max(self):
        data, _ = get_servers(
            accelerator_min=1, accelerator_max=2, limit=10, order_by="vcpus"
        )
        assert data
        assert all(1 <= s["accelerator_count"] <= 2 for s in data)

    def test_accelerator_max_zero(self):
        data, _ = get_servers(
            accelerator_max=0,
            limit=25,
            order_by="accelerator_count",
            order_dir="desc",
        )
        assert data
        assert all(s["accelerator_count"] == 0 for s in data)

    @pytest.mark.parametrize(
        "params",
        [
            {"asic_min": 1},
            {"asic_memory_min": 1},
            {"asic_memory_total": 1},
            {"asic_manufacturer": ["Google"]},
            {"asic_family": ["TPU"]},
        ],
    )
    def test_asic_filters_only_non_gpus(self, params):
        data, _ = get_servers(**params, limit=100, only_orderable=False)
        assert data
        assert all(
            s["accelerator_type"] is not None and s["accelerator_type"] != "GPU"
            for s in data
        )

    def test_asic_min_excludes_gpus(self):
        data, _ = get_servers(
            asic_min=1, accelerator_type=["GPU"], only_orderable=False
        )
        assert data == []

    def test_asic_max(self):
        data, _ = get_servers(asic_min=1, asic_max=4, limit=100, only_orderable=False)
        assert data
        assert all(1 <= s["accelerator_count"] <= 4 for s in data)

    def test_asic_max_zero(self):
        data, _ = get_servers(
            asic_max=0,
            limit=100,
            order_by="accelerator_count",
            order_dir="desc",
            only_orderable=False,
        )
        assert data
        # servers with GPUs (or unknown accelerator type) have no ASICs
        assert all(
            s["accelerator_count"] == 0 or s["accelerator_type"] in (None, "GPU")
            for s in data
        )

    def test_asic_manufacturer_rejects_gpu_only(self):
        resp = client.get("/servers", params={"asic_manufacturer": ["NVIDIA"]})
        assert resp.status_code == 422

    def test_accelerator_manufacturer_removed(self):
        # unknown query params are ignored, so no filtering happens
        _, filtered = get_servers(
            accelerator_manufacturer=["Google"], add_total_count_header=True
        )
        _, unfiltered = get_servers(add_total_count_header=True)
        assert filtered.headers["x-total-count"] == unfiltered.headers["x-total-count"]

    def test_inactive_vendor_regions_rejected(self):
        with session.sessionmaker as db:
            inactive = db.exec(
                select(Region).where(Region.status != Status.ACTIVE).limit(1)
            ).first()
        if inactive is None:
            pytest.skip("no inactive regions in the database")
        resp = client.get(
            "/servers",
            params={"vendor_regions": [inactive.vendor_id + "~" + inactive.region_id]},
        )
        assert resp.status_code == 422

    def test_gpu_manufacturer_rejects_non_gpu(self):
        resp = client.get("/servers", params={"gpu_manufacturer": ["Google"]})
        assert resp.status_code == 422

    def test_memory_max(self):
        data, _ = get_servers(
            memory_max=4, limit=10, order_by="memory_amount", order_dir="desc"
        )
        assert data
        assert all(s["memory_amount"] <= 4 * 1024 for s in data)

    def test_memory_range(self):
        data, _ = get_servers(memory_min=8, memory_max=16, limit=25)
        assert data
        assert all(8 * 1024 <= s["memory_amount"] <= 16 * 1024 for s in data)

    def test_memory_per_vcpu_min(self):
        data, _ = get_servers(memory_per_vcpu_min=8, limit=25)
        assert data
        assert all(s["memory_amount"] / s["vcpus"] >= 8 * 1024 for s in data)

    def test_memory_per_vcpu_max(self):
        data, _ = get_servers(memory_per_vcpu_max=2, limit=25)
        assert data
        assert all(s["memory_amount"] / s["vcpus"] <= 2 * 1024 for s in data)

    def test_memory_per_vcpu_range(self):
        data, _ = get_servers(memory_per_vcpu_min=4, memory_per_vcpu_max=4, limit=25)
        assert data
        assert all(s["memory_amount"] == 4 * 1024 * s["vcpus"] for s in data)

    def test_no_price_from_other_regions(self):
        """A server without a spot price in the selected region has none in the
        response either, even if it has one elsewhere."""
        with session.sessionmaker as db:
            spot = {
                (p.server_id, p.region_id)
                for p in db.exec(
                    select(ServerPrice.server_id, ServerPrice.region_id)
                    .where(ServerPrice.vendor_id == "alicloud")
                    .where(ServerPrice.allocation == Allocation.SPOT)
                    .where(ServerPrice.status == Status.ACTIVE)
                )
            }
        data, _ = get_servers(vendor_regions=["alicloud~eu-central-1"], limit=-1)
        with_spot = {
            server_id for server_id, region in spot if region == "eu-central-1"
        }
        elsewhere = {server_id for server_id, _ in spot} - with_spot
        assert elsewhere & {s["server_id"] for s in data}
        for server in data:
            has_spot = server["min_price_spot"] is not None
            assert has_spot == (server["server_id"] in with_spot)
            assert server["price_breakdown"]["compute_min_price"] is not None

    def test_countries_filter(self):
        """Country filter should reduce the result set compared to unfiltered."""
        _, baseline = get_servers(vendor=["aws"], limit=1, add_total_count_header=True)
        _, filtered = get_servers(
            vendor=["aws"], countries=["DE"], limit=1, add_total_count_header=True
        )
        assert int(filtered.headers["x-total-count"]) < int(
            baseline.headers["x-total-count"]
        )


# ---------------------------------------------------------------------------
# Selected benchmark filters
# ---------------------------------------------------------------------------


class TestBenchmarkFilters:
    benchmark_id = "stress_ng:bestn"

    def test_benchmark_score_max(self):
        data, _ = get_servers(
            benchmark_id=self.benchmark_id,
            benchmark_score_max=5000,
            order_by="selected_benchmark_score",
            order_dir="desc",
            limit=25,
        )
        assert data
        assert all(s["selected_benchmark_score"] <= 5000 for s in data)

    def test_benchmark_score_range(self):
        data, _ = get_servers(
            benchmark_id=self.benchmark_id,
            benchmark_score_min=2000,
            benchmark_score_max=5000,
            limit=25,
        )
        assert data
        assert all(2000 <= s["selected_benchmark_score"] <= 5000 for s in data)

    def test_benchmark_score_per_vcpu_min(self):
        data, _ = get_servers(
            benchmark_id=self.benchmark_id,
            benchmark_score_per_vcpu_min=1000,
            limit=25,
        )
        assert data
        assert all(s["selected_benchmark_score"] / s["vcpus"] >= 1000 for s in data)

    @pytest.mark.parametrize(
        "param",
        [
            "benchmark_score_min",
            "benchmark_score_max",
            "benchmark_score_per_price_min",
            "benchmark_score_per_vcpu_min",
        ],
    )
    @pytest.mark.parametrize("value", [0, 1])
    def test_benchmark_id_required(self, param, value):
        resp = client.get("/servers", params={param: value})
        assert resp.status_code == 400

    @pytest.mark.parametrize(
        "param",
        [
            "benchmark_score_min",
            "benchmark_score_per_price_min",
            "benchmark_score_per_vcpu_min",
        ],
    )
    def test_benchmark_score_min_zero(self, param):
        """Zero is a valid lower bound: drops servers without benchmark score."""
        params = {"benchmark_id": self.benchmark_id, "limit": -1}
        _, all_resp = get_servers(add_total_count_header=True, **params)
        data, filtered = get_servers(
            add_total_count_header=True, **{param: 0}, **params
        )
        assert data
        assert all(s["selected_benchmark_score"] is not None for s in data)
        assert len(data) < len(all_resp.json())
        assert int(filtered.headers["x-total-count"]) == len(data)

    @pytest.mark.parametrize(
        "param",
        [
            "benchmark_score_stressng_cpu_min",
            "benchmark_score_per_price_stressng_cpu_min",
        ],
    )
    def test_stressng_score_min_zero(self, param):
        """Zero is a valid lower bound: drops exactly the servers without SCore."""
        all_data, _ = get_servers(limit=-1)
        data, resp = get_servers(add_total_count_header=True, limit=-1, **{param: 0})
        expected = {
            (s["vendor_id"], s["server_id"]) for s in all_data if s["score"] is not None
        }
        assert expected
        assert len(expected) < len(all_data)
        assert {(s["vendor_id"], s["server_id"]) for s in data} == expected
        assert int(resp.headers["x-total-count"]) == len(data)

    def test_total_count_header(self):
        _, all_resp = get_servers(
            benchmark_id=self.benchmark_id, limit=1, add_total_count_header=True
        )
        _, filtered = get_servers(
            benchmark_id=self.benchmark_id,
            benchmark_score_per_vcpu_min=1000,
            limit=1,
            add_total_count_header=True,
        )
        assert int(filtered.headers["x-total-count"]) < int(
            all_resp.headers["x-total-count"]
        )


# ---------------------------------------------------------------------------
# Price filter
# ---------------------------------------------------------------------------


class TestPriceMax:
    def test_price_max(self):
        data, _ = get_servers(price_max=0.1, order_dir="desc", limit=25)
        assert data
        assert all(s["min_price"] <= 0.1 for s in data)

    @pytest.mark.parametrize("allocation", ["SPOT_ONLY", "ONDEMAND_ONLY"])
    def test_price_max_allocation(self, allocation):
        data, _ = get_servers(
            price_max=0.1,
            best_price_allocation=allocation,
            order_dir="desc",
            limit=25,
        )
        assert data
        assert all(s["min_price"] <= 0.1 for s in data)

    def test_price_max_monthly(self):
        data, _ = get_servers(
            price_max=50, best_price_allocation="MONTHLY", order_dir="desc", limit=25
        )
        assert data
        assert all(s["min_price"] <= 50 for s in data)

    def test_price_max_in_currency(self):
        data, _ = get_servers(price_max=0.1, currency="EUR", order_dir="desc", limit=25)
        assert data
        # allow for rounding after currency conversion
        assert all(s["min_price"] <= 0.1 + 1e-4 for s in data)

    def test_price_max_total_count(self):
        _, all_resp = get_servers(limit=1, add_total_count_header=True)
        _, filtered = get_servers(price_max=0.1, limit=1, add_total_count_header=True)
        assert int(filtered.headers["x-total-count"]) < int(
            all_resp.headers["x-total-count"]
        )


# ---------------------------------------------------------------------------
# Currency conversion
# ---------------------------------------------------------------------------


class TestCurrency:
    def test_default_currency_usd(self):
        data, _ = get_servers(limit=1)
        assert data[0].get("currency", "USD") == "USD"

    def test_eur_currency(self):
        data, _ = get_servers(limit=1, currency="EUR")
        # currency field is only present when conversion happens
        assert data[0].get("currency", "EUR") == "EUR"

    def test_different_prices_for_different_currencies(self):
        usd_data, _ = get_servers(
            vendor=["aws"], limit=1, order_dir="desc", currency="USD"
        )
        eur_data, _ = get_servers(
            vendor=["aws"], limit=1, order_dir="desc", currency="EUR"
        )
        # prices should differ after conversion (unless rate is exactly 1)
        if usd_data[0]["min_price"] and eur_data[0]["min_price"]:
            assert usd_data[0]["min_price"] != eur_data[0]["min_price"]


# ---------------------------------------------------------------------------
# Best price allocation
# ---------------------------------------------------------------------------


class TestBestPriceAllocation:
    def test_spot_only(self):
        data, _ = get_servers(best_price_allocation="SPOT_ONLY", limit=10)
        for s in data:
            if s["min_price_spot"] is not None:
                assert s["min_price"] == s["min_price_spot"]

    def test_ondemand_only(self):
        data, _ = get_servers(best_price_allocation="ONDEMAND_ONLY", limit=10)
        for s in data:
            if s["min_price_ondemand"] is not None:
                assert s["min_price"] == s["min_price_ondemand"]

    def test_monthly(self):
        data, _ = get_servers(best_price_allocation="MONTHLY", limit=10)
        for s in data:
            if s["min_price_ondemand_monthly"] is not None:
                assert s["min_price"] == s["min_price_ondemand_monthly"]


# ---------------------------------------------------------------------------
# Monthly outbound traffic - price_breakdown
# ---------------------------------------------------------------------------


class TestMonthlyOutboundTraffic:
    def test_price_breakdown_present(self):
        data, _ = get_servers(monthly_outbound_traffic=1000, limit=5)
        for s in data:
            assert "price_breakdown" in s
            pb = s["price_breakdown"]
            assert pb["traffic_monthly"] is not None
            assert pb["traffic_monthly"] >= 0

    def test_traffic_adds_to_price(self):
        """min_price with traffic should be >= min_price without traffic."""
        base, _ = get_servers(vendor=["hcloud"], limit=5, order_by="vcpus")
        with_traffic, _ = get_servers(
            vendor=["hcloud"], monthly_outbound_traffic=5000, limit=5, order_by="vcpus"
        )
        base_by_id = {s["server_id"]: s for s in base}
        traffic_by_id = {s["server_id"]: s for s in with_traffic}
        common_ids = base_by_id.keys() & traffic_by_id.keys()
        assert common_ids
        for server_id in common_ids:
            b = base_by_id[server_id]
            t = traffic_by_id[server_id]
            if b["min_price"] is not None and t["min_price"] is not None:
                assert t["min_price"] >= b["min_price"]

    def test_breakdown_components_sum_to_min_price(self):
        """min_price should equal compute price + traffic hourly + extra storage hourly."""
        data, _ = get_servers(monthly_outbound_traffic=1000, limit=10)
        for s in data:
            pb = s["price_breakdown"]
            if s["min_price"] is not None and pb["compute_min_price"] is not None:
                expected = (
                    (pb["compute_min_price"] or 0)
                    + (pb["traffic_hourly"] or 0)
                    + (pb["extra_storage_hourly"] or 0)
                )
                assert abs(s["min_price"] - expected) < 0.001

    def test_zero_traffic_cost_without_param(self):
        """Without monthly_outbound_traffic, traffic_hourly and traffic_monthly should be 0."""
        data, _ = get_servers(limit=5)
        for s in data:
            pb = s["price_breakdown"]
            assert (pb.get("traffic_hourly") or 0) == 0
            assert (pb.get("traffic_monthly") or 0) == 0

    def test_traffic_monthly_is_hourly_times_730(self):
        """traffic_hourly should equal traffic_monthly / 730 (within rounding)."""
        data, _ = get_servers(
            monthly_outbound_traffic=1000, limit=10, best_price_allocation="ANY"
        )
        for s in data:
            pb = s["price_breakdown"]
            if pb.get("traffic_hourly") and pb.get("traffic_monthly"):
                assert abs(pb["traffic_hourly"] - pb["traffic_monthly"] / 730) < 0.0001


# ---------------------------------------------------------------------------
# Extra storage - price_breakdown
# ---------------------------------------------------------------------------


class TestExtraStorage:
    def test_price_breakdown_present(self):
        data, _ = get_servers(extra_storage_size=200, limit=5)
        for s in data:
            assert "price_breakdown" in s
            pb = s["price_breakdown"]
            assert pb["extra_storage_monthly"] is not None

    def test_no_extra_cost_when_builtin_exceeds(self):
        """Servers with storage >= extra_storage_size should have 0 extra storage cost."""
        data, _ = get_servers(extra_storage_size=10, limit=20)
        for s in data:
            pb = s["price_breakdown"]
            if s.get("storage_size") and s["storage_size"] >= 10:
                assert pb["extra_storage_monthly"] == 0

    def test_storage_adds_to_price(self):
        """min_price with extra storage should be >= min_price without."""
        base, _ = get_servers(vendor=["hcloud"], limit=5, order_by="vcpus")
        with_storage, _ = get_servers(
            vendor=["hcloud"], extra_storage_size=500, limit=5, order_by="vcpus"
        )
        base_by_id = {s["server_id"]: s for s in base}
        storage_by_id = {s["server_id"]: s for s in with_storage}
        common_ids = base_by_id.keys() & storage_by_id.keys()
        assert common_ids
        for server_id in common_ids:
            b = base_by_id[server_id]
            s = storage_by_id[server_id]
            if b["min_price"] is not None and s["min_price"] is not None:
                assert s["min_price"] >= b["min_price"]

    def test_storage_type_filter(self):
        """Filtering by storage type should still return valid breakdown."""
        data, _ = get_servers(
            extra_storage_size=200, extra_storage_type=["ssd"], limit=5
        )
        for s in data:
            assert "price_breakdown" in s


# ---------------------------------------------------------------------------
# Combined traffic + storage
# ---------------------------------------------------------------------------


class TestCombinedExtras:
    def test_both_extras_present(self):
        data, _ = get_servers(
            monthly_outbound_traffic=1000, extra_storage_size=200, limit=5
        )
        for s in data:
            pb = s["price_breakdown"]
            assert pb["traffic_monthly"] is not None
            assert pb["extra_storage_monthly"] is not None

    def test_total_equals_sum_of_parts_monthly(self):
        """min_price_ondemand_monthly should equal compute monthly + traffic monthly + extra storage monthly."""
        data, _ = get_servers(
            monthly_outbound_traffic=1000,
            extra_storage_size=200,
            best_price_allocation="MONTHLY",
            limit=10,
        )
        for s in data:
            pb = s["price_breakdown"]
            if (
                s["min_price"] is not None
                and pb["compute_min_price_ondemand_monthly"] is not None
            ):
                expected = (
                    (pb["compute_min_price_ondemand_monthly"] or 0)
                    + (pb["traffic_monthly"] or 0)
                    + (pb["extra_storage_monthly"] or 0)
                )
                assert abs(s["min_price"] - expected) < 0.02

    def test_min_price_equals_compute_plus_extras_hourly(self):
        """For hourly allocations, min_price should equal compute + traffic + extra storage hourly."""
        data, _ = get_servers(
            monthly_outbound_traffic=500,
            extra_storage_size=100,
            best_price_allocation="ANY",
            limit=10,
        )
        for s in data:
            pb = s["price_breakdown"]
            if s["min_price"] is not None and pb["compute_min_price"] is not None:
                expected = (
                    (pb["compute_min_price"] or 0)
                    + (pb["traffic_hourly"] or 0)
                    + (pb["extra_storage_hourly"] or 0)
                )
                assert abs(s["min_price"] - expected) < 0.001


# ---------------------------------------------------------------------------
# Monthly inbound traffic - price_breakdown
# ---------------------------------------------------------------------------


class TestMonthlyInboundTraffic:
    def test_price_breakdown_present(self):
        data, _ = get_servers(monthly_inbound_traffic=1000, limit=5)
        for s in data:
            pb = s["price_breakdown"]
            assert pb["traffic_inbound_monthly"] is not None
            assert pb["traffic_inbound_monthly"] >= 0

    def test_inbound_traffic_adds_to_price(self):
        """min_price with inbound traffic should be >= min_price without."""
        base, _ = get_servers(vendor=["hcloud"], limit=5, order_by="vcpus")
        with_traffic, _ = get_servers(
            vendor=["hcloud"], monthly_inbound_traffic=5000, limit=5, order_by="vcpus"
        )
        base_by_id = {s["server_id"]: s for s in base}
        traffic_by_id = {s["server_id"]: s for s in with_traffic}
        common_ids = base_by_id.keys() & traffic_by_id.keys()
        assert common_ids
        for server_id in common_ids:
            b = base_by_id[server_id]
            t = traffic_by_id[server_id]
            if b["min_price"] is not None and t["min_price"] is not None:
                assert t["min_price"] >= b["min_price"]

    def test_zero_inbound_cost_without_param(self):
        data, _ = get_servers(limit=5)
        for s in data:
            pb = s["price_breakdown"]
            assert (pb.get("traffic_inbound_hourly") or 0) == 0
            assert (pb.get("traffic_inbound_monthly") or 0) == 0

    def test_inbound_monthly_is_hourly_times_730(self):
        data, _ = get_servers(monthly_inbound_traffic=1000, limit=10)
        for s in data:
            pb = s["price_breakdown"]
            if pb.get("traffic_inbound_hourly") and pb.get("traffic_inbound_monthly"):
                assert (
                    abs(
                        pb["traffic_inbound_hourly"]
                        - pb["traffic_inbound_monthly"] / 730
                    )
                    < 0.0001
                )


# ---------------------------------------------------------------------------
# price_breakdown field relationships
# ---------------------------------------------------------------------------


class TestPriceBreakdownFieldRelationships:
    def test_traffic_hourly_equals_inbound_plus_outbound(self):
        """traffic_hourly should equal traffic_inbound_hourly + traffic_outbound_hourly."""
        data, _ = get_servers(
            monthly_inbound_traffic=500, monthly_outbound_traffic=1000, limit=10
        )
        for s in data:
            pb = s["price_breakdown"]
            inbound = pb.get("traffic_inbound_hourly") or 0
            outbound = pb.get("traffic_outbound_hourly") or 0
            total = pb.get("traffic_hourly") or 0
            assert abs(total - (inbound + outbound)) < 1e-6

    def test_traffic_monthly_equals_inbound_plus_outbound(self):
        """traffic_monthly should equal traffic_inbound_monthly + traffic_outbound_monthly."""
        data, _ = get_servers(
            monthly_inbound_traffic=500, monthly_outbound_traffic=1000, limit=10
        )
        for s in data:
            pb = s["price_breakdown"]
            inbound = pb.get("traffic_inbound_monthly") or 0
            outbound = pb.get("traffic_outbound_monthly") or 0
            total = pb.get("traffic_monthly") or 0
            assert abs(total - (inbound + outbound)) < 1e-6

    def test_compute_min_price_non_negative(self):
        data, _ = get_servers(limit=10)
        for s in data:
            pb = s["price_breakdown"]
            for field in [
                "compute_min_price",
                "compute_min_price_spot",
                "compute_min_price_ondemand",
                "compute_min_price_ondemand_monthly",
            ]:
                val = pb.get(field)
                if val is not None:
                    assert val >= 0, f"{field} should be non-negative"

    def test_extra_storage_monthly_is_hourly_times_730(self):
        data, _ = get_servers(extra_storage_size=200, limit=10)
        for s in data:
            pb = s["price_breakdown"]
            if pb.get("extra_storage_hourly") and pb.get("extra_storage_monthly"):
                assert (
                    abs(pb["extra_storage_hourly"] - pb["extra_storage_monthly"] / 730)
                    < 0.0001
                )


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


class TestEdgeCases:
    def test_zero_outbound_traffic_no_cost(self):
        """Passing monthly_outbound_traffic=0 should produce 0 traffic cost."""
        data, _ = get_servers(monthly_outbound_traffic=0, limit=5)
        for s in data:
            pb = s["price_breakdown"]
            assert (pb.get("traffic_outbound_hourly") or 0) == 0
            assert (pb.get("traffic_outbound_monthly") or 0) == 0

    def test_zero_extra_storage_no_cost(self):
        """Passing extra_storage_size=0 should produce 0 extra storage cost."""
        data, _ = get_servers(extra_storage_size=0, limit=5)
        for s in data:
            pb = s["price_breakdown"]
            assert (pb.get("extra_storage_hourly") or 0) == 0
            assert (pb.get("extra_storage_monthly") or 0) == 0

    def test_restrictive_filters_return_empty_list(self):
        """Impossible filter combination should return an empty list, not an error."""
        resp = client.get(
            "/servers",
            params={"vcpus_min": 256, "vcpus_max": 1, "limit": 10},
        )
        assert resp.status_code == 200
        assert resp.json() == []

    def test_invalid_param_returns_422(self):
        resp = client.get("/servers", params={"vcpus_min": -1})
        assert resp.status_code == 422

    def test_only_active_true_returns_only_active(self):
        """only_active=True must return only active servers, fewer than orderable."""
        _, orderable_resp = get_servers(limit=1, add_total_count_header=True)
        active, active_resp = get_servers(
            only_active=True, limit=100, add_total_count_header=True
        )
        assert active
        assert all(server["status"] == "active" for server in active)
        orderable_count = int(orderable_resp.headers["x-total-count"])
        active_count = int(active_resp.headers["x-total-count"])
        assert active_count < orderable_count
        assert orderable_count > 0

    @pytest.mark.parametrize(
        "statuses",
        [["retired"], ["inactive", "retired"], ["active", "planned-for-retirement"]],
    )
    def test_status_filter(self, statuses):
        data, _ = get_servers(
            status=statuses, only_orderable=False, order_by="vcpus", limit=-1
        )
        assert data
        assert {server["status"] for server in data} == set(statuses)

    def test_status_combined_with_only_orderable(self):
        """Contradicting filters return no rows instead of overriding each other."""
        data, _ = get_servers(status=["retired"], order_by="vcpus", limit=-1)
        assert data == []

    def test_status_rejects_unknown_value(self):
        resp = client.get("/servers", params={"status": ["foo"]})
        assert resp.status_code == 422

    def test_status_never_returns_archived(self):
        data, _ = get_servers(
            status=["archived"], only_orderable=False, order_by="vcpus", limit=-1
        )
        assert data == []

    def test_extras_filter_out_vendors_without_pricing(self):
        """Vendors with no matching traffic/storage pricing should be excluded from results
        when the corresponding extra param is requested — INNER JOIN is intentional."""
        _, base_resp = get_servers(limit=1, add_total_count_header=True)
        _, traffic_resp = get_servers(
            monthly_outbound_traffic=100, limit=1, add_total_count_header=True
        )
        base_count = int(base_resp.headers.get("x-total-count", 0))
        traffic_count = int(traffic_resp.headers.get("x-total-count", 0))
        # Server count must be <= base: vendors unable to price the traffic are excluded
        assert traffic_count <= base_count


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


class TestPagination:
    def test_page_1_and_2_differ(self):
        page1, _ = get_servers(limit=5, page=1, order_by="server_id")
        page2, _ = get_servers(limit=5, page=2, order_by="server_id")
        ids1 = {(s["vendor_id"], s["server_id"]) for s in page1}
        ids2 = {(s["vendor_id"], s["server_id"]) for s in page2}
        assert ids1.isdisjoint(ids2)

    def test_total_count_header(self):
        _, resp = get_servers(limit=5, add_total_count_header=True)
        assert "x-total-count" in resp.headers
        assert int(resp.headers["x-total-count"]) > 0

    @pytest.mark.parametrize(
        "allocation", ["ANY", "SPOT_ONLY", "ONDEMAND_ONLY", "MONTHLY"]
    )
    def test_total_count_matches_rows(self, allocation):
        """Total count must not be inflated by a missing join (cartesian product)."""
        data, resp = get_servers(
            only_active=False,
            only_orderable=False,
            best_price_allocation=allocation,
            order_by="vcpus",
            limit=-1,
            add_total_count_header=True,
        )
        assert data
        assert int(resp.headers["x-total-count"]) == len(data)

    def test_no_total_count_by_default(self):
        _, resp = get_servers(limit=5)
        assert "x-total-count" not in resp.headers
