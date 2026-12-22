"""The Markdown pages: server, database, vendor and compare pages."""

from collections import defaultdict

from sc_crawler.table_fields import Allocation, Status

from ..crawler_extend import calculate_tiered_price
from .benchmark_tables import Resource, render_benchmarks
from .faq import size_group
from .format import (
    HOURS_PER_MONTH,
    KEEPER_URL,
    bullets,
    escape,
    front_matter,
    join,
    link,
    number,
    page_url,
    price,
    region_name,
    table,
    value,
)
from .tables import region_table, server_table, storage_table, vendor_table

SERVER_SPEC_SECTIONS = [
    ("meta", "Metadata"),
    ("cpu", "CPU"),
    ("memory", "Memory"),
    ("gpu", "Accelerators"),
    ("storage", "Storage"),
    ("network", "Network"),
]
"""Categories of the server fields in `/table/server/meta`, and their headings."""

SERVER_SPEC_SKIPPED = {
    "vendor_id",
    "server_id",
    "name",
    "api_reference",
    "display_name",
    "description",
    "status",
    "observed_at",
}
"""Server fields shown elsewhere on the page."""

SERVER_FIELD_NAMES = {
    "inbound_traffic": "Included inbound traffic",
    "outbound_traffic": "Included outbound traffic",
    "ipv4": "Included IPv4 addresses",
}
"""Clearer names than in `/table/server/meta` for fields that read ambiguous, e.g. 0
inbound traffic is the amount included in the price, not a limit."""


def _field_label(field: dict) -> str:
    return SERVER_FIELD_NAMES.get(field["id"], field["name"])


def _status_line(status) -> str:
    status = Status(status)
    if status.is_orderable:
        return value(status)
    return f"{value(status)} (not available to order)"


def _spec_value(field: dict, x) -> str:
    text = value(x)
    if text != "-" and field.get("unit"):
        text += " " + field["unit"]
    return text


def _spec_bullets(server: dict, fields: list[dict], category: str) -> str:
    return bullets(
        (_field_label(field), _spec_value(field, server.get(field["id"])))
        for field in fields
        if field["category"] == category and field["id"] not in SERVER_SPEC_SKIPPED
    )


def _price_rows(prices: list) -> dict:
    """The cheapest on-demand (hourly and monthly) and spot price per region."""
    regions = defaultdict(dict)
    for p in prices:
        cheapest = regions[p.region_id]
        cheapest.setdefault("zones", set()).add(p.zone_id)
        if p.allocation == Allocation.ONDEMAND:
            monthly = calculate_tiered_price(
                [t.model_dump() for t in p.price_tiered or []],
                HOURS_PER_MONTH,
                p.price,
            )
            if p.price < cheapest.get("ondemand", float("inf")):
                cheapest["ondemand"] = p.price
            if monthly is not None and monthly < cheapest.get("monthly", float("inf")):
                cheapest["monthly"] = monthly
        elif p.allocation == Allocation.SPOT:
            if p.price < cheapest.get("spot", float("inf")):
                cheapest["spot"] = p.price
    return regions


def _region_reference(details, region_id: str) -> str:
    """The API reference of a region, as the ID can be an internal number (gcp)."""
    region = details.regions.get(region_id)
    return region.api_reference if region else region_id


def _cheapest(regions: dict, key: str):
    """The cheapest price and its region ID."""
    found = [(r[key], region_id) for region_id, r in regions.items() if key in r]
    return min(found) if found else (None, None)


def _server_prices(details, cheapest: dict) -> str:
    if not details.prices:
        return "No known prices."
    rows = []
    for region_id, r in sorted(
        cheapest.items(),
        key=lambda kv: (kv[1].get("ondemand", float("inf")), kv[1].get("spot", 0)),
    ):
        region = details.regions.get(region_id)
        rows.append(
            [
                region_name(region) if region else region_id,
                _region_reference(details, region_id),
                region.country_id if region else "-",
                str(len(r["zones"])),
                price(r.get("ondemand")),
                price(r.get("monthly")),
                price(r.get("spot")),
            ]
        )
    intro = "The cheapest Linux price per region, in USD."
    if details.last_known_prices:
        intro += " These are the last known prices: the server is not available now."
    return join(
        intro,
        table(
            [
                "Region",
                "API reference",
                "Country",
                "Zones",
                "On-demand $/hour",
                "On-demand $/month",
                "Spot $/hour",
            ],
            rows,
        ),
    )


