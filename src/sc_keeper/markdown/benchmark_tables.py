"""The benchmark sections of the Markdown server and database pages.

`BENCHMARK_SECTIONS` follows the benchmark cards of the sparecores.com server page,
in their order. Benchmarks not listed here are left out of the Markdown pages, so a
new benchmark shows up only once it is added here.

A `Section` is a `###` heading with an optional text, followed by its blocks. Each
block renders its own benchmarks:

- before the values, a legend of its benchmarks: name, ID, unit, "lower is better"
  when so, description and the note of the benchmark, and the descriptions of the
  config fields used;
- `Values`: one value per benchmark, as bullets;
- `Grid`: tables of config fields as rows and columns;
- `WorkloadProfiles`: the score of each profile, its description, the note of the
  score (e.g. partial coverage) and its score breakdown table.

Sentences that all benchmarks of a section share in their descriptions or notes are
shown once, at the top of the section.

Each benchmark is rendered once per page, by the first block that lists it.
Benchmarks without results are skipped, and so are the blocks and sections left
empty. With more than one resource (compare pages), each block renders the resources
as columns instead.
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from sc_crawler.table_bases import BenchmarkBase

from .format import escape, join, number, table

SINGLE_RESOURCE = None
"""The resource label of a page about a single server or database."""


@dataclass
class Resource:
    """A server or database with its benchmark scores, as `get_*_benchmarks` returns."""

    label: str | None
    scores: list[dict]

    def by_benchmark(self) -> dict[str, list[dict]]:
        grouped = defaultdict(list)
        for score in self.scores:
            grouped[score["benchmark_id"]].append(score)
        return grouped


def _matches(pattern: str, benchmark_id: str) -> bool:
    if pattern.endswith("*"):
        return benchmark_id.startswith(pattern[:-1])
    return benchmark_id == pattern


def _config_label(x) -> str:
    """A config value as text, e.g. `16.0` as `16`."""
    if x is None:
        return "-"
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x)


def _sort_key(order: list):
    """Sort listed values first, then numbers, then text (by its leading number, e.g.
    `16k` after `1k`), and missing values last."""

    def key(x):
        if x in order:
            return (0, order.index(x), 0, "")
        if x is None:
            return (3, 0, 0, "")
        if isinstance(x, (int, float)):
            return (1, x, 0, "")
        leading = re.match(r"\d+(\.\d+)?", str(x))
        return (2, 0, float(leading.group()) if leading else 0, str(x).lower())

    return key


def _short_id(benchmark_id: str) -> str:
    """A benchmark ID without its family, e.g. `rps` for `redis:rps`: short labels in
    tables, as the legend names the full IDs."""
    return benchmark_id.split(":", 1)[-1]


def short_unit(unit: str | None) -> str:
    """The abbreviation of a unit, e.g. `ops/s` for `Bogo operations per second
    (ops/s)`."""
    if not unit:
        return ""
    abbreviation = re.search(r"\(([^()]+)\)\s*$", unit)
    return abbreviation.group(1) if abbreviation else unit


def _direction(meta, benchmark_id: str) -> str:
    benchmark = meta.get(benchmark_id)
    return " (lower is better)" if benchmark and not benchmark.higher_is_better else ""


def _legend(ids: list[str], meta, fields: list[str], describe: bool) -> str:
    """Bullets on the benchmarks of a block and the config fields it uses."""
    lines = []
    if describe:
        for benchmark_id in ids:
            benchmark = meta[benchmark_id]
            about = ", ".join(
                [f"`{benchmark_id}`"]
                + ([benchmark.unit] if benchmark.unit else [])
                + ([] if benchmark.higher_is_better else ["lower is better"])
            )
            line = f"- **{escape(benchmark.name)}** ({about})"
            if benchmark.description:
                line += ": " + escape(benchmark.description)
            if benchmark.note:
                line += " **Note:** " + escape(benchmark.note)
            lines.append(line)
    else:
        units = {meta[benchmark_id].unit for benchmark_id in ids}
        if len(units) == 1 and None not in units:
            lines.append(f"- Unit: {units.pop()}")
    for name in fields:
        if name in ("benchmark", "subcategory"):
            continue
        for benchmark_id in ids:
            description = (meta[benchmark_id].config_fields or {}).get(name)
            if description:
                lines.append(f"- `{name}`: {escape(description)}")
                break
    return "\n".join(lines)


def _compared_notes(ids: list[str], resources: list[Resource], name) -> str:
    """The notes of the scores and their components on a compare page, e.g. on a partial
    coverage. `name` gives the name of a benchmark by its ID."""
    lines = []
    for resource in resources:
        scores = resource.by_benchmark()
        for benchmark_id in ids:
            if benchmark_id not in scores:
                continue
            score = scores[benchmark_id][0]
            notes = defaultdict(list)  # note -> labels of the components
            for c in (score.get("score_breakdown") or {}).get("components", []):
                if c.get("note"):
                    notes[c["note"]].append(c.get("label") or "-")
            texts = [score["note"]] if score.get("note") else []
            texts += [f"{note} ({', '.join(c)})" for note, c in notes.items()]
            if texts:
                about = f"{resource.label}, {name(benchmark_id)}"
                lines.append(f"- {about}: {escape(' '.join(texts))}")
    return join("Notes:", "\n".join(lines)) if lines else ""


def _sentences(text: str | None) -> list[str]:
    # some descriptions have no space between two sentences
    return re.split(r"(?<=\.) |(?<=\.)(?=[A-Z][a-z]* )", escape(text)) if text else []


def _extract_shared_text(blocks, meta) -> tuple[str, dict]:
    """Sentences that the descriptions, or the notes, of all benchmarks of a section
    share, and the benchmarks without these, so a section tells them only once."""
    ids = [i for block, ids in blocks if block.describe for i in ids]
    if len(ids) < 2:
        return "", meta
    shared_text = []
    updates = defaultdict(dict)
    for attribute, prefix in (("description", ""), ("note", "**Note:** ")):
        texts = {i: _sentences(getattr(meta[i], attribute)) for i in ids}
        shared = [s for s in texts[ids[0]] if all(s in text for text in texts.values())]
        if shared:
            shared_text.append(prefix + " ".join(shared))
        for i, text in texts.items():
            updates[i][attribute] = " ".join(s for s in text if s not in shared)
    benchmarks = {
        i: BenchmarkBase.model_validate(meta[i], from_attributes=True).model_copy(
            update=update
        )
        for i, update in updates.items()
    }
    return join(*shared_text), meta | benchmarks


@dataclass(frozen=True)
class Values:
    """One value per benchmark, as bullets."""

    benchmarks: list[str]
    """Benchmark IDs. A trailing `*` matches every benchmark ID with that prefix."""
    describe: bool = True
    """Include the description of each benchmark in the legend."""

    def select(self, ids: list[str], meta) -> list[str]:
        return ids

    def render(self, ids, resources: list[Resource], meta, level: int) -> str:
        if len(resources) == 1:
            scores = resources[0].by_benchmark()
            lines = []
            for benchmark_id in ids:
                benchmark = meta[benchmark_id]
                about = ", ".join(
                    [f"`{benchmark_id}`"]
                    + ([] if benchmark.higher_is_better else ["lower is better"])
                )
                # e.g. "0.98 ratio" would read odd
                has_unit = benchmark.unit and benchmark.unit != "ratio"
                unit = f" {benchmark.unit}" if has_unit else ""
                score = scores[benchmark_id][0]
                line = (
                    f"- **{escape(benchmark.name)}** ({about}): "
                    f"{number(score['score'])}{unit}"
                )
                if score.get("note"):
                    line += f" ({escape(score['note'])})"
                if self.describe and benchmark.description:
                    line += "\n  " + escape(benchmark.description)
                if benchmark.note:
                    line += "\n  **Note:** " + escape(benchmark.note)
                lines.append(line)
            return "\n".join(lines)
        by_resource = [r.by_benchmark() for r in resources]
        rows = [
            [_short_id(benchmark_id) + _direction(meta, benchmark_id)]
            + [
                number(scores[benchmark_id][0]["score"])
                if scores.get(benchmark_id)
                else "-"
                for scores in by_resource
            ]
            for benchmark_id in ids
        ]
        return join(
            _legend(ids, meta, [], self.describe),
            table(["Benchmark"] + [r.label for r in resources], rows),
            _compared_notes(ids, resources, _short_id),
        )


@dataclass(frozen=True)
class Grid:
    """Tables with config fields as rows and columns.

    The pseudo field `"benchmark"` stands for the benchmark itself, so several
    benchmarks can share a table. Numeric values sort as numbers; `order` overrides
    the order of a field's values (the values not listed follow, sorted).
    """

    benchmarks: list[str]
    """Benchmark IDs. A trailing `*` matches every benchmark ID with that prefix."""
    rows: list[str] = field(default_factory=list)
    """Config fields (or `"benchmark"`) whose values make up the rows."""
    columns: list[str] = field(default_factory=list)
    """Config fields (or `"benchmark"`) whose values make up the columns."""
    split: list[str] = field(default_factory=list)
    """Config fields (or `"subcategory"` of the benchmark): one table per value
    combination, under its own heading."""
    order: dict[str, list] = field(default_factory=dict)
    """Order of the values of a field, when not their sort order."""
    environment: list[str] = field(default_factory=list)
    """Fields of the score's `environment` added as extra columns (not on compare
    pages)."""
    describe: bool = True
    """Include the description of each benchmark in the legend."""

    def select(self, ids: list[str], meta) -> list[str]:
        # splitting by subcategory leaves out the benchmarks without one
        if "subcategory" in self.split:
            return [i for i in ids if meta[i].subcategory]
        return ids

    def _get(self, name: str, score: dict, meta):
        if name == "benchmark":
            return score["benchmark_id"]
        if name == "subcategory":
            return meta[score["benchmark_id"]].subcategory
        return (score.get("config") or {}).get(name)

    def _label(self, name: str, x, meta) -> str:
        if name == "benchmark":
            return _short_id(x) + _direction(meta, x)
        return _config_label(x)

    def _labels(self, names: list[str], key: tuple, meta) -> str:
        if len(names) == 1:
            return self._label(names[0], key[0], meta)
        return ", ".join(
            f"{name}={self._label(name, x, meta)}" for name, x in zip(names, key)
        )

    def _sorted(self, names: list[str], keys, ids: list[str]) -> list[tuple]:
        orders = [
            ids if name == "benchmark" else self.order.get(name, []) for name in names
        ]
        return sorted(
            set(keys),
            key=lambda key: [
                _sort_key(order)(x) for order, x in zip(orders, key, strict=True)
            ],
        )

    def render(self, ids, resources: list[Resource], meta, level: int) -> str:
        single = len(resources) == 1
        row_names = self.rows if single else self.rows + self.columns
        column_names = self.columns if single else []
        cells = defaultdict(dict)  # split key -> (row key, column key) -> score
        for index, resource in enumerate(resources):
            for score in resource.scores:
                if score["benchmark_id"] not in ids or score.get("score") is None:
                    continue
                split_key = tuple(self._get(n, score, meta) for n in self.split)
                row_key = tuple(self._get(n, score, meta) for n in row_names)
                column_key = tuple(self._get(n, score, meta) for n in column_names)
                cells[split_key][(row_key, column_key, index)] = score

        blocks = [
            _legend(ids, meta, self.rows + self.columns + self.split, self.describe)
        ]
        for split_key in self._sorted(self.split, cells.keys(), ids):
            found = cells[split_key]
            row_keys = self._sorted(row_names, [k[0] for k in found], ids)
            column_keys = self._sorted(column_names, [k[1] for k in found], ids)
            if single:
                if column_names:
                    value_headers = [
                        self._labels(column_names, key, meta) for key in column_keys
                    ]
                elif len(ids) == 1:
                    value_headers = [_short_id(ids[0]) + _direction(meta, ids[0])]
                else:
                    value_headers = ["Value"]
                columns = [(key, 0) for key in column_keys]
                headers = row_names + value_headers + self.environment
            else:
                columns = [((), index) for index in range(len(resources))]
                headers = row_names + [r.label for r in resources]
            rows = []
            for row_key in row_keys:
                row = [self._label(n, x, meta) for n, x in zip(row_names, row_key)]
                row_scores = [found.get((row_key, key, i)) for key, i in columns]
                row += [number(s["score"]) if s else "-" for s in row_scores]
                if single and self.environment:
                    environment = next(
                        (s.get("environment") or {} for s in row_scores if s), {}
                    )
                    row += [number(environment.get(n)) for n in self.environment]
                rows.append(row)
            headers = ["Benchmark" if h == "benchmark" else h for h in headers]
            if column_names and column_names != ["benchmark"]:
                # tell what the values in the column headers are
                headers[len(row_names) - 1] += f" ↓ {', '.join(column_names)} →"
            heading = ""
            if self.split:
                if self.split == ["subcategory"]:
                    title = _config_label(split_key[0])
                else:
                    title = ", ".join(
                        f"{n}: {_config_label(x)}"
                        for n, x in zip(self.split, split_key)
                    )
                heading = "#" * (level + 1) + " " + title
            # the notes of the scores of a grid are per measurement details (e.g. CPU
            # usage), shown on hover on sparecores.com, so they are left out
            blocks += [heading, table(headers, rows)]
        return join(*blocks)


@dataclass(frozen=True)
class WorkloadProfiles:
    """The workload profile scores and their breakdown tables.

    Component descriptions are left out: the description of a component's benchmark
    is not scoped to the config the component selects."""

    benchmarks: list[str] = field(default_factory=lambda: ["workload_profile:*"])
    describe: bool = True

    def select(self, ids: list[str], meta) -> list[str]:
        return sorted(ids, key=lambda i: meta[i].name)

    @staticmethod
    def _title(meta, benchmark_id: str) -> str:
        return meta[benchmark_id].name.removeprefix("Workload profile:").strip()

    def render(self, ids, resources: list[Resource], meta, level: int) -> str:
        median = "Scores are relative to the fleet median of 1.0."
        if len(resources) > 1:
            by_resource = [r.by_benchmark() for r in resources]
            rows = [
                [self._title(meta, i)]
                + [number(s[i][0]["score"]) if s.get(i) else "-" for s in by_resource]
                for i in ids
            ]
            return join(
                median,
                table(["Profile"] + [r.label for r in resources], rows),
                _compared_notes(ids, resources, lambda i: self._title(meta, i)),
            )
        scores = resources[0].by_benchmark()
        impact_formulas = dict.fromkeys(
            getattr(meta[i].source, "impact_formula", None) for i in ids
        )
        blocks = [median] + [f"Impact %: {f}" for f in impact_formulas if f]
        for benchmark_id in ids:
            score = scores[benchmark_id][0]
            benchmark = meta[benchmark_id]
            # the label of a component names its benchmark and config, e.g. "Redis
            # RPS (pipeline=1, SET)"; its benchmark (for the unit) is in the source
            component_ids = {
                c.label: c.benchmark_id
                for c in getattr(benchmark.source, "components", None) or []
            }
            rows = []
            for c in (score.get("score_breakdown") or {}).get("components", []):
                component = meta.get(component_ids.get(c.get("label")))
                unit = short_unit(component.unit) if component else ""
                if c.get("higher_is_better") is False:
                    unit = (unit + " (lower is better)").strip()
                rows.append(
                    [
                        c.get("label") or "-",
                        unit or "-",
                        number(c.get("raw")),
                        number(c.get("reference")),
                        number(c.get("normalized")),
                        number(_percent(c.get("weight"))),
                        number(_percent(c.get("weight_share"))),
                        number(c.get("impact")),
                        # e.g. why a component without a measurement scores 0.01
                        c.get("note") or "-",
                    ]
                )
            header = [
                "Component",
                "Unit",
                "Raw",
                "Reference",
                "Normalized",
                "Target weight %",
                "Actual weight %",
                "Impact %",
                "Note",
            ]
            if all(row[-1] == "-" for row in rows):  # no notes
                header, rows = header[:-1], [row[:-1] for row in rows]
            blocks += [
                "#" * (level + 1) + " " + self._title(meta, benchmark_id),
                f"- Score: {number(score['score'])}",
                escape(benchmark.description or ""),
                f"> **Note:** {escape(score['note'])}" if score.get("note") else "",
                join("Score breakdown:", table(header, rows)) if rows else "",
            ]
        return join(*blocks)


def _percent(x):
    return None if x is None else x * 100


@dataclass(frozen=True)
class Section:
    title: str
    blocks: list
    text: str | None = None
    """Shown under the heading, for what the benchmark metadata does not tell."""


def assign_benchmarks(benchmark_ids, meta: dict) -> list[tuple]:
    """The benchmarks each block of `BENCHMARK_SECTIONS` shows, as (section, [(block,
    benchmark IDs)]) pairs; each benchmark goes to the first block that lists it."""
    available = sorted(
        (i for i in set(benchmark_ids) if i in meta), key=lambda i: meta[i].name
    )
    used = set()
    assigned = []
    for section in BENCHMARK_SECTIONS:
        blocks = []
        for block in section.blocks:
            ids = []
            for pattern in block.benchmarks:
                ids += [
                    i
                    for i in available
                    if _matches(pattern, i) and i not in used and i not in ids
                ]
            ids = block.select(ids, meta)
            if ids:
                used.update(ids)
                blocks.append((block, ids))
        if blocks:
            assigned.append((section, blocks))
    return assigned


def render_benchmarks(resources: list[Resource], meta: dict, level: int = 3) -> str:
    """The benchmark sections for one or more resources, `level` deep headings.

    `meta` maps benchmark IDs to their `Benchmark` metadata."""
    benchmark_ids = {
        s["benchmark_id"]
        for r in resources
        for s in r.scores
        if s.get("score") is not None
    }
    sections = []
    for section, blocks in assign_benchmarks(benchmark_ids, meta):
        shared_text, section_meta = _extract_shared_text(blocks, meta)
        sections.append(
            join(
                "#" * level + " " + section.title,
                section.text,
                shared_text,
                *(
                    block.render(ids, resources, section_meta, level)
                    for block, ids in blocks
                ),
            )
        )
    if not sections:
        return ""
    return join("Higher values are better, unless noted.", *sections)


LLM_MODEL_ORDER = [
    "SmolLM-135M.Q4_K_M.gguf",
    "qwen1_5-0_5b-chat-q4_k_m.gguf",
    "gemma-2b.Q4_K_M.gguf",
    "llama-7b.Q4_K_M.gguf",
    "phi-4-q4.gguf",
    "Llama-3.3-70B-Instruct-Q4_K_M.gguf",
]
SINGLE_MULTI = {"cores": ["single", "multi"]}

EXCLUDED_BENCHMARKS = {"bogomips", "stress_ng:cpu_all"}
"""Benchmarks deliberately left out of the Markdown pages (no card on sparecores.com
either); a test checks that every other benchmark is in `BENCHMARK_SECTIONS`."""

BENCHMARK_SECTIONS = [
    Section("SCore", [Values(["stress_ng:best1", "stress_ng:bestn"])]),
    Section("Workload Profiles", [WorkloadProfiles()]),
    Section("GPU Bandwidth and Latency", [Values(["nvbandwidth:*"])]),
    Section(
        "Memory Bandwidth",
        [
            Grid(
                [
                    "membench:bandwidth_read",
                    "membench:bandwidth_write",
                    "membench:bandwidth_copy",
                    "membench:latency",
                ],
                rows=["scope", "size_kb"],
                columns=["benchmark"],
            ),
            Grid(["bw_mem"], rows=["size"], columns=["operation"]),
        ],
    ),
    Section(
        "Compression",
        [
            Grid(
                [
                    "compression_text:compress",
                    "compression_text:decompress",
                    "compression_text:ratio",
                ],
                rows=["algo", "block_size", "compression_level"],
                columns=["benchmark"],
                split=["cores"],
                order=SINGLE_MULTI,
            )
        ],
    ),
    Section("OpenSSL", [Grid(["openssl"], rows=["algo"], columns=["block_size"])]),
    Section(
        "Geekbench",
        [
            Grid(
                ["geekbench:score", "geekbench:*"],
                rows=["benchmark"],
                columns=["cores"],
                order=SINGLE_MULTI,
            )
        ],
    ),
    Section("PassMark CPU", [Values(["passmark:cpu_*"])]),
    Section(
        "PassMark Memory",
        [
            Values(
                [
                    "passmark:memory_mark",
                    "passmark:memory_latency",
                    "passmark:memory_read_cached",
                    "passmark:memory_read_uncached",
                    "passmark:memory_write",
                    "passmark:database_operations",
                ]
            )
        ],
    ),
    Section(
        "Stress-ng Stressors",
        [
            # one table per Benchmark.subcategory; stress_ng IDs without one (best1,
            # bestn, cpu_all, div16) are left out, like on the www card
            Grid(
                ["stress_ng:*"],
                rows=["benchmark"],
                columns=["cores"],
                split=["subcategory"],
                order=SINGLE_MULTI,
                describe=False,
            )
        ],
        text="Descriptions of the stressors: https://github.com/ColinIanKing/stress-ng",
    ),
    Section("Stress-ng div16 Scaling", [Grid(["stress_ng:div16"], rows=["cores"])]),
    Section(
        "LLM Inference Speed",
        [
            Grid(
                [benchmark_id],
                rows=["tokens"],
                columns=["model"],
                order={"model": LLM_MODEL_ORDER},
            )
            for benchmark_id in [
                "llm_speed:prompt_processing",
                "llm_speed:text_generation",
            ]
        ],
    ),
    Section(
        "Static Web Server",
        [
            Grid([benchmark_id], rows=["size"], columns=["connections_per_vcpus"])
            for benchmark_id in [
                "static_web:rps",
                "static_web:rps-extrapolated",
                "static_web:throughput",
                "static_web:throughput-extrapolated",
                "static_web:latency",
            ]
        ],
    ),
    Section(
        "Redis",
        [
            Grid(
                ["redis:rps", "redis:rps-extrapolated", "redis:latency"],
                rows=["pipeline"],
                columns=["benchmark"],
                split=["operation"],
            )
        ],
    ),
    Section(
        "PostgreSQL (pgbench)",
        [
            Values(["pgbench:heavy_read_only:peak", "pgbench:heavy_read_only:single"]),
            Grid(
                ["pgbench:heavy_read_only"],
                rows=["concurrency"],
                environment=["latency_avg_ms"],
            ),
        ],
    ),
]
