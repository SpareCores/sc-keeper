"""Tables of servers, databases, regions and storage types.

The server and database tables put the URL of each row's page in the last column, so
the URLs, longer than the padded width of a column, don't break the alignment of the
other columns.
"""

from ..references import BestPriceAllocation
from .format import (
    number,
    page_url,
    price,
    product_name,
    quantity,
    region_name,
    table,
    value,
)

EFFICIENCY = "$ Efficiency"
"""The SCore per price, as called on sparecores.com."""

BEST_PRICES = {
    BestPriceAllocation.ANY: "cheapest hourly price in USD, spot or on-demand, so "
    "usually the spot price",
    BestPriceAllocation.SPOT_ONLY: "cheapest hourly spot price in USD",
    BestPriceAllocation.ONDEMAND_ONLY: "cheapest hourly on-demand price in USD",
    BestPriceAllocation.MONTHLY: "cheapest monthly on-demand price in USD",
}


def efficiency_note(best_price=BestPriceAllocation.ANY) -> str:
    return (
        f"`{EFFICIENCY}` shows how much performance you get for your money: the "
        f"multi-core SCore divided by the {BEST_PRICES[best_price]}."
    )


def _accelerators(server) -> str:
    count = server.accelerator_count or 0
    if not count:
        return "-"
    model = server.accelerator_model or server.accelerator_family or "unknown"
    return f"{quantity(count)}x {model}"


def _cpu(server) -> str:
    name = product_name(server.cpu_manufacturer, server.cpu_family, server.cpu_model)
    return name or "-"


def _benchmark_columns(items: list, benchmark: str) -> tuple[list, list]:
    """The headers and the cells by row of the benchmark selected in a search."""
    headers = [benchmark, f"{benchmark} per USD (best price)"]
    rows = [
        [
            number(item.selected_benchmark_score),
            number(item.selected_benchmark_score_per_price),
        ]
        for item in items
    ]
    return headers, rows


def server_table(
    servers: list,
    with_vendor: bool = False,
    with_monthly: bool = False,
    benchmark: str | None = None,
) -> str:
    """Servers (`ServerWithScore`-like objects) with their specs, SCore and prices.

    `with_monthly` adds the monthly price, and `benchmark` the score of the benchmark
    selected in a search, by its name."""
    header = ["Server"] + (["Vendor"] if with_vendor else [])
    header += [
        "Family",
        "Status",
        "vCPUs",
        "Cores",
        "Allocation",
        "Architecture",
        "CPU",
        "Memory GiB",
        "Accelerators",
        "Local storage GB",
        "SCore",
        EFFICIENCY,
        "On-demand $/hour",
        *(["On-demand $/month"] if with_monthly else []),
        "Spot $/hour",
    ]
    benchmark_headers, benchmark_rows = [], [[] for _ in servers]
    if benchmark:
        benchmark_headers, benchmark_rows = _benchmark_columns(servers, benchmark)
    header += benchmark_headers + ["Page"]
    rows = []
    for s, benchmark_cells in zip(servers, benchmark_rows, strict=True):
        row = [s.api_reference] + ([s.vendor_id] if with_vendor else [])
        row += [
            s.family or "-",
            value(s.status),
            value(s.vcpus),
            value(s.cpu_cores),
            value(s.cpu_allocation),
            value(s.cpu_architecture),
            _cpu(s),
            quantity(s.memory_amount / 1024) if s.memory_amount else "-",
            _accelerators(s),
            quantity(s.storage_size) if s.storage_size else "-",
            number(s.score),
            number(s.score_per_price),
            price(s.min_price_ondemand),
            *([price(s.min_price_ondemand_monthly)] if with_monthly else []),
            price(s.min_price_spot),
            *benchmark_cells,
            page_url("server", s.vendor_id, s.api_reference, md=True),
        ]
        rows.append(row)
    return table(header, rows)