def _with_region(details, amount, region_id, unit: str) -> str | None:
    if amount is None:
        return None
    region = _region_reference(details, region_id)
    return f"{price(amount)} USD/{unit} ({region})"


def server_page(details, server_fields: list[dict], meta: dict) -> str:
    """The Markdown copy of a server page.

    Args:
        details: the `ServerDetails` of the server.
        server_fields: the fields of `/table/server/meta`.
        meta: the `Benchmark` metadata by benchmark ID.
    """
    s = details.server
    vendor = details.vendor
    url = page_url("server", s["vendor_id"], s["api_reference"])
    keeper = f"{KEEPER_URL}/server/{s['vendor_id']}/{s['api_reference']}"
    description = details.description

    scores = {b["benchmark_id"]: b["score"] for b in details.benchmarks}
    cheapest = _price_rows(details.prices)
    ondemand, ondemand_region = _cheapest(cheapest, "ondemand")
    monthly, monthly_region = _cheapest(cheapest, "monthly")
    spot, spot_region = _cheapest(cheapest, "spot")
    lowest = min((x for x in (ondemand, spot) if x is not None), default=None)
    score = scores.get("stress_ng:bestn")

    storage = "none"
    if s.get("storage_size"):
        storage = f"{number(s['storage_size'], 4)} GB {value(s.get('storage_type'))}"
    network = None
    if s.get("network_speed_max") or s.get("network_speed_baseline"):
        network = f"up to {value(s.get('network_speed_max'))} Gbps"
        if s.get("network_speed_baseline"):
            network += f" ({value(s['network_speed_baseline'])} Gbps baseline)"
    accelerators = "none"
    if s.get("accelerator_count"):
        accelerators = (
            f"{number(s['accelerator_count'], 4)}x "
            f"{s.get('accelerator_model') or s.get('accelerator_family') or ''}"
            f" ({value(s.get('accelerator_type'))}"
            + (
                f", {number(s['accelerator_memory_total'] / 1024, 4)} GiB memory)"
                if s.get("accelerator_memory_total")
                else ")"
            )
        )
    cpu = ", ".join(
        x
        for x in (
            f"{s['cpu_cores']} cores" if s.get("cpu_cores") else None,
            f"{value(s.get('cpu_allocation'))} allocation"
            if s.get("cpu_allocation")
            else None,
            value(s.get("cpu_architecture")) if s.get("cpu_architecture") else None,
        )
        if x
    )
    summary = bullets(
        [
            ("vCPUs", f"{s.get('vcpus')}" + (f" ({cpu})" if cpu else "")),
            (
                "Memory",
                f"{s['memory_amount']} MiB ({number(s['memory_amount'] / 1024, 4)} GiB)",
            )
            if s.get("memory_amount")
            else ("Memory", None),
            ("Accelerators", accelerators),
            ("Local storage", storage),
            ("Network", network),
            ("SCore (multi-core)", number(score) if score else None),
            (
                "SCore (single-core)",
                number(scores["stress_ng:best1"])
                if scores.get("stress_ng:best1")
                else None,
            ),
            (
                "Cheapest on-demand price",
                _with_region(details, ondemand, ondemand_region, "hour"),
            ),
            (
                "Cheapest monthly price",
                _with_region(details, monthly, monthly_region, "month"),
            ),
            ("Cheapest spot price", _with_region(details, spot, spot_region, "hour")),
            (
                "SCore per USD/hour",
                number(score / lowest) if score and lowest else None,
            ),
        ]
    )

    header = bullets(
        [
            (
                "Categories",
                ", ".join(description.categories)
                if description and description.categories
                else None,
            ),
            ("Status", _status_line(s["status"])),
            (
                "Vendor",
                link(vendor.name, page_url("vendor", vendor.vendor_id, md=True)),
            ),
            ("Web page", url),
            (
                "JSON",
                ", ".join(
                    [f"{KEEPER_URL}/v2/server/{s['vendor_id']}/{s['api_reference']}"]
                    + [
                        f"{keeper}/{path}"
                        for path in ("prices", "benchmarks", "descriptions", "faq")
                    ]
                ),
            ),
        ]
    )

    traffic = (
        "Traffic beyond the included amount is charged per GB, by region: "
        f"{KEEPER_URL}/traffic_prices?vendor={s['vendor_id']}&limit=-1"
    )
    specs = [
        join(
            f"### {title}",
            _spec_bullets(s, server_fields, category),
            traffic if category == "network" else "",
        )
        for category, title in SERVER_SPEC_SECTIONS
        if category != "gpu" or s.get("accelerator_count")
    ]

    benchmarks = render_benchmarks([Resource(None, details.benchmarks)], meta)
    similar = [
        join(
            f"### Other sizes in the {size_group(s, details.similar_by_family)}",
            server_table(details.similar_by_family),
        )
        if details.similar_by_family
        else "",
        join(
            "### Similar specs (accelerators, vCPUs, memory)",
            server_table(details.similar_by_specs, with_vendor=True),
        )
        if details.similar_by_specs
        else "",
    ]
    faqs = [join(f"### {faq.question}", faq.markdown()) for faq in details.faqs()]

    return (
        join(
            front_matter(
                {
                    "title": f"{s['display_name']} by {vendor.name}",
                    "url": url,
                    "vendor": s["vendor_id"],
                    "server": s["api_reference"],
                    "status": s["status"],
                    "observed_at": s["observed_at"],
                }
            ),
            f"# {s['display_name']} by {vendor.name}",
            f"> {escape(description.tagline)}"
            if description and description.tagline
            else "",
            header,
            join("## Summary", summary),
            join("## Description", *description.page)
            if description and description.page
            else "",
            join("## Specifications", *specs),
            join("## Prices", _server_prices(details, cheapest)),
            join(
                "## Benchmarks",
                "Higher values are better, unless noted.",
                benchmarks or "No benchmark results.",
            ),
            join("## Similar servers", *similar) if any(similar) else "",
            join("## FAQ", *faqs),
        )
        + "\n"
    )


