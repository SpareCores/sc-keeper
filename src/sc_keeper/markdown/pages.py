"""The Markdown pages: server, database, vendor and compare pages."""

from collections import Counter, defaultdict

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
    product_name,
    quantity,
    region_name,
    table,
    value,
)
from .tables import (
    EFFICIENCY,
    efficiency_note,
    region_table,
    server_table,
    storage_table,
    vendor_table,
)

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
    "inbound_traffic",
}
"""Server fields shown elsewhere on the page. The included inbound traffic is left out,
as it would read as if more was charged, see `INBOUND_TRAFFIC_NOTE`."""

SERVER_FIELDS_EXPLAINED = {"ecpus", "scalability"}
"""Server fields shown with their description, as their name does not tell enough."""

INBOUND_TRAFFIC_NOTE = "Inbound traffic is free at all vendors."
"""A test checks that no vendor charges for it."""

DATABASE_STORAGE_NOTE = (
    "Storage might be billed separately, e.g. when the database has no bundled storage."
)
DATABASE_LIST_NOTE = (
    "The prices are the cheapest ones of all high availability configurations, so usually "
    "without HA."
)


def _status_line(status, details) -> str:
    status = Status(status)
    has_price = details.prices and not details.last_known_prices
    if status.is_orderable and has_price:
        return value(status)
    if status.is_orderable:
        note = "no current price, so not available to order"
    elif status == Status.RETIRED and has_price:
        note = "new ones cannot be ordered, the prices are for those still running"
    elif has_price:
        note = "currently not available to order, although prices are still published"
    else:
        note = "not available to order"
    return f"{value(status)} ({note})"


def _with_unit(x, unit: str | None) -> str:
    if x is None or not unit:
        return value(x)
    # not rounded, as an SLA of 99.999% is not 100%
    return f"{x:.15g}%" if unit == "%" else f"{value(x)} {unit}"


def _storage(size, storage_type) -> str:
    text = f"{quantity(size)} GB"
    return f"{text} {value(storage_type)}" if storage_type else text


def _disk(disk: dict) -> str:
    """E.g. `5906 GB hdd (max. 190 MB/s read)`."""
    details = [disk["description"]] if disk.get("description") else []
    for key, unit in [
        ("read_iops_max", "IOPS read"),
        ("write_iops_max", "IOPS write"),
        ("read_throughput_max", "MB/s read"),
        ("write_throughput_max", "MB/s write"),
    ]:
        if disk.get(key):
            details.append(f"max. {quantity(disk[key])} {unit}")
    text = _storage(disk.get("size"), disk.get("storage_type"))
    return f"{text} ({', '.join(details)})" if details else text


def _accelerator(accelerator: dict) -> str:
    """E.g. `NVIDIA Volta Tesla V100-SXM2-32GB (32768 MiB)`."""
    name = product_name(
        accelerator.get("manufacturer"),
        accelerator.get("family"),
        accelerator.get("model"),
    )
    memory = accelerator.get("memory")
    return f"{name} ({quantity(memory)} MiB)" if memory else name


SERVER_DEVICES = {"storages": _disk, "accelerators": _accelerator}
"""Server fields with a list of devices, and how to describe a device."""


def _spec_value(field: dict, x) -> str:
    describe = SERVER_DEVICES.get(field["id"])
    if x and describe:
        # the same device is listed as many times as the server has it
        devices = Counter(
            describe(d if isinstance(d, dict) else d.model_dump()) for d in x
        )
        return ", ".join(f"{count}x {device}" for device, count in devices.items())
    return _with_unit(x, field.get("unit"))


