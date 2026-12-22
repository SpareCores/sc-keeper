The Spare Cores Navigator API lets you programmatically explore cloud
resources across providers in a standardized format, covering pricing,
hardware specifications, benchmark performance, and cost-efficiency metrics.

It is designed for FinOps engineers, data scientists, and platform teams,
who prefer working with empirical and structured data rather than vendor
heuristics.

For an overview of the Navigator, its data and licenses, see
<https://docs.sparecores.com/overview>.

If you prefer to explore the data visually before integrating the API, the
web interface exposes the same underlying dataset at
<https://sparecores.com/servers>.

## Getting Started

The base URL of the API is `https://keeper.sparecores.net`, and most endpoints
can be called without authentication. For example, list the 5 cheapest servers
with at least 8 vCPUs:

```shell
curl "https://keeper.sparecores.net/servers?vcpus_min=8&limit=5"
```

The search endpoints, such as `/servers` or `/databases`, share the
following query parameters:

- `limit` and `page` for pagination (`limit=-1` returns all results)
- `order_by` and `order_dir` for sorting, e.g. by `min_price` (the default
  of `/servers`)
- `add_total_count_header=true` to get the number of all matching results in
  the `X-Total-Count` response header

Invalid parameters return a 422 response, listing the problems in its
`detail` field. For the 429 and 503 responses, see Rate Limiting below.

For more example requests, such as ranking servers by a benchmark or looking
up the prices of a server, see <https://docs.sparecores.com/api/examples>.

The fields of most responses follow the database schema, described at
<https://docs.sparecores.com/schemas>.

## Open Source & Self-Hosting

The entire Navigator stack is open source and designed to be inspectable,
reproducible, and self-hostable:

- FastAPI implementation of this service:
  <https://github.com/SpareCores/sc-keeper>
- Database schemas and ETL tooling:
  <https://github.com/SpareCores/sc-crawler>
- Underlying data on cloud servers, regions, zones, storages and more:
  <https://github.com/SpareCores/sc-data-dumps>
- Raw hardware inspection and performance benchmarking logs:
  <https://github.com/SpareCores/sc-inspector-data>

Source code is licensed under **MPL 2.0**, raw data records under
**CC BY-SA 4.0**, compiled SQLite database under **BSL 1.1**.

## Web Pages as Text

The data pages of sparecores.com have text copies in Markdown, for LLMs and agents, at
the page's URL plus `.md`, e.g. <https://sparecores.com/server/aws/m7g.2xlarge.md>.
This API serves them under `/text` plus the page's path, without `.md` (e.g.
`/text/server/aws/m7g.2xlarge`): servers, managed databases and vendors of any status
but archived, the lists of vendors and regions, server and database tables with the
filters of `/servers` and `/databases`, and comparisons of up to 10 servers or
databases. Responses are `text/markdown`, with a `Link` header to the HTML page they
copy (except for the filtered tables and comparisons); errors are plain text.

Prefer the `sparecores.com` URLs in your integrations: those are the addresses that the
pages link to, and the `/text` endpoints are mainly there to serve them.

## Caching

Responses are served via reverse proxy and CDN with a 15-minute to 1-hour
cache TTL for most endpoints. For real-time access, lower-latency
requirements, or custom caching strategies, feel free to reach out -- we are
happy to discuss what works best for your use case.

## Data Versions and Snapshots

The data is updated about once or twice an hour. Every response says which version
of the database it was built from:

- `SC-Data-Hash`: the hash of the database, also returned as `database_hash`
  by `/healthcheck`
- `SC-Data-Published-At`: when that version was published, e.g.
  `2026-11-07T22:47:08Z`

To read several tables from the same version, use the `/snapshot` endpoints (API
key required, see Authentication below). They serve each table as a file pinned
to a database hash, with tables that reference a vendor split by vendor, e.g.
`/snapshot/{hash}/server_price/aws`, with only available records (except servers
and databases, listed with every status but `archived`) and prices in USD. The
responses are columnar JSON (one array per column, with one element per row),
sent gzipped: send `Accept-Encoding: gzip` (curl: `--compressed`).
`/snapshot/{hash}` lists every file of a hash with a checksum, so you can skip
files that didn't change since your last refresh. It is columnar JSON too:
`{"path": [...], "rows": [...], "sha256": [...]}`, with one element per file.
`/snapshots` (public) lists the database hashes with snapshots, newest first.