DATABASE_SPEC_SECTIONS = [
    (
        "Engine",
        [
            "engine",
            "wire_protocol",
            "engine_versions",
            "auto_upgrade_versions",
            "custom_config",
            "custom_extensions",
        ],
    ),
    (
        "Capacity",
        [
            "vcpus",
            "memory_amount",
            "storage_size",
            "storage_extra_min",
            "storage_extra_max",
            "storage_extra_autosize",
            "max_read_replicas",
            "sla",
        ],
    ),
    (
        "Features",
        [
            "ha",
            "ha_strategy",
            "scheduled_backups",
            "continuous_backups",
            "connection_pool",
            "system_monitoring",
            "database_monitoring",
            "autotuning_advice",
            "autotuning_apply",
        ],
    ),
    ("Security", ["disk_encryption", "security_features"]),
]
"""The database fields by section, as on the sparecores.com database page."""

DATABASE_UNITS = {
    "memory_amount": "MiB",
    "storage_size": "GB",
    "storage_extra_min": "GB",
    "storage_extra_max": "GB",
    "sla": "%",
    "continuous_backups": "days",
}


DATABASE_FIELD_NAMES = {
    "vcpus": "vCPUs",
    "ha": "HA",
    "ha_strategy": "HA strategy",
    "sla": "SLA",
    "server_id": "Underlying server",
}


def _field_name(field: str) -> str:
    return DATABASE_FIELD_NAMES.get(field, field.replace("_", " ").capitalize())


def _database_bullets(database: dict, fields: list[str]) -> str:
    def text(field):
        x = value(database.get(field))
        unit = DATABASE_UNITS.get(field)
        return f"{x} {unit}" if unit and x != "-" else x

    return bullets((_field_name(f), text(f)) for f in fields)


def ha_label(ha, ha_strategy) -> str:
    """A database HA configuration, e.g. `multi-zone readable-cluster`."""
    label = value(ha)
    if ha_strategy is not None and value(ha_strategy) != "none":
        label += " " + value(ha_strategy)
    return label