def _spec_bullets(server: dict, fields: list[dict], category: str) -> str:
    def text(field):
        x = _spec_value(field, server.get(field["id"]))
        if x != "-" and field["id"] in SERVER_FIELDS_EXPLAINED:
            x += f" ({field['description'].rstrip('.')})"
        return x

    return bullets(
        (field["name"], text(field))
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
            monthly = p.price_monthly
            if monthly is None:  # not known for the inactive prices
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


def _cheapest_label(details) -> str:
    return "Last known cheapest" if details.last_known_prices else "Cheapest"


def _prices_path(details) -> str:
    """The JSON endpoint of the prices, which returns only the active ones by default."""
    return "prices?only_active=false" if details.last_known_prices else "prices"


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


def _network(server: dict) -> str | None:
    baseline = server.get("network_speed_baseline")
    baseline = f"{value(baseline)} Gbps baseline" if baseline else None
    if not server.get("network_speed_max"):
        return baseline
    maximum = f"up to {value(server['network_speed_max'])} Gbps"
    return f"{maximum} ({baseline})" if baseline else maximum


def _efficiency(score, ondemand, spot) -> str | None:
    """The SCore per USD/hour at the cheapest on-demand and spot price, best first."""
    if not score:
        return None
    prices = [
        (amount, name)
        for amount, name in ((ondemand, "on-demand"), (spot, "spot"))
        if amount
    ]
    return ", ".join(
        f"{number(score / amount)} at the cheapest {name} price"
        for amount, name in sorted(prices)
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
    score = scores.get("stress_ng:bestn")
    cheapest_label = _cheapest_label(details)

    storage = "none"
    if s.get("storage_size"):
        storage = _storage(s["storage_size"], s.get("storage_type"))
    accelerators = "none"
    if s.get("accelerator_count"):
        accelerators = f"{quantity(s['accelerator_count'])}x " + (
            s.get("accelerator_model") or s.get("accelerator_family") or "unknown model"
        )
        accelerator_details = []
        if s.get("accelerator_type"):
            accelerator_details.append(value(s["accelerator_type"]))
        if s.get("accelerator_memory_total"):
            memory = quantity(s["accelerator_memory_total"] / 1024)
            accelerator_details.append(f"{memory} GiB memory")
        if accelerator_details:
            accelerators += f" ({', '.join(accelerator_details)})"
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
                f"{s['memory_amount']} MiB ({quantity(s['memory_amount'] / 1024)} GiB)",
            )
            if s.get("memory_amount")
            else ("Memory", None),
            ("Accelerators", accelerators),
            ("Local storage", storage),
            ("Network", _network(s)),
            ("SCore (multi-core)", number(score) if score else None),
            (
                "SCore (single-core)",
                number(scores["stress_ng:best1"])
                if scores.get("stress_ng:best1")
                else None,
            ),
            (
                f"{cheapest_label} on-demand price",
                _with_region(details, ondemand, ondemand_region, "hour"),
            ),
            (
                f"{cheapest_label} monthly price",
                _with_region(details, monthly, monthly_region, "month"),
            ),
            (
                f"{cheapest_label} spot price",
                _with_region(details, spot, spot_region, "hour"),
            ),
            (
                f"{EFFICIENCY} (SCore per USD/hour)",
                None
                if details.last_known_prices
                else _efficiency(score, ondemand, spot),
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
            ("Status", _status_line(s["status"], details)),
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
                        for path in (
                            _prices_path(details),
                            "benchmarks",
                            *(["descriptions"] if description else []),
                            "faq",
                        )
                    ]
                ),
            ),
        ]
    )

    traffic = (
        f"{INBOUND_TRAFFIC_NOTE} Outbound traffic beyond the included amount might be "
        "charged per GB, depending on the region: "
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
    shown = len(details.similar_by_family)
    similar = [
        join(
            f"### Other sizes in the {size_group(s, details.similar_by_family)}",
            f"The closest {shown} in size of the {details.family_size}."
            if shown < details.family_size
            else "",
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
        join(
            "### Similar performance (multi-core SCore)",
            server_table(details.similar_by_score, with_vendor=True),
        )
        if details.similar_by_score
        else "",
    ]
    faqs = [
        join(f"### {faq.question}", faq.markdown())
        for faq in details.faqs()
        if faq.id
        not in ("family", "similar")  # listed in the tables of similar servers
    ]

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
            join("## Benchmarks", benchmarks or "No benchmark results."),
            join("## Similar servers", efficiency_note(), *similar)
            if any(similar)
            else "",
            join("## FAQ", *faqs),
        )
        + "\n"
    )


DATABASE_METADATA = ["family", "series", "retirement_date"]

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
    return bullets(
        (_field_name(f), _with_unit(database.get(f), DATABASE_UNITS.get(f)))
        for f in fields
    )


NO_HA = "no HA"


def ha_label(price) -> str:
    """The HA configuration of a database price, e.g. `multi-zone readable-cluster`."""
    # some vendors name the level without a strategy, e.g. single-zone at aws
    if value(price.ha_strategy) in ("-", "none"):
        return NO_HA
    return f"{value(price.ha)} {value(price.ha_strategy)}"


