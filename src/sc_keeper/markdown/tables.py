"""Tables of servers, databases, regions and storage types."""

from .format import link, number, page_url, price, region_name, table, value


def _accelerators(server) -> str:
    count = server.accelerator_count or 0
    if not count:
        return "-"
    model = server.accelerator_model or server.accelerator_family or "unknown"
    return f"{number(count, 4)}x {model}"


def _cpu(server) -> str:
    parts = (server.cpu_manufacturer, server.cpu_family, server.cpu_model)
    return " ".join(p for p in parts if p) or "-"


def server_link(server) -> str:
    return link(
        server.api_reference,
        page_url("server", server.vendor_id, server.api_reference, md=True),
    )


def server_table(servers: list, with_vendor: bool = False) -> str:
    """Servers (`ServerWithScore`-like objects) with their specs, SCore and prices."""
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
        "GPU",
        "Local storage GB",
        "SCore",
        "SCore/USD",
        "On-demand $/hour",
        "Spot $/hour",
    ]
    rows = []
    for s in servers:
        row = [server_link(s)] + ([s.vendor_id] if with_vendor else [])
        row += [
            s.family or "-",
            value(s.status),
            value(s.vcpus),
            value(s.cpu_cores),
            value(s.cpu_allocation),
            value(s.cpu_architecture),
            _cpu(s),
            number(s.memory_amount / 1024, 4) if s.memory_amount else "-",
            _accelerators(s),
            number(s.storage_size, 4) if s.storage_size else "-",
            number(s.score),
            number(s.score_per_price),
            price(s.min_price_ondemand),
            price(s.min_price_spot),
        ]
        rows.append(row)
    return table(header, rows)


def database_link(database) -> str:
    return link(
        database.api_reference,
        page_url("database", database.vendor_id, database.api_reference, md=True),
    )


def database_table(
    databases: list, peak_scores: dict, with_vendor: bool = False
) -> str:
    """Databases (`DatabaseWithScore`-like objects) with their specs and prices.

    `peak_scores` maps (vendor_id, database_id) to the pgbench peak TPM."""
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
    rows = []
    for d in databases:
        row = [database_link(d)] + ([d.vendor_id] if with_vendor else [])
        server = (
            link(d.server_id, page_url("server", d.vendor_id, d.server_id, md=True))
            if d.server_id
            else "-"
        )
        row += [
            d.family or "-",
            value(d.engine),
            value(d.status),
            value(d.vcpus),
            number(d.memory_amount / 1024, 4) if d.memory_amount else "-",
            number(d.storage_size, 4) if d.storage_size else "-",
            server,
            number(peak_scores.get((d.vendor_id, d.database_id))),
            price(d.min_price_ondemand),
            price(d.min_price_ondemand_monthly),
        ]
        rows.append(row)
    return table(header, rows)


def region_table(regions: list, zone_counts: dict) -> str:
    """Regions with their location; `zone_counts` maps region IDs to zone counts."""
    rows = [
        [
            r.region_id,
            region_name(r),
            r.country_id,
            ", ".join(x for x in (r.city, r.state) if x) or "-",
            str(zone_counts.get(r.region_id, 0)),
            value(r.green_energy),
            value(r.status),
        ]
        for r in sorted(regions, key=lambda r: (r.country_id, region_name(r)))
    ]
    return table(
        ["Region ID", "Name", "Country", "City", "Zones", "Green energy", "Status"],
        rows,
    )


def storage_table(storages: list) -> str:
    rows = [
        [
            s.storage_id,
            s.name,
            value(s.storage_type),
            number(s.min_size, 4),
            number(s.max_size, 4),
            number(s.max_iops, 4),
            number(s.max_throughput, 4),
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