def _database_prices(details) -> str:
    if not details.prices:
        return "No known prices."
    configs = sorted({(p.ha, p.ha_strategy) for p in details.prices}, key=str)
    cheapest = defaultdict(dict)
    for p in details.prices:
        cell = cheapest[p.region_id]
        key = (p.ha, p.ha_strategy)
        if p.price < cell.get(key, float("inf")):
            cell[key] = p.price
    rows = []
    for region_id, cell in sorted(cheapest.items(), key=lambda kv: min(kv[1].values())):
        region = details.regions.get(region_id)
        rows.append(
            [
                region_name(region) if region else region_id,
                _region_reference(details, region_id),
                region.country_id if region else "-",
            ]
            + [price(cell.get(config)) for config in configs]
        )
    intro = (
        "The cheapest on-demand price per region and high availability "
        "configuration, in USD per hour (multiply by 730 for a month)."
    )
    if details.last_known_prices:
        intro += " These are the last known prices: the database is not available now."
    return join(
        intro,
        table(
            ["Region", "API reference", "Country"]
            + [f"{ha_label(*config)} $/hour" for config in configs],
            rows,
        ),
    )


def database_page(details, meta: dict) -> str:
    """The Markdown copy of a database page (`details` is a `DatabaseDetails`)."""
    d = details.database
    vendor = details.vendor
    url = page_url("database", d["vendor_id"], d["api_reference"])
    keeper = f"{KEEPER_URL}/database/{d['vendor_id']}/{d['api_reference']}"
    scores = {b["benchmark_id"]: b["score"] for b in details.benchmarks}
    ondemand = [p for p in details.prices if p.allocation == Allocation.ONDEMAND]
    cheapest = min(ondemand, key=lambda p: p.price) if ondemand else None
    server = details.server
    server_link = (
        link(
            server["display_name"],
            page_url("server", server["vendor_id"], server["api_reference"], md=True),
        )
        if server
        else None
    )

    summary = bullets(
        [
            (
                "Engine",
                value(d.get("engine"))
                + (
                    f" (wire protocol: {value(d['wire_protocol'])})"
                    if d.get("wire_protocol")
                    else ""
                ),
            ),
            ("vCPUs", value(d.get("vcpus"))),
            (
                "Memory",
                f"{number(d['memory_amount'] / 1024, 4)} GiB"
                if d.get("memory_amount")
                else None,
            ),
            (
                "Bundled storage",
                f"{number(d['storage_size'], 4)} GB" if d.get("storage_size") else None,
            ),
            ("Underlying server", server_link),
            (
                "Cheapest on-demand price",
                f"{price(cheapest.price)} USD/hour, "
                f"{price(cheapest.price * HOURS_PER_MONTH)} USD/month "
                f"({_region_reference(details, cheapest.region_id)}, "
                f"{ha_label(cheapest.ha, cheapest.ha_strategy)})"
                if cheapest
                else None,
            ),
            (
                "pgbench peak throughput",
                f"{number(scores['pgbench:heavy_read_only:peak'])} TPM"
                if scores.get("pgbench:heavy_read_only:peak")
                else None,
            ),
            (
                "pgbench single-client baseline",
                f"{number(scores['pgbench:heavy_read_only:single'])} TPM"
                if scores.get("pgbench:heavy_read_only:single")
                else None,
            ),
        ]
    )
    header = bullets(
        [
            ("Status", _status_line(d["status"])),
            (
                "Vendor",
                link(vendor.name, page_url("vendor", vendor.vendor_id, md=True)),
            ),
            ("Web page", url),
            ("JSON", ", ".join(f"{keeper}{p}" for p in ("", "/prices", "/benchmarks"))),
        ]
    )
    specs = [
        join(f"### {title}", _database_bullets(d, fields))
        for title, fields in DATABASE_SPEC_SECTIONS
    ]
    storages = bullets(
        (
            f"{escape(st.name)} (`{st.database_storage_id}`)",
            ", ".join(
                x
                for x in (
                    f"{number(st.min_size, 4)}-{number(st.max_size, 4)} GB"
                    if st.min_size is not None and st.max_size is not None
                    else None,
                    f"max {number(st.max_iops, 4)} IOPS" if st.max_iops else None,
                    f"max {number(st.max_throughput, 4)} MB/s"
                    if st.max_throughput
                    else None,
                    escape(st.description) if st.description else None,
                )
                if x
            )
            or "-",
        )
        for st in details.storages
    )
    benchmarks = render_benchmarks([Resource(None, details.benchmarks)], meta)
    underlying = ""
    if server:
        underlying = bullets(
            [
                ("Server", server_link),
                (
                    "SCore (multi-core)",
                    number(details.server_score) if details.server_score else None,
                ),
            ]
        )

    return (
        join(
            front_matter(
                {
                    "title": f"{d['display_name']} by {vendor.name}",
                    "url": url,
                    "vendor": d["vendor_id"],
                    "database": d["api_reference"],
                    "status": d["status"],
                    "observed_at": d["observed_at"],
                }
            ),
            f"# {d['display_name']} by {vendor.name}",
            f"> {escape(d['description'])}" if d.get("description") else "",
            header,
            join("## Summary", summary),
            join("## Specifications", *specs),
            join("## Storage options", storages) if details.storages else "",
            join("## Prices", _database_prices(details)),
            join(
                "## Benchmarks",
                "Higher values are better, unless noted.",
                benchmarks or "No benchmark results.",
            ),
            join("## Underlying server", underlying) if underlying else "",
        )
        + "\n"
    )