def database_table(
    databases: list,
    peak_scores: dict,
    server_references: dict,
    with_vendor: bool = False,
    benchmark: str | None = None,
) -> str:
    """Databases (`DatabaseWithScore`-like objects) with their specs and prices.

    `peak_scores` maps (vendor_id, database_id) to the pgbench peak TPM, and
    `server_references` maps (vendor_id, server_id) to the API reference of servers.
    `benchmark` adds the score of the benchmark selected in a search, by its name."""
    header = ["Database"] + (["Vendor"] if with_vendor else [])
    header += [
        "Family",
        "Engine",
        "Status",
        "vCPUs",
        "Memory GiB",
        "Bundled storage GB",
        "Underlying server",
        "pgbench peak TPM",
        "On-demand $/hour",
        "On-demand $/month",
    ]
    benchmark_headers, benchmark_rows = [], [[] for _ in databases]
    if benchmark:
        benchmark_headers, benchmark_rows = _benchmark_columns(databases, benchmark)
    header += benchmark_headers + ["Page"]
    rows = []
    for d, benchmark_cells in zip(databases, benchmark_rows, strict=True):
        row = [d.api_reference] + ([d.vendor_id] if with_vendor else [])
        row += [
            d.family or "-",
            value(d.engine),
            value(d.status),
            value(d.vcpus),
            quantity(d.memory_amount / 1024) if d.memory_amount else "-",
            quantity(d.storage_size) if d.storage_size else "-",
            server_references.get((d.vendor_id, d.server_id), "-"),
            number(peak_scores.get((d.vendor_id, d.database_id))),
            price(d.min_price_ondemand),
            price(d.min_price_ondemand_monthly),
            *benchmark_cells,
            page_url("database", d.vendor_id, d.api_reference, md=True),
        ]
        rows.append(row)
    return table(header, rows)


def region_table(regions: list, counts: dict, with_vendor: bool = False) -> str:
    """Regions with their location and the number of resources available there.

    `counts` has the number of `zones`, `servers` and `databases`, each by
    (vendor_id, region_id)."""

    def count(name: str, region) -> str:
        return str(counts[name].get((region.vendor_id, region.region_id), 0))

    rows = [
        [
            *([r.vendor_id] if with_vendor else []),
            r.api_reference,
            r.region_id,
            region_name(r),
            r.country_id,
            ", ".join(x for x in (r.city, r.state) if x) or "-",
            value(r.founding_year),
            count("zones", r),
            count("servers", r),
            count("databases", r),
            value(r.green_energy),
            f"{r.lat:.2f}" if r.lat is not None else "-",
            f"{r.lon:.2f}" if r.lon is not None else "-",
            value(r.status),
        ]
        for r in sorted(regions, key=lambda r: (r.country_id, region_name(r)))
    ]
    header = [
        *(["Vendor"] if with_vendor else []),
        "API reference",
        "Region ID",
        "Name",
        "Country",
        "City",
        "Founded",
        "Zones",
        "Servers",
        "Databases",
        "Green energy",
        "Latitude",
        "Longitude",
        "Status",
    ]
    return table(header, rows)


def vendor_table(vendors: list, counts: dict, compliance: dict) -> str:
    """Vendors with the number of resources available at them.

    `counts` has the number of `regions`, `zones`, `servers` and `databases`, each by
    vendor ID, and `compliance` the names of the compliance frameworks by vendor ID."""
    rows = [
        [
            v.vendor_id,
            v.name,
            v.country_id,
            value(v.founding_year),
            *(
                str(counts[name].get(v.vendor_id, 0))
                for name in ("regions", "zones", "servers", "databases")
            ),
            value(compliance.get(v.vendor_id)),
            value(v.status),
            v.homepage or "-",
            page_url("vendor", v.vendor_id, md=True),
        ]
        for v in sorted(vendors, key=lambda v: v.name.lower())
    ]
    header = [
        "Vendor ID",
        "Name",
        "Country",
        "Founded",
        "Regions",
        "Zones",
        "Servers",
        "Databases",
        "Compliance",
        "Status",
        "Homepage",
        "Page",
    ]
    return table(header, rows)


def storage_table(storages: list) -> str:
    rows = [
        [
            s.storage_id,
            s.name,
            value(s.storage_type),
            quantity(s.min_size),
            quantity(s.max_size),
            quantity(s.max_iops),
            quantity(s.max_throughput),
            value(s.status),
        ]
        for s in sorted(storages, key=lambda s: (value(s.storage_type), s.name))
    ]
    return table(
        [
            "Storage ID",
            "Name",
            "Type",
            "Min GB",
            "Max GB",
            "Max IOPS",
            "Max throughput MB/s",
            "Status",
        ],
        rows,
    )
