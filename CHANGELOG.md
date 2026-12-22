## December 2026

Breaking changes:

- Endpoint paths with a trailing slash (e.g. `/servers/` or
  `/server/{vendor}/{server}/prices/`) return 404 instead of a 307 redirect to the
  path without it, as the redirect target relied on the `Host` header, which a proxy or
  CDN might rewrite (#136)
- `/snapshot/{hash}/server/{vendor}` and `/snapshot/{hash}/database/{vendor}` list
  servers and databases with every status except archived, including `inactive` and
  `retired` ones, so the snapshots also have the available rows that reference the
  types customers still run, such as prices, benchmark scores and descriptions; filter
  on `status` (`active` or `planned-for-retirement`) for the ones that can be ordered
  (#137)
- `total_server_types` of `/stats` renamed to `total_servers`, to be consistent with
  how the Spare Cores Navigator refers to server types everywhere else (#139)
- `Server.hypervisor` field limited to `KVM`, `Xen`, `Nitro`, `Hyper-V` and the new
  `Bare metal` value instead of free text (e.g. `nitro` is now `Nitro` and `QEMU` is
  now `KVM`), so an empty value means unknown
  ([`sparecores-crawler` v0.13.0](https://docs.sparecores.com/crawler/news#v0130-december-1-2026))
  (#131)
- A zero value of the `benchmark_score_min` or `benchmark_score_per_price_min` filter
  of `/servers` and `/databases` without `benchmark_id` returns 400, like any other
  value, instead of being ignored; leave the filter out to not filter by benchmark
  score (#140)

New features:

- Text copies (in Markdown) of the sparecores.com data pages for LLMs and agents,
  under `/text` plus the page's path: `/text/server/{vendor}/{server}`,
  `/text/database/{vendor}/{database}` and `/text/vendor/{vendor}` (any status but
  archived), `/text/vendors`, `/text/regions`, `/text/servers` and `/text/databases`
  (the filters of `/servers` and `/databases` as a table, at most 1000 rows), and
  `/text/servers/compare` and `/text/databases/compare` (up to 10 servers or databases
  side by side). They return `text/markdown` with prices in USD and a `Link` header to
  the HTML page (except for the filtered tables and comparisons), plain-text errors, a
  15-minute cache TTL (5 minutes for 404), and cost 3 to 10 rate-limit credits (#144)
- `/server/{vendor}/{server}/faq` endpoint: the frequently asked questions of a
  server's sparecores.com page, with the answers as plain text (`answer`) and as HTML
  with links only (`answer_html`) (#144)
- `only_active` parameter of `/database/{vendor}/{database}/prices` to also get the
  last known prices of a database that is no longer available (#144)
- `categories` filter of `/servers`: servers in any of the selected categories (e.g.
  `GPU Accelerated`, `Burstable & Budget`), as listed in `categories` of
  `/server/{vendor}/{server}/descriptions`; servers without a description never match
  (#135)
- `tables` parameter of `/stats` to count only the selected tables (e.g.
  `tables=servers`), which is faster without the largest ones, `server_prices` and
  `benchmark_scores`; all tables are counted by default (#139)

Improvements:

- New `price_monthly` field in `/server/{vendor}/{server}/prices`: the monthly price of
  on-demand servers for 730 hours, considering the price tiers, e.g. the monthly caps of
  `hcloud` and `upcloud` (#144)
- `/server_prices` marked as deprecated in the API docs, as it will be removed: use
  `/servers` for the best price of server types, `/server/{vendor}/{server}/prices`
  for the prices of a server type, and `/table/server_prices` or the `/snapshot`
  files (API key required) for all prices (#144)
- `specs` method of `/server/{vendor}/{server}/similar_servers/{by}/{num}` orders the
  servers with equally close specs by how close their SCore is, the ones without a SCore
  last, instead of alphabetically, which listed mostly the servers of a single vendor
  (#144)
- Clearer field names and units in `/table/server/meta`, e.g. `Hardware Virtualization`
  instead of `Hw Virt`, `Included Outbound Traffic` instead of `Outbound Traffic`, and
  the unit of `average_time_to_start` and `scalability` (#144)
- `/benchmark_score_stats` marked as deprecated in the API docs: it is getting slower
  as the data grows and will be removed soon (#138)
- `/debug` responds in milliseconds instead of about 5 seconds, as it is computed
  once per data update (#138)
- `/benchmark_configs` responds in milliseconds instead of seconds (up to minutes
  under load), as it is computed once per data update (#142)
- `/stats` filtered by `vendor` is up to 7 times faster for the vendors with the most
  benchmark scores (e.g. `azure` and `aws`) (#139)
- `/stats` also counts storages, databases, database storages and their prices, and
  the traffic and IPv4 prices (`total_storages`, `total_storage_prices`,
  `total_traffic_prices`, `total_ipv4_prices`, `total_databases`,
  `total_database_prices`, `total_database_storages` and
  `total_database_storage_prices`), also selectable with `tables` (#139)
- New `Server.bootable_storage_ids` field: the storages that can be the boot (OS) disk
  of the server, in the server responses and `/table/server/meta`
  ([`sparecores-crawler` v0.13.1](https://docs.sparecores.com/crawler/news#v0131-december-4-2026))
- New `X-RateLimit-Window` header with the length of the rate limit's sliding window
  in seconds, and the same limits as `RateLimit-Policy` and `RateLimit` headers
  following the IETF draft (e.g. `"default";q=300;w=60` and `"default";a=243;c=3`, one
  quota unit being one credit), all exposed to browsers via CORS (#137)
- `regions` filter of `/servers`, `/databases`, `/server_prices`, `/storage_prices`,
  `/database_storage_prices` and `/traffic_prices` (`region` of `/table/server_prices`
  and `/table/database_price`) marked as deprecated in the API docs, as region IDs are
  not unique across vendors: use `vendor_regions` instead, which names the vendor too,
  e.g. `aws~eu-central-1` (#141)

Fixes:

- A zero value of the `benchmark_score_min`, `benchmark_score_per_price_min`,
  `benchmark_score_stressng_cpu_min` and `benchmark_score_per_price_stressng_cpu_min`
  filters of `/servers` (the last two also of `/server_prices`), and of the
  `benchmark_score_min`, `benchmark_score_per_price_min` and `continuous_backups_min`
  filters of `/databases`, is applied instead of ignored, so it drops the servers and
  databases without a value (#140)
- `score` of `/servers` (with `only_orderable=false`) and the `similar_servers` endpoint
  is filled in for the servers with benchmark scores but without a current price, so
  the `benchmark_score_stressng_cpu_min` filter and the `score` method also find these;
  so is `selected_benchmark_score` of `/servers` (#144)
- `family` method of `/server/{vendor}/{server}/similar_servers/{by}/{num}` returns no
  servers for a server without a known family, instead of the unrelated servers of the
  vendor without a family (#144)
- `min_price_spot`, `min_price_ondemand` and the other prices of `/servers` and
  `/databases` filtered by `countries`, `regions` or `vendor_regions` are empty when there
  is no such price in the selected regions, instead of showing the price of another region
  (#144)

## November 2026

New features:

- `/snapshot/{hash}/...` endpoints (API key required): every table pinned to a database
  hash, tables that reference a vendor split by vendor (scores by vendor and benchmark),
  with available records only, prices in USD and every column except `observed_at`, as
  gzipped columnar JSON. `/snapshot/{hash}` lists the files with checksums. Snapshots
  are built once per hash and shared between instances through S3 (`SNAPSHOT_S3_URI`)
  (#111)
- `/snapshots` list of the database hashes with snapshots (no API key required), newest
  first, with the time each became available: pin the first one to refresh the
  `/snapshot/{hash}/...` files, instead of `database_hash` from `/healthcheck` (#127)
- `/ping` liveness check that answers as long as the process does, without the database
  or the thread pool shared by the other endpoints (unlike `/healthcheck`) (#111)
- `/table/currency` table dump of the `Currency` table (#117)
- `status` filter on `/servers` and `/databases` for records with any of the selected
  statuses (`active`, `planned-for-retirement`, `retired`, `inactive`), combined with
  `only_active` and `only_orderable` (disable `only_orderable` for statuses that are not
  orderable) (#129)

Improvements:

- New `Server.retirement_date` and `Database.retirement_date` fields, bundled disk
  speeds of servers (`storage_read_iops_max`, `storage_write_iops_max`,
  `storage_read_throughput_max`, `storage_write_throughput_max`) and the same per-disk
  speeds in `Server.storages`
  ([`sparecores-crawler` v0.11.1](https://docs.sparecores.com/crawler/news#v0111-november-20-2026)
  and [v0.12.0](https://docs.sparecores.com/crawler/news#v0120-november-21-2026)) (#120)
- Records with the new `ARCHIVED` status (replaced or deliberately dropped records, e.g.
  the old Hetzner datacenter regions) left out of every endpoint, including `/regions`,
  the `/table/...` endpoints and `only_orderable=false` or `only_active=false` queries;
  there is no parameter to include them
  ([`sparecores-crawler` v0.11.0](https://docs.sparecores.com/crawler/news#v0110-november-16-2026))
  (#114)
- New `SC-Data-Hash` and `SC-Data-Published-At` headers: the hash and the publication
  time of the database a response was built from (#111)
- New `database_published_at` and `snapshot_hashes` fields in `/healthcheck`: the
  publication time of the database and the database hashes with snapshots on the
  instance (#111)
- New enum value descriptions in the OpenAPI schema (#115)

Fixes:

- The `family` method of `/server/{vendor}/{server}/similar_servers/{by}/{num}` returns
  the servers of the same series (e.g. `t2d`), and falls back to the same family (a
  broad category at most vendors, e.g. "General Purpose") only when the series is
  unknown or has fewer than 3 other servers (#113, #116)
- `/table/server/meta` names the storage IOPS columns with `IOPS` instead of `Iops`
  (#126)

## October 2026

Breaking changes:

- `Server.gpu_*` and `gpus` fields renamed to `accelerator_*` and `accelerators` in
  responses and `order_by`
  ([`sparecores-crawler` v0.10.0](https://docs.sparecores.com/crawler/news#v0100-october-8-2026));
  the `gpu_*` query parameters keep their names (#104)
- `/servers` `gpu_*` filters match only `accelerator_type=GPU`, except `gpu_max`, which
  also matches servers with non-GPU accelerators; `gpu_manufacturer` and `gpu_family`
  values are GPU-only on `/servers` and `/server_prices`. The new `accelerator_*`
  filters cover all accelerator types (#108)
- `regions` and `vendor_regions` filter values include only active regions; inactive
  ones are rejected with 422 (#108)

New features:

- `accelerator_type`, `accelerator_min`, `accelerator_max`, `accelerator_memory_min` and
  `accelerator_memory_total` filters on `/servers` (any accelerator type), under a new
  `accelerator` filter category (#108)
- `asic_min`, `asic_max`, `asic_memory_min`, `asic_memory_total`, `asic_manufacturer`,
  `asic_family` and `asic_model` filters on `/servers`, under a new `asic` filter
  category, matching all non-GPU accelerators (ASICs, e.g. Google TPUs); `asic_max` also
  matches servers with GPUs or no accelerators (#108)
- `memory_max`, `memory_per_vcpu_min`, `memory_per_vcpu_max`, `gpu_max`, `price_max`,
  `benchmark_score_max` and `benchmark_score_per_vcpu_min` filters on `/servers` (#101)
- `only_active` filter on `/server/{vendor}/{server}/prices`, to include inactive server
  prices
- `/inspector/servers/task_block_reason_codes`,
  `/inspector/databases/task_block_reason_codes`,
  `/inspector/server/{vendor}/{server}/task_block_reason_codes` and
  `/inspector/database/{vendor}/{database}/task_block_reason_codes` endpoints that tell
  why inspector tasks are blocked (#99, #103)

Improvements:

- New `Server.accelerator_type`, `series`, `api_reference_object` and
  `compatible_storage_ids` fields in `/table/server/meta`
  ([`sparecores-crawler` v0.10.0](https://docs.sparecores.com/crawler/news#v0100-october-8-2026))
  (#104)
- New benchmark `subcategory` field in `/benchmark_configs`; configs and server and
  database benchmarks are ordered by the new categories, then subcategory and
  `benchmark_id`
  ([`sparecores-crawler` v0.10.0](https://docs.sparecores.com/crawler/news#v0100-october-8-2026))
  (#104)
- New `Retry-After` header in 429 responses, exposed to browsers via CORS along with the
  `X-RateLimit-*` headers (#102)
- Responses compressed by CloudFront instead of gzip at the origin (#100)
- Package version `<year>.<month>+g<short commit sha>` (e.g. `2026.10+g5e02c8c`), set at
  Docker build time and shown in the API docs and `/healthcheck`, instead of the
  manually bumped (and long stale) `0.3.6` (#106)
- The most recent inspector rules from the sc-crawler GitHub repo, used at Docker build
  time when its version matches the installed `sparecores-crawler`, so rule changes no
  longer need a PyPI release. `/healthcheck` shows the source of the rules in the
  new `inspector_rules` field (#109)

Fixes:

- The values of the `gpu_model` filter no longer include TPU models (e.g. `v5e`), as
  GPUs are now identified by the new `Server.accelerator_type` field instead of model
  name patterns (#104)
- The `X-Total-Count` header of `/servers` is correct with a non-default
  `best_price_allocation` and no filter for orderable servers (#101)
- CORS headers in early 401 and 429 responses, so browsers can read them (#102)
- CORS preflight requests do not charge rate-limit credits or verify tokens
  (#102)
- 401, 429 and rejected preflight responses are not cached (#102)

## September 2026

New features:

- `/table/vendor_compliance_link` table dump of the vendor and compliance framework
  mapping (#97)
- `architecture`, `cpu_allocation`, `network_speed_baseline_min`,
  `network_speed_max_min`, `network_storage_speed_baseline_min` and
  `network_storage_speed_max_min` filters on `/databases`, matched via the identified
  `Database.server_id` (#97)
- `cpu_flags` filter on `/servers` (#97)
- `cpu_hyperthreading` filter on `/servers` (vCPUs > CPU cores) (#97)
- `storage_count_min` filter on `/servers` for the minimum number of bundled storages
  (#98)

Improvements:

- `Authorization` header allowed in CORS requests (#94)
- Bearer tokens verified against several JWKS (#96)

## August 2026

Breaking changes:

- `/databases` drops the `engine` and `wire_protocol` filters, and replaces the
  `engine_versions` filter with `engine_version`, which takes one required major engine
  version (#90)

New features:

- `/ai/assist_database_filters` endpoint for natural-language database filter
  extraction (#90)
- Bearer tokens verified as JWTs (by JWKS) or static tokens, besides token
  introspection (#93)
- `/databases` benchmark filters (`benchmark_id`, by default `pgbench:heavy_read_only`,
  `benchmark_config`, `benchmark_score_min`, `benchmark_score_per_price_min`) and
  `selected_benchmark_score*` ordering (#90)
- `/databases`, `/database/{vendor}/{database}`, `/database/{vendor}/{database}/prices`
  and `/database_storage_prices` endpoints for the managed database (DBaaS) data of
  `sparecores-crawler` (#89)
- `/table/database`, `/table/database_price` and `/table/database_storage` table dump
  endpoints (#89)
- `/databases` filters for the new fields of
  [`sparecores-crawler` v0.8.5](https://docs.sparecores.com/crawler/news#v085-july-31-2026)
  (`wire_protocol`, `max_read_replicas`, monitoring, `connection_pool`,
  `disk_encryption`, `security_features`, `autotuning_apply`, `ha_strategy`, and related
  capabilities) (#89)
- `ha` and `ha_strategy` as `database_price` primary keys: the minimum price is the
  cheapest HA row (#89)
- `BestDatabasePriceAllocation` enum for the `best_price_allocation` parameter of
  `/databases`, without `SPOT_ONLY`, which the schema rejects (#89)

Fixes:

- `/benchmark_score_stats` counts server benchmark scores only, not database scores
  (#91)

## June 2026

Breaking changes:

- `Server.network_speed` field renamed to `network_speed_baseline`
  ([`sparecores-crawler` v0.6.0](https://docs.sparecores.com/crawler/news#v060-june-3-2026))
  (#80)
- `network_speed_min` filter on `/servers` renamed to `network_speed_baseline_min` (#84)

New features:

- `/server/{vendor}/{server}/descriptions` endpoint that returns the
  `ServerDescription` of a single server (#86)
- `hw_virt` filter on `/servers` and `/server_prices` (#84)
- `network_speed_max_min`, `network_storage_speed_baseline_min` and
  `network_storage_speed_max_min` filters on `/servers` (#84)

Improvements:

- New `Vendor` fields (`stopped_server_charged`, `billing_increment_seconds`,
  `minimum_billing_seconds` and `billing_comment`) and `Server` fields (`ecpus`,
  `scalability`, `hw_virt`, `memory_amount_actual`, `network_speed_max`,
  `network_storage_speed_baseline`, `network_storage_speed_max` and
  `average_time_to_start`)
  ([`sparecores-crawler` v0.6.0](https://docs.sparecores.com/crawler/news#v060-june-3-2026))
  (#80)
- Clearer parameter titles and descriptions

Fixes:

- The `/table/server/meta` endpoint returns the right categories for the new server
  columns (`average_time_to_start`, `ecpus`, `scalability`, `hw_virt`) (#82)

## May 2026

Fixes:

- Explicit request error when a table is ordered by a relation instead of a column

## April 2026

New features:

- `/table/server/select` endpoint that returns only the selected `Server` `columns`
  (#74)
- `extra_storage_size`, `extra_storage_type`, `monthly_inbound_traffic` and
  `monthly_outbound_traffic` query parameters on `/servers`. All `min_price` fields and
  the always present `price_breakdown` object include the traffic and storage costs,
  with tiered pricing, and with the built-in server storage deducted from
  `extra_storage_size` (#76)

Fixes:

- `Benchmark.category` field from the database instead of a hardcoded value (#77)
- `order_by` fields that match more than one column no longer rejected with 400 (#75)

## March 2026

New features:

- `/benchmark_score_stats` endpoint for benchmark config and score statistics (#66)
- `countries` and `vendor_regions` filters on `/server/{vendor}/{server}/prices` and
  `/server/{vendor}/{server}/similar_servers/{by}/{num}` (#62)
- `benchmark_score` and `benchmark_score_per_price` ordering options on
  `/server/{vendor}/{server}/similar_servers/{by}/{num}` (#62)
- `currency`, `benchmark_id`, `benchmark_config`, `server_region` and
  `best_price_allocation` query parameters on
  `/server/{vendor}/{server}/similar_servers/{by}/{num}` (#62)
- `network_speed_min`, `cpu_speed_min`, `cpu_l1d_cache_min`, `cpu_l1d_cache_total_min`,
  `cpu_l1i_cache_min`, `cpu_l1i_cache_total_min`, `cpu_l2_cache_min`,
  `cpu_l2_cache_total_min`, `cpu_l3_cache_min` and `cpu_l3_cache_total_min` filters on
  `/servers`, with predefined ranges (#63)

Improvements:

- Content cached by a multi-layer CDN
- Stale cached content served while it is revalidated in the background, and on
  temporary origin errors

Fixes:

- Expired in-memory rate-limit keys cleaned up by a background thread (#65)
- Error responses are not cached (#71)
- Sorted `/server/{vendor}/{server}/benchmarks` results (#69)
- The `/table/server/meta` endpoint returns KiB as the unit of the new CPU cache columns
  (L1d, L1i, L2, L3 and their totals), instead of byte (#67)

## February 2026

Breaking changes:

- Python 3.11 or later required, up from 3.8 (#52)

New features:

- `/stats` endpoint for database table statistics, with optional `vendor` and
  `only_active` filters (#53)
- `/debug` endpoint that shows which servers have benchmark scores (#54)
- Country and region filter on `/servers` (#56)
- `vendor_regions` filter on all endpoints that support the `regions` filter, for more
  precise filtering (#56)
- `best_price_allocation` parameter on `/servers`, to control how the server's "best
  price" is computed (e.g. any price, spot only or on-demand only) (#58)
- `currency` parameter on `/servers`, to convert prices to the requested currency (#58)

Improvements:

- New monthly prices for on-demand servers, with optional capping (#51, #55)
- Float GPU counts, for fractional GPU allocation
- New monthly price caps (calculated from tiered prices) in server and server price
  search results (#55)

Fixes:

- Tiered prices converted to the requested currency in `/server_prices` results (#55)
- The `X-Total-Count` header of `/servers` is correct when ordered by price-derived
  fields without filtering for active servers (#56)
- Server prices without a related server score left out when ordering by score or
  `score_per_price` (#56, #57)
- The `price_max` calculation and currency check on `/server_prices` are correct (#60)

## January 2026

New features:

- OAuth2 Bearer token authentication with configurable security schemes (#50)
- Token introspection for OAuth2 authentication (#50)
- Rate limiting with a Redis backend and an in-memory fallback (#50)
- Credit-based rate limiting, with configurable penalties for different response codes
  (#50)
- CEL (Common Expression Language) expressions for token validation and claim
  extraction, applied in token introspection only
- User authentication and token source tracking
- Optional authentication for specific endpoints (#50)
- `/table/server_prices` table dump with filters, which requires authentication (#49)

Improvements:

- No caching of endpoints that require authentication (#50)
- Inactive server types left out of API responses

Fixes:

- Redis connection errors logged, with a fallback when Redis is unavailable (#50)
- Token active status checked in all authentication flows (#49)
- Self-reference issues in the authentication middleware (#50)
- 401 penalties applied by the rate-limit middleware (#49, #50)
- HTTP 400 for invalid currency codes (#49)
- Correct price currency in conversions (#49)
- Rate-limit middleware runs before the authentication guard, so 401 penalties apply
  (#49, #50)
- The values of the `gpu_model` filter no longer include low-frequency and possibly
  incorrect GPU models (e.g. `5090`, `H20`, `VG1000`)

## October 2024

Breaking changes:

- `/server/{vendor}/{server}` server details endpoint removed; use
  `/v2/server/{vendor}/{server}` instead (#47)

New features:

- Currency table with live exchange rates (#38)
- Similar servers by score per price (#47)
- CPU allocation filter (shared or dedicated)
- Minimum `$Core` (score per price) filter in server searches (#47)

Improvements:

- Exchange rates updated from the ECB by a background thread (#38)
- New minimum server prices in `Server` objects (#47)
- `score_per_price` rounded to 4 digits (#47)

Fixes:

- Servers without a price treated as inactive (#47)
- Descending order by `score_per_price` applied in `/server_prices` (it was ignored)
- Servers without values hidden when filtering by related columns (#47)
- Green energy definition in sync with the crawler

## September 2024

New features:

- `/storage_prices` endpoint with filters (#39)
- `/traffic_prices` endpoint with monthly prices (#42)
- Similar servers endpoint based on hardware specifications (#33, #35)
- `/v2/server/{vendor}/{server}`, `/server/{vendor}/{server}/prices` and
  `/server/{vendor}/{server}/benchmarks` server details endpoints (#35)

Improvements:

- Tiered traffic prices (#42)
- Storage and traffic prices converted to the requested currency (#40, #42)
- Faster full-row lookups (#35)

Fixes:

- Many-to-many relationships do not duplicate rows
- Consistent active price filtering across endpoints
- Tiered price calculation applies only the delta of each tier (#42)
- The `direction` parameter of the `/traffic_prices` endpoint defaults to outbound
  traffic, so the search returns outbound prices unless another direction is requested
  (#43)

## August 2024

Improvements:

- New cache control headers for client-side caching
- Sentry headers allowed in CORS requests
- Page size limit on server price queries, with a lower default page size (#33, #44)
- Server data reloaded every 10 minutes
- Search for servers with over 200 CPUs (#33)

## June 2024

Breaking changes:

- Datacenter renamed to Region across the API (#22)
- Server `memory` field renamed to `memory_amount` (#22)
- Path parameters renamed from generic IDs to descriptive names (e.g. `vendor_id`,
  `server_id`) (#22)

New features:

- Benchmark scores endpoint with full benchmark data (#22)
- `/table/benchmark` table dump of all available benchmarks (#22)
- `SCore` (Spare Cores Score) in API responses (#26)
- Price per `SCore` (`$Core`), with filtering (#26)
- Server queries by the `api_reference` parameter (#22)
- `gpu_memory_total` filter for the total GPU memory (#26)

Improvements:

- Human-friendly column names with categories (#22)
- New `SCore` and `$Core` fields in single server lookups (#26, #27)
- Clearer field descriptions (#22)

Fixes:

- Correct example JSON on `/benchmark_scores` (#22)
- Correct server ID references in subqueries (#22)
- The `score` and `score_per_price` fields are empty (not calculated) when a server has
  no `SCore` (the `stress_ng:cpu_all` benchmark score) or no price (#26, #27)
- Price per score calculations avoid division by zero (#26)
- Lowest prices do not raise `KeyValue` errors (#26)
- Single server lookups return the server with an empty `score_per_price` field, instead
  of an error, when the server has no price (#28)

## May 2024

Breaking changes:

- `/servers` lists servers without price information; the previous `/servers` endpoint
  is now `/server_prices` (#21)

New features:

- AI assistant endpoints for natural-language queries, via OpenAI
- Table metadata endpoints for data exploration (#13)
- `/healthcheck` endpoint with a database check
- Similar servers endpoints, by hardware specifications and by family
- Currency parameter for server and price queries, with automatic conversion
- Freetext search on server IDs and names (#23)
- `compliance_framework` filter with multiple frameworks (#11)
- Country filter for regions (#14)
- Optional total count, for faster queries (#11, #12)
- Server filters: vendor, CPU, memory, storage, GPU, green energy, compliance frameworks
  (e.g. HIPAA, SOC2), architecture (e.g. `x86_64`, `arm64`), storage type, GPU
  manufacturer, family and model, and total GPU memory

Improvements:

- New units of measurement in API responses (#24)
- New endpoint categories in the API docs (#13)
- New `X-Total-Count` header for pagination (#11)
- New request IDs in a custom header (#11, #12)
- Vendor IDs as an enum (#11)
- Consistent examples across all endpoints (#18)

Fixes:

- Enum values not keyed by name, to avoid serialization issues (#20)
- Filter conditions enforced in count queries
- `X-Total-Count` header exposed via CORS (#11)
- Filtered results contain no duplicate servers (#11)
- OpenAPI (Swagger) syntax uses an array instead of a dict (#18)

## April 2024

New features:

- CORS support for cross-origin requests (#5, #7)
- Currency conversion with ECB rates (#7)
- Server listing with multiple filters (#11)
- Green energy filter (#11)
- Architecture filter (#11)

Improvements:

- Nested vendor data in responses (#6, #7)
- Query parameter metadata for frontend filters (#8)
- Response compression (#3)

Fixes:

- A new database session for each request instead of one cached session (#7)
- Server search works with the overlapping compound foreign keys of server prices, as it
  joins the vendor, datacenter, zone and server explicitly
- Exchange rates refresh at most once an hour, instead of on every conversion after the
  first hour
- Filter values coerced to booleans (#8)
- Status filter applied (#8)

## March 2024

Fixes:

- Schema names in line with recent `sparecores-crawler` changes

## February 2024

New features:

- First release: a FastAPI application on the SQLite database of the `sc_data` package
- Database reloaded when the data is updated (#1)
- Server lookup by vendor and API ID
- Server search by CPU and memory
- Swagger (OpenAPI) documentation with examples and response models