REGION_TABLE_INTRO = (
    "Servers and databases are the number of types currently available in the region."
)


def vendors_page(vendors: list, counts: dict, compliance: dict) -> str:
    """The Markdown copy of the page listing the vendors, see `vendor_table`."""
    return (
        join(
            front_matter({"title": "Cloud vendors", "url": page_url("vendors")}),
            f"# Cloud vendors ({len(vendors)})",
            "Regions, zones, servers and databases are the number of currently available "
            "ones; servers and databases are counted by type.",
            vendor_table(vendors, counts, compliance),
        )
        + "\n"
    )


def regions_page(regions: list, counts: dict) -> str:
    """The Markdown copy of the page listing the regions of all vendors, see
    `region_table`."""
    return (
        join(
            front_matter({"title": "Cloud regions", "url": page_url("regions")}),
            f"# Cloud regions ({len(regions)})",
            REGION_TABLE_INTRO + " Sorted by country and name.",
            region_table(regions, counts, with_vendor=True),
        )
        + "\n"
    )


def vendor_page(
    vendor,
    compliance: list[str],
    regions: list,
    region_counts: dict,
    servers: list,
    databases_table: str,
    database_count: int,
    storages: list,
) -> str:
    """The Markdown copy of a vendor page.

    Args:
        vendor: the `Vendor`.
        compliance: the names of the compliance frameworks of the vendor.
        regions: the regions of the vendor.
        region_counts: number of zones, servers and databases, see `region_table`.
        servers: `ServerWithScore` items of the vendor.
        databases_table: the table of the databases of the vendor (empty if none).
        database_count: the number of databases in the table.
        storages: the `Storage` types of the vendor.
    """
    url = page_url("vendor", vendor.vendor_id)
    location = ", ".join(
        x
        for x in (vendor.address_line, vendor.city, vendor.state, vendor.country_id)
        if x
    )
    details = bullets(
        [
            ("Name", vendor.name),
            ("Status", value(vendor.status)),
            ("Homepage", vendor.homepage),
            ("Headquarters", location),
            ("Founded", value(vendor.founding_year)),
            ("Compliance", value(compliance)),
            ("Status page", vendor.status_page),
            ("Web page", url),
            ("Billing increment", f"{vendor.billing_increment_seconds} seconds")
            if vendor.billing_increment_seconds
            else ("Billing increment", None),
            ("Minimum billing", f"{vendor.minimum_billing_seconds} seconds")
            if vendor.minimum_billing_seconds
            else ("Minimum billing", None),
            ("Billing", vendor.billing_comment),
            ("Stopped servers are charged", value(vendor.stopped_server_charged)),
        ]
    )
    servers = sorted(
        servers, key=lambda s: (s.family or "", s.vcpus or 0, s.memory_amount or 0)
    )
    return (
        join(
            front_matter(
                {"title": vendor.name, "url": url, "vendor": vendor.vendor_id}
            ),
            f"# {vendor.name}",
            details,
            join(
                f"## Regions ({len(regions)})",
                REGION_TABLE_INTRO,
                region_table(regions, region_counts),
            ),
            join(
                f"## Servers ({len(servers)})",
                "All server types, whatever their status, with the cheapest current "
                "prices in USD.",
                server_table(servers),
            )
            if servers
            else "",
            join(f"## Databases ({database_count})", databases_table)
            if databases_table
            else "",
            join(f"## Storage types ({len(storages)})", storage_table(storages))
            if storages
            else "",
        )
        + "\n"
    )


def server_list(servers: list, note: str = "") -> str:
    """A table of servers, e.g. the result of a server search."""
    if not servers:
        return "No servers found.\n"
    return join(note, server_table(servers, with_vendor=True)) + "\n"