1. Take the first (newest) hash from `/snapshots`, and fetch every snapshot with
   it.
2. On a 503 of type `/problems/snapshot-preparing`, the instance is still
   downloading or building that hash: retry the same request after the
   `Retry-After` header's seconds, for about a minute at most, then continue
   with step 3.
3. On a 404 of type `/problems/snapshot-not-available`, switch to the
   `current` hash in the response body, and fetch again what you already
   fetched. If that also returns 404, try again later.
4. Any other 404 (type `/problems/not-found`) is an unknown table or vendor, or
   a malformed id: don't retry. A benchmark without scores gets empty arrays.

A hash's snapshots stay available for at least a day after they were first
built.

## Rate Limiting

Credit-based rate limiting with a 1-minute sliding window:

- Default: 300 credits/minute
- Cost per request: 1 credit (standard) with some exceptions for heavier
  queries, e.g. `/servers` (3 credits), `/server_prices` (5 credits) or the
  `/text` pages (3 to 10 credits)
- Tracking: per authenticated user or IP address
- Headers: `X-RateLimit-Limit` (credits per window), `X-RateLimit-Window`
  (the window's length in seconds), `X-RateLimit-Cost` (credits charged for
  the request) and `X-RateLimit-Remaining` (credits left in the window)
- The same in the format of the IETF draft
  [RateLimit header fields for HTTP](https://datatracker.ietf.org/doc/draft-ietf-httpapi-ratelimit-headers/),
  with one quota unit being one credit: `RateLimit-Policy` (e.g.
  `"default";q=300;w=60`) and `RateLimit` with the remaining credits and the
  request's cost (e.g. `"default";a=243;c=3`)
- There is no reset time: as the window slides, credits are freed gradually,
  60 seconds after the request that used them
- Status code returned in case of rate limit exceeded: 429, with a
  `Retry-After` header indicating the number of seconds to wait. If the cost
  of a single request is higher than the credit limit, the 429 response has
  no `Retry-After` (nor `X-RateLimit-Remaining` and `RateLimit`) header, as
  retrying will never succeed.

Furthermore, the number of concurrent heavy requests per worker might also
be limited to avoid overloading the serving cluster or database; in such
case, a 503 response will be returned.

Temporary errors (such as 429 or 503 status codes) should be retried with
exponential backoff, waiting at least the number of seconds in the
`Retry-After` header when present. A 429 without `Retry-After` should not be
retried.

The default limits are intended to support exploration and prototyping. If
you are building something larger, we are glad to help you scale access
responsibly.

## Authentication

Authentication is optional for most exploratory use cases, but required for
some endpoints, such as `/snapshot`. Without it, a request to `/servers`,
`/databases`, the prices of a server or database, or similar servers can
filter on one country (`countries`) and up to three regions
(`vendor_regions`, counted together with the deprecated `regions` of
`/servers` and `/databases`), returning a 400 response for more, and similar
servers can't be searched by `benchmark_id` (401).

Personal API keys are free and self-serve: sign up for an individual account
at <https://sparecores.com>, then create a long-lived API key in your account
settings. Personal keys are covered by the fair use policy below.

Organization access, higher rate limits, and commercial use beyond fair use
require a separate agreement -- contact us.

To authenticate, send your API key in the `Authorization` header of each
request: `Authorization: Bearer <token>`. An invalid token returns a 401
response.

## Fair Use & Commercial Use

This public API is provided under a fair use policy to ensure availability
for all users and to facilitate the evaluation of integrating the Navigator
data into your products.

Organization accounts, production-grade commercial use, high-volume access,
integration partnerships are welcome, under a separate agreement. If you are
experimenting, building a prototype, or considering deeper integration, we would
love to hear what you are working on and help you find the best setup.
