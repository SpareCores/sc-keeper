"""Frequently asked questions about a server, as on its sparecores.com page.

Ported from sc-www's `server-details-faqs.ts`. Each answer is a list of text and
`Link` pieces, written as plain text, as HTML with links only, or as Markdown.
"""

from dataclasses import dataclass
from html import escape as html_escape

from sc_crawler.table_fields import Allocation, Status

from .format import number, page_url, price, product_name, quantity, value


@dataclass(frozen=True)
class Link:
    text: str
    url: str
    md_url: str | None = None
    """The URL in Markdown, e.g. the `.md` copy of a sparecores.com page."""


@dataclass(frozen=True)
class Faq:
    id: str
    question: str
    answer: list
    """Text and `Link` pieces."""

    def text(self) -> str:
        return "".join(p.text if isinstance(p, Link) else p for p in self.answer)

    def html(self) -> str:
        return "".join(
            f'<a href="{html_escape(p.url)}">{html_escape(p.text)}</a>'
            if isinstance(p, Link)
            else html_escape(p)
            for p in self.answer
        )

    def markdown(self) -> str:
        return "".join(
            f"[{p.text}]({p.md_url or p.url})" if isinstance(p, Link) else p
            for p in self.answer
        )


def memory_text(memory_mib) -> str:
    return f"{quantity(memory_mib / 1024)} GiB" if memory_mib else "unknown amount"


def storage_text(size_gb) -> str:
    """Storage size as on sparecores.com, e.g. `450 GB` or `1.2 TB`."""
    if not size_gb:
        return "0 GB"
    if size_gb < 1000:
        return f"{quantity(size_gb)} GB"
    return f"{number(size_gb / 1000, 3)} TB"


def server_link(server, with_vendor: bool = False) -> Link:
    """A link to the sparecores.com page of a server (a dict or a model)."""
    get = server.get if isinstance(server, dict) else server.__getattribute__
    text = get("display_name") + (f" ({get('vendor_id')})" if with_vendor else "")
    parts = ("server", get("vendor_id"), get("api_reference"))
    return Link(text, page_url(*parts), page_url(*parts, md=True))