def database_list(databases_table: str, note: str = "") -> str:
    """A table of databases, e.g. the result of a database search."""
    if not databases_table:
        return "No databases found.\n"
    return join(note, databases_table) + "\n"


def compare_servers(servers: list, server_fields: list[dict], meta: dict) -> str:
    """Servers side by side: their specs, prices and benchmarks.

    `servers` are (`ServerWithScore`, benchmark scores) pairs."""
    labels = [f"{s.vendor_id}/{s.api_reference}" for s, _ in servers]
    header = ["Field"] + labels
    compared = bullets(
        (label, page_url("server", *label.split("/", 1), md=True)) for label in labels
    )
    sections = []
    for category, title in SERVER_SPEC_SECTIONS:
        rows = []
        for field in server_fields:
            if field["category"] != category or field["id"] in (
                SERVER_SPEC_SKIPPED - {"display_name", "status"}
            ):
                continue
            values = [getattr(s, field["id"], None) for s, _ in servers]
            if all(v in (None, [], "") for v in values):
                continue
            rows.append([_field_label(field)] + [_spec_value(field, v) for v in values])
        if rows:
            sections.append(join(f"### {title}", table(header, rows)))
    prices = [
        ["On-demand $/hour"] + [price(s.min_price_ondemand) for s, _ in servers],
        ["On-demand $/month"]
        + [price(s.min_price_ondemand_monthly) for s, _ in servers],
        ["Spot $/hour"] + [price(s.min_price_spot) for s, _ in servers],
        ["SCore (multi-core)"] + [number(s.score) for s, _ in servers],
        ["SCore per USD/hour"] + [number(s.score_per_price) for s, _ in servers],
    ]
    sections.append(
        join(
            "### Prices and scores",
            "The cheapest current prices in any region, in USD.",
            table(header, prices),
        )
    )
    benchmarks = render_benchmarks(
        [Resource(label, scores) for label, (_, scores) in zip(labels, servers)], meta
    )
    return (
        join(
            compared,
            "## Specifications",
            *sections,
            join("## Benchmarks", "Higher values are better, unless noted.", benchmarks)
            if benchmarks
            else "",
        )
        + "\n"
    )


def compare_databases(databases: list, meta: dict) -> str:
    """Databases side by side: their specs, prices and benchmarks.

    `databases` are `DatabaseDetails` items."""
    labels = [
        f"{d.database['vendor_id']}/{d.database['api_reference']}" for d in databases
    ]
    header = ["Field"] + labels
    compared = bullets(
        (label, page_url("database", *label.split("/", 1), md=True)) for label in labels
    )
    sections = []
    for title, fields in [
        ("Metadata", ["display_name", "family", "status", "server_id"])
    ] + DATABASE_SPEC_SECTIONS:
        rows = []
        for field in fields:
            values = [d.database.get(field) for d in databases]
            if field == "server_id":  # an internal number for gcp
                values = [d.server and d.server["api_reference"] for d in databases]
            if all(v in (None, [], "") for v in values):
                continue
            unit = DATABASE_UNITS.get(field)
            rows.append(
                [_field_name(field)]
                + [
                    value(v) + (f" {unit}" if unit and v is not None else "")
                    for v in values
                ]
            )
        if rows:
            sections.append(join(f"### {title}", table(header, rows)))
    configs = sorted(
        {(p.ha, p.ha_strategy) for d in databases for p in d.prices}, key=str
    )
    rows = []
    for config in configs:
        row = [f"{ha_label(*config)} $/hour"]
        for d in databases:
            found = [
                p.price
                for p in d.prices
                if (p.ha, p.ha_strategy) == config
                and p.allocation == Allocation.ONDEMAND
            ]
            row.append(price(min(found)) if found else "-")
        rows.append(row)
    if rows:
        sections.append(
            join(
                "### Prices",
                "The cheapest on-demand price in any region per high availability "
                "configuration, in USD.",
                table(header, rows),
            )
        )
    benchmarks = render_benchmarks(
        [Resource(label, d.benchmarks) for label, d in zip(labels, databases)],
        meta,
    )
    return (
        join(
            compared,
            "## Specifications",
            *sections,
            join("## Benchmarks", "Higher values are better, unless noted.", benchmarks)
            if benchmarks
            else "",
        )
        + "\n"
    )
