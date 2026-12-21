"""Frequently asked questions about a server, as on its sparecores.com page.

Ported from sc-www's `server-details-faqs.ts`. Each answer is a list of text and
`Link` pieces, written as plain text, as HTML with links only, or as Markdown.
"""

from dataclasses import dataclass
from html import escape as html_escape

from sc_crawler.table_fields import Allocation

from .format import number, page_url, price, value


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
    return f"{number(memory_mib / 1024, 4)} GiB" if memory_mib else "unknown amount"


def storage_text(size_gb) -> str:
    """Storage size as on sparecores.com, e.g. `450 GB` or `1.2 TB`."""
    if not size_gb:
        return "0 GB"
    if size_gb < 1000:
        return f"{number(size_gb, 4)} GB"
    return f"{number(size_gb / 1000, 3)} TB"


def server_link(server, with_vendor: bool = False) -> Link:
    """A link to the sparecores.com page of a server (a dict or a model)."""
    get = server.get if isinstance(server, dict) else server.__getattribute__
    text = get("display_name") + (f" ({get('vendor_id')})" if with_vendor else "")
    parts = ("server", get("vendor_id"), get("api_reference"))
    return Link(text, page_url(*parts), page_url(*parts, md=True))


def _plural(n, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def describe_server(server: dict, vendor, prices: list, available: bool) -> str:
    """The summary sentence of a server page, also the answer of "What is ...?".

    `available` tells if the server can be ordered, i.e. it has active prices."""
    text = (
        f"{server['display_name']} is a {server['description']} server offered by "
        f"{vendor.name} with"
    )
    if server.get("vcpus"):
        text += f" {server['vcpus']} vCPUs"
    elif server.get("cpu_cores"):
        text += f" {server['cpu_cores']} CPUs"
    text += (
        f", {memory_text(server.get('memory_amount'))} of memory and "
        f"{storage_text(server.get('storage_size'))} of storage."
    )
    if prices:
        cheapest = min(prices, key=lambda p: p.price)
        verb = "starts at" if available else "was last known at"
        text += f" The pricing {verb} {price(cheapest.price)} USD per hour."
    return text


def _specs(server: dict) -> str:
    vcpus = server.get("vcpus") or 0
    cores = server.get("cpu_cores")
    cpu = " ".join(
        x
        for x in (
            server.get("cpu_manufacturer"),
            server.get("cpu_family"),
            server.get("cpu_model"),
        )
        if x
    )
    accelerators = server.get("accelerator_count") or 0
    accelerator = " ".join(
        x
        for x in (
            server.get("accelerator_manufacturer"),
            server.get("accelerator_family"),
            server.get("accelerator_model"),
        )
        if x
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
        f"{number(accelerators, 4)} {accelerator + ' ' if accelerator else ''}"
        f"accelerator{'' if accelerators == 1 else 's'}"
        if accelerators
        else "no accelerators"
    )
    return text + ". Additional block storage can be attached as needed."


def _speed(server: dict, benchmarks: list[dict]) -> str:
    name = server["display_name"]
    text = (
        f"We have run {len({b['benchmark_id'] for b in benchmarks})} benchmarks on "
        f"the {name} server, and collected {len(benchmarks)} performance metrics. "
        "Depending on your use case, you might want to look at our memory bandwidth, "
        "compression or OpenSSL speed benchmarks, among others."
    )
    geekbench = next(
        (
            b
            for b in benchmarks
            if b["benchmark_id"] == "geekbench:score"
            and (b.get("config") or {}).get("cores") == "multi"
            and b.get("score")
        ),
        None,
    )
    if geekbench:
        # Geekbench 6 scores are calibrated to 2500 on a Dell Precision 3460
        ratio = geekbench["score"] / 2500
        text += (
            " As a baseline example, the multi-core Geekbench 6 compound score "
            f"suggests that the {name} server is {number(ratio, 2)}x as fast as the "
            "baseline Dell Precision 3460 with a Core i7-12700 processor."
        )
    return text


def _price(server: dict, prices: list, available: bool) -> str:
    name = server["display_name"]
    cheapest = min(prices, key=lambda p: p.price)
    highest = max(prices, key=lambda p: p.price)
    regions = len({(p.vendor_id, p.region_id) for p in prices})
    zones = len({(p.vendor_id, p.region_id, p.zone_id) for p in prices})
    where = f"{_plural(regions, 'region')} ({_plural(zones, 'zone')})"
    if not available:
        return (
            f"The {name} server is currently not available to order. The last known "
            f"pricing started at {price(cheapest.price)} USD per hour in {where}, "
            f"with a maximum price of {price(highest.price)} USD."
        )
    allocations = {p.allocation for p in prices}
    text = (
        f"The pricing for {name} servers starts at {price(cheapest.price)} USD per "
        "hour, but the actual price depends on the selected region, zone"
    )
    if Allocation.SPOT in allocations and Allocation.ONDEMAND in allocations:
        text += " and server allocation method (on-demand versus spot pricing)"
    return text + (
        f": currently, we track the prices in {where} every 5 minutes, and the "
        f"maximum price stands at {price(highest.price)} USD."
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
    similar_by_specs: list,
) -> list[Faq]:
    """The FAQs of a server page.

    Args:
        server: the server as `get_server_dict` returns it.
        vendor: the `Vendor` of the server.
        prices: `ServerPrice` items in USD, as shown on the page.
        available: if the server can be ordered, i.e. it has active prices (its
            status alone does not tell).
        benchmarks: the benchmark scores of the server.
        region_names: display names of the regions with prices.
        zone_count: number of zones with prices.
        similar_by_family: all other sizes in the same series, or family.
        similar_by_specs: servers with similar accelerators, vCPUs and memory.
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
        faqs.append(
            Faq(
                "regions",
                f"Where is the {name} server available?",
                [
                    f"The {name} server is available in "
                    f"{_plural(zone_count, 'availability zone')} of the following "
                    f"{_plural(len(region_names), 'region')}: "
                    f"{', '.join(region_names)}."
                ],
            )
        )
    if similar_by_family:
        group = size_group(server, similar_by_family)
        faqs.append(
            Faq(
                "family",
                f"Are there any other sized servers in the {group}?",
                [
                    f"Yes! In addition to the {name} server, the {group} includes "
                    f"{_plural(len(similar_by_family), 'other size')}: ",
                    *_link_list(similar_by_family),
                    ".",
                ],
            )
        )
    if similar_by_specs:
        faqs.append(
            Faq(
                "similar",
                f"What other servers offer similar performance to {name}?",
                [
                    "Looking at the number of accelerators, vCPUs, and memory amount, "
                    f"the following {_plural(len(similar_by_specs), 'server')} come "
                    "with similar specs: ",
                    *_link_list(similar_by_specs),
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
    return f"{server.get('family') or 'same'} server family"


def _link_list(servers: list) -> list:
    pieces = []
    for i, server in enumerate(servers):
        if i:
            pieces.append(", ")
        pieces.append(server_link(server, with_vendor=True))
    return pieces