def _ha_labels(prices: list) -> list[str]:
    """The HA configurations with prices, starting with the one without HA."""
    return sorted({ha_label(p) for p in prices}, key=lambda x: (x != NO_HA, x))


def _database_prices(details) -> str:
    if not details.prices:
        return "No known prices."
    configs = _ha_labels(details.prices)
    cheapest = defaultdict(dict)
    for p in details.prices:
        cell = cheapest[p.region_id]
        key = ha_label(p)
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
        f"configuration, in USD per hour (multiply by {HOURS_PER_MONTH} for a month)."
    )
    if not details.database.get("storage_size"):
        intro += (
            " The database has no bundled storage, which might be billed separately: "
            f"{KEEPER_URL}/database_storage_prices"
            f"?vendor={details.database['vendor_id']}&limit=-1"
        )
    if details.last_known_prices:
        intro += " These are the last known prices: the database is not available now."
    return join(
        intro,
        table(
            ["Region", "API reference", "Country"]
            + [f"{config} $/hour" for config in configs],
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
                f"{quantity(d['memory_amount'] / 1024)} GiB"
                if d.get("memory_amount")
                else None,
            ),
            (
                "Bundled storage",
                f"{quantity(d['storage_size'])} GB"
                if d.get("storage_size")
                else "none",
            ),
            ("Underlying server", server_link),
            (
                f"{_cheapest_label(details)} on-demand price",
                f"{price(cheapest.price)} USD/hour, "
                f"{price(cheapest.price * HOURS_PER_MONTH)} USD/month "
                f"({_region_reference(details, cheapest.region_id)}, "
                f"{ha_label(cheapest)})"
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
            ("Status", _status_line(d["status"], details)),
            (
                "Vendor",
                link(vendor.name, page_url("vendor", vendor.vendor_id, md=True)),
            ),
            ("Web page", url),
            (
                "JSON",
                f"{keeper}, {keeper}/{_prices_path(details)}, {keeper}/benchmarks",
            ),
        ]
    )
    specs = [
        join(f"### {title}", _database_bullets(d, fields))
        for title, fields in [("Metadata", DATABASE_METADATA)] + DATABASE_SPEC_SECTIONS
    ]
    storages = bullets(
        (
            f"{escape(st.name)} (`{st.database_storage_id}`)",
            ", ".join(
                x
                for x in (
                    f"{quantity(st.min_size)}-{quantity(st.max_size)} GB"
                    if st.min_size is not None and st.max_size is not None
                    else None,
                    f"max. {quantity(st.max_iops)} IOPS" if st.max_iops else None,
                    f"max. {quantity(st.max_throughput)} MB/s"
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
            join("## Benchmarks", benchmarks or "No benchmark results."),
            join("## Underlying server", underlying) if underlying else "",
        )
        + "\n"
    )


REGION_TABLE_INTRO = (
    "Zones, servers and databases are the number of currently available ones in the "
    "region; servers and databases are counted by type, if new ones can be ordered."
)


def vendors_page(vendors: list, counts: dict, compliance: dict) -> str:
    """The Markdown copy of the page listing the vendors, see `vendor_table`."""
    return (
        join(
            front_matter({"title": "Cloud vendors", "url": page_url("vendors")}),
            f"# Cloud vendors ({len(vendors)})",
            "Regions, zones, servers and databases are the number of currently available "
            "ones; servers and databases are counted by type, if new ones can be ordered.",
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
    servers_intro = (
        "All server types, whatever their status, with the cheapest current prices in "
        "USD."
    )
    unavailable = sum(
        s.min_price is None or not Status(s.status).is_orderable for s in servers
    )
    if unavailable:
        servers_intro += (
            f" {unavailable} of them cannot be ordered now, due to their status or as "
            "they have no current price; these are not counted as available."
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
                servers_intro,
                efficiency_note(),
                server_table(servers),
            )
            if servers
            else "",
            join(
                f"## Databases ({database_count})",
                f"{DATABASE_LIST_NOTE} {DATABASE_STORAGE_NOTE}",
                databases_table,
            )
            if databases_table
            else "",
            join(f"## Storage types ({len(storages)})", storage_table(storages))
            if storages
            else "",
        )
        + "\n"
    )


def server_list(servers: list, search: str, best_price, benchmark: str | None) -> str:
    """The results of a server search. `search` describes the search, `best_price` is
    the `BestPriceAllocation` used in it, and `benchmark` names the selected one."""
    text = "No servers found."
    if servers:
        table = server_table(
            servers, with_vendor=True, with_monthly=True, benchmark=benchmark
        )
        text = join(efficiency_note(best_price), table)
    return join("## Servers", search, text) + "\n"


def database_list(databases_table: str, search: str, with_storage: bool) -> str:
    """The results of a database search. `search` describes the search, and
    `with_storage` tells if the prices include the storage selected in it."""
    text = "No databases found."
    if databases_table:
        note = DATABASE_LIST_NOTE
        if not with_storage:
            note += " " + DATABASE_STORAGE_NOTE
        text = join(note, databases_table)
    return join("## Databases", search, text) + "\n"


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
            rows.append([field["name"]] + [_spec_value(field, v) for v in values])
        if rows:
            note = INBOUND_TRAFFIC_NOTE if category == "network" else ""
            sections.append(join(f"### {title}", note, table(header, rows)))

    def efficiency(price_field: str) -> list[str]:
        return [
            number(s.score / getattr(s, price_field))
            if s.score and getattr(s, price_field)
            else "-"
            for s, _ in servers
        ]

    prices = [
        ["On-demand $/hour"] + [price(s.min_price_ondemand) for s, _ in servers],
        ["On-demand $/month"]
        + [price(s.min_price_ondemand_monthly) for s, _ in servers],
        ["Spot $/hour"] + [price(s.min_price_spot) for s, _ in servers],
        ["SCore (multi-core)"] + [number(s.score) for s, _ in servers],
        [f"{EFFICIENCY} (best price)"] + efficiency("min_price"),
        [f"{EFFICIENCY} (on-demand)"] + efficiency("min_price_ondemand"),
        [f"{EFFICIENCY} (spot)"] + efficiency("min_price_spot"),
    ]
    sections.append(
        join(
            "### Prices and scores",
            "The cheapest current prices in any region, in USD. " + efficiency_note(),
            table(header, prices),
        )
    )
    benchmarks = render_benchmarks(
        [Resource(label, scores) for label, (_, scores) in zip(labels, servers)], meta
    )
    return (
        join(
            "## Compared servers",
            compared,
            "## Specifications",
            *sections,
            join("## Benchmarks", benchmarks) if benchmarks else "",
        )
        + "\n"
    )


def compare_databases(databases: list, meta: dict) -> str:
    """Databases side by side: their specs, prices and benchmarks.

    `databases` are `DatabaseDetails` items. Only their current prices are shown."""
    labels = [
        f"{d.database['vendor_id']}/{d.database['api_reference']}" for d in databases
    ]
    header = ["Field"] + labels
    compared = bullets(
        (label, page_url("database", *label.split("/", 1), md=True)) for label in labels
    )
    sections = []
    for title, fields in [
        ("Metadata", ["display_name", "status", "server_id"] + DATABASE_METADATA)
    ] + DATABASE_SPEC_SECTIONS:
        rows = []
        for field in fields:
            values = [d.database.get(field) for d in databases]
            if field == "server_id":  # an internal number for gcp
                values = [d.server and d.server["api_reference"] for d in databases]
            if all(v in (None, [], "") for v in values):
                continue
            unit = DATABASE_UNITS.get(field)
            rows.append([_field_name(field)] + [_with_unit(v, unit) for v in values])
        if rows:
            sections.append(join(f"### {title}", table(header, rows)))
    current_prices = [[] if d.last_known_prices else d.prices for d in databases]
    rows = []
    for config in _ha_labels([p for prices in current_prices for p in prices]):
        row = [f"{config} $/hour"]
        for prices in current_prices:
            found = [
                p.price
                for p in prices
                if ha_label(p) == config and p.allocation == Allocation.ONDEMAND
            ]
            row.append(price(min(found)) if found else "-")
        rows.append(row)
    if rows:
        sections.append(
            join(
                "### Prices",
                "The cheapest current on-demand price in any region per high availability "
                f"configuration, in USD. {DATABASE_STORAGE_NOTE}",
                table(header, rows),
            )
        )
    benchmarks = render_benchmarks(
        [Resource(label, d.benchmarks) for label, d in zip(labels, databases)],
        meta,
    )
    return (
        join(
            "## Compared databases",
            compared,
            "## Specifications",
            *sections,
            join("## Benchmarks", benchmarks) if benchmarks else "",
        )
        + "\n"
    )