def _plural(n, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


ALLOCATION_LABELS = {
    Allocation.ONDEMAND: "on-demand",
    Allocation.RESERVED: "as reserved",
    Allocation.SPOT: "as a spot instance",
}


def _starting_prices(prices: list) -> str:
    """The cheapest price of each allocation, e.g. `0.1 USD per hour on-demand and 0.03
    USD per hour as a spot instance`."""
    cheapest = {
        label: min(p.price for p in prices if p.allocation == allocation)
        for allocation, label in ALLOCATION_LABELS.items()
        if any(p.allocation == allocation for p in prices)
    }
    return " and ".join(
        f"{price(amount)} USD per hour {label}" for label, amount in cheapest.items()
    )


def describe_server(server: dict, vendor, prices: list, available: bool) -> str:
    """The summary sentence of a server page, also the answer of "What is ...?".

    `available` tells if the server has active prices."""
    text = server["display_name"]
    if server.get("description"):
        text += f" ({server['description']})"
    text += f" is a server offered by {vendor.name} with"
    if server.get("vcpus"):
        text += f" {server['vcpus']} vCPUs"
    elif server.get("cpu_cores"):
        text += f" {server['cpu_cores']} CPUs"
    text += (
        f", {memory_text(server.get('memory_amount'))} of memory and "
        f"{storage_text(server.get('storage_size'))} of storage."
    )
    if prices:
        starts = "The pricing starts" if available else "The last known pricing started"
        text += f" {starts} at {_starting_prices(prices)}."
    return text


def _specs(server: dict) -> str:
    vcpus = server.get("vcpus") or 0
    cores = server.get("cpu_cores")
    cpu = product_name(
        server.get("cpu_manufacturer"),
        server.get("cpu_family"),
        server.get("cpu_model"),
    )
    accelerators = server.get("accelerator_count") or 0
    accelerator = product_name(
        server.get("accelerator_manufacturer"),
        server.get("accelerator_family"),
        server.get("accelerator_model"),
    )
    text = (
        f"The {server['display_name']} server is equipped with "
        f"{_plural(vcpus, 'logical CPU core')} on "
        f"{cores or 'an unknown number of'} {cpu + ' ' if cpu else ''}physical CPU "
        f"core{'' if cores == 1 else 's'}"
    )
    if server.get("cpu_speed"):
        text += f" running at max. {number(server['cpu_speed'], 3)} GHz"
    text += f", {memory_text(server.get('memory_amount'))} of "
    if server.get("memory_generation"):
        text += f"{value(server['memory_generation'])} "
    text += "memory"
    if server.get("memory_speed"):
        text += f" with {server['memory_speed']} MHz clock rate"
    text += f", {storage_text(server.get('storage_size'))} of "
    if server.get("storage_type"):
        text += f"{value(server['storage_type'])} "
    text += "storage, and "
    text += (
        f"{quantity(accelerators)} {accelerator + ' ' if accelerator else ''}"
        f"accelerator{'' if accelerators == 1 else 's'}"
        if accelerators
        else "no accelerators"
    )
    text += "."
    if server.get("compatible_storage_ids"):
        text += " Additional block storage can be attached as needed."
    return text


def _speed(server: dict, benchmarks: list[dict]) -> str:
    benchmark_count = len({b["benchmark_id"] for b in benchmarks})
    return (
        f"We have run {_plural(benchmark_count, 'benchmark')} on the "
        f"{server['display_name']} server, and collected "
        f"{_plural(len(benchmarks), 'performance metric')}. "
        "Depending on your use case, you might want to look at our memory bandwidth, "
        "compression or OpenSSL speed benchmarks, among others."
    )


def _not_orderable(server: dict) -> str:
    """Notes that a server with prices cannot be ordered."""
    status = Status(server["status"])
    if status.is_orderable:
        return ""
    if status == Status.RETIRED:
        return (
            f"New {server['display_name']} servers cannot be ordered, but there are "
            "still prices for the customers running them. "
        )
    return (
        f"New {server['display_name']} servers currently cannot be ordered, although "
        "their prices are still published. "
    )


def _price(server: dict, prices: list, available: bool) -> str:
    name = server["display_name"]
    highest = f"{price(max(p.price for p in prices))} USD per hour"
    regions = len({(p.vendor_id, p.region_id) for p in prices})
    zones = len({(p.vendor_id, p.region_id, p.zone_id) for p in prices})
    where = f"{_plural(regions, 'region')} ({_plural(zones, 'zone')})"
    if not available:
        return (
            f"The {name} server is currently not available to order. The last known "
            f"pricing started at {_starting_prices(prices)}, based on the prices in "
            f"{where}, and the highest price was {highest}."
        )
    return _not_orderable(server) + (
        f"The pricing for {name} servers starts at {_starting_prices(prices)}, but the "
        "actual price depends on the selected region and zone: currently, we track the "
        f"prices in {where}, and the highest price is {highest}."
    )


def build_server_faqs(
    server: dict,
    vendor,
    prices: list,
    available: bool,
    benchmarks: list[dict],
    region_names: list[str],
    zone_count: int,
    similar_by_family: list,
    family_size: int,
    similar_by_specs: list,
    similar_by_score: list,
) -> list[Faq]:
    """The FAQs of a server page.

    Args:
        server: the server as `get_server_dict` returns it.
        vendor: the `Vendor` of the server.
        prices: `ServerPrice` items in USD, as shown on the page.
        available: if the server has active prices. Without these, it cannot be
            ordered, whatever its status. A retired server might still have some, for
            the customers running it.
        benchmarks: the benchmark scores of the server.
        region_names: display names of the regions with prices.
        zone_count: number of zones with prices.
        similar_by_family: other sizes in the same series, or the closest in the family.
        family_size: number of all other sizes in the series or family.
        similar_by_specs: servers with similar accelerators, vCPUs and memory.
        similar_by_score: servers with the closest SCore, empty if it has no SCore.
    """
    name = server["display_name"]
    faqs = [
        Faq(
            "what",
            f"What is {name}?",
            [describe_server(server, vendor, prices, available)],
        ),
        Faq("specs", f"What are the specs of the {name} server?", [_specs(server)]),
    ]
    if benchmarks:
        faqs.append(
            Faq(
                "speed", f"How fast is the {name} server?", [_speed(server, benchmarks)]
            )
        )
    if prices:
        faqs.append(
            Faq(
                "price",
                f"How much does the {name} server cost?",
                [_price(server, prices, available)],
            )
        )
    provider = [f"The {name} server is offered by {vendor.name}"]
    if vendor.founding_year:
        provider.append(f", founded in {vendor.founding_year}")
    location = ", ".join(x for x in (vendor.state, vendor.country_id) if x)
    if location:
        provider.append(f", headquartered in {location}")
    provider.append(".")
    if vendor.homepage:
        provider += [
            " For more information, visit the ",
            Link(f"{vendor.name} homepage", vendor.homepage),
            ".",
        ]
    faqs.append(Faq("provider", f"Who is the provider of the {name} server?", provider))
    if region_names:
        status = Status(server["status"])
        if not available:
            availability = (
                "is currently not available to order. It was last available in"
            )
        elif status.is_orderable:
            availability = "is available in"
        elif status == Status.RETIRED:
            availability = "cannot be ordered anymore, but still has prices in"
        else:
            availability = "currently cannot be ordered, but still has prices in"
        faqs.append(
            Faq(
                "regions",
                f"Where is the {name} server available?",
                [
                    f"The {name} server {availability} "
                    f"{_plural(zone_count, 'availability zone')} of the following "
                    f"{_plural(len(region_names), 'region')}: "
                    f"{', '.join(region_names)}."
                ],
            )
        )
    if similar_by_family:
        group = size_group(server, similar_by_family)
        sizes = _plural(family_size, "other size")
        if len(similar_by_family) < family_size:
            sizes += f", the closest {len(similar_by_family)} in size being"
        faqs.append(
            Faq(
                "family",
                f"Are there any other sized servers in the {group}?",
                [
                    f"Yes! In addition to the {name} server, the {group} includes "
                    f"{sizes}: ",
                    *_link_list(similar_by_family),
                    ".",
                ],
            )
        )
    similar = similar_by_score or similar_by_specs
    if similar:
        if similar_by_score:
            reason = "have the closest performance, measured by the multi-core SCore: "
        else:
            reason = (
                "have similar specs (accelerators, vCPUs and memory), as we have no "
                f"SCore for {name}: "
            )
        faqs.append(
            Faq(
                "similar",
                f"What other servers offer similar performance to {name}?",
                [
                    f"The following servers {reason}",
                    *_link_list(similar),
                    ".",
                ],
            )
        )
    return faqs


def size_group(server: dict, others: list) -> str:
    """What the other sizes of a server share: its series (e.g. `m7g series`) when
    they all belong to it, else its family (e.g. `General Purpose server family`)."""
    series = server.get("series")
    if series and all(o.series == series for o in others):
        return f"{series} series"
    return f"{server['family']} server family"


def _link_list(servers: list) -> list:
    pieces = []
    for i, server in enumerate(servers):
        if i:
            pieces.append(", ")
        pieces.append(server_link(server, with_vendor=True))
    return pieces
