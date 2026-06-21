# Search Typeahead System

A search typeahead (autocomplete) system, similar to the suggestion feature in
search engines and e-commerce sites. It suggests popular search queries while
the user types, supports search submissions, updates query popularity, and uses
a distributed cache to serve suggestions with low latency.

Built with **Python + FastAPI** (backend) and plain **HTML/CSS/JS** (frontend).
The emphasis is the backend data-system design: how query-count data is stored,
how suggestions are served quickly, how the cache is distributed, and how write
pressure is reduced.

---

## 1. Overview

The application provides:

1. As the user types, it shows up to **10 suggestions sorted by search count**.
2. A **UI** for searching and displaying suggestions.
3. A backend **dummy search API** that returns `{"message": "Searched"}`.
4. On every search submission, the **query-count data store is updated**.
5. A designed approach for **storing query-count data** and **caching** for low
   latency.
6. A cache layer **distributed using consistent hashing**.
7. **Trending searches.**
8. **Batch writes** for search-count updates.

---

## 2. Dataset

The store expects rows of `(query, count)`. This project uses **Peter Norvig's
n-gram frequency lists**, derived from the Google Web Trillion Word Corpus — a
real, open-source dataset of phrases with real frequency counts, freely
downloadable with no login.

* `count_2w.txt` — ~250,000 two-word phrases with counts (used here)
* `count_1w.txt` — ~333,000 single words with counts (also supported)

Both exceed the 100,000-query minimum. Each line is `phrase<TAB>count`. The
loader lower-cases text, drops non-text/namespaced entries, and aggregates
duplicate queries by summing counts.

```
query           count
credit card     25786880
new york        6306695
credit report   3004302
...
```

---

## 3. Quick start

```bash
# 1. create a virtual env and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. download and load the dataset (~250k queries, no login, ~5 MB)
curl -o data/count_2w.txt https://norvig.com/ngrams/count_2w.txt
python scripts/load_dataset.py --source norvig --input data/count_2w.txt --reset

# 3. run the app
uvicorn app.main:app --reload

# 4. open the UI
open http://127.0.0.1:8000
```

Loader options: `--source norvig|wikimedia|csv`, `--limit N` (keep top-N by
count), `--min-count K` (drop the long tail), `--reset` (rebuild the DB). A tiny
`data/sample_queries.csv` is included for a quick smoke test
(`--source csv --input data/sample_queries.csv`).

---

## 4. Functional behaviour

### 4.1 Typeahead suggestions
For a typed prefix, the system returns suggestions that:
* number **at most 10**,
* **start with the prefix**,
* are **sorted by count (descending)**,
* handle **empty / missing / mixed-case** input and **no-match** prefixes
  gracefully (empty input → empty list, prefixes are lower-cased, no match →
  empty list).

The UI **debounces** input so it does not call the backend on every keystroke.

### 4.2 Search submission
When a search is submitted, the backend returns the dummy response
`{"message": "Searched"}` and records the query:
* if the query already exists, its count is increased;
* if it does not exist, it is inserted with an initial count;
* the update is reflected in suggestions and trending searches (immediately in
  the recency window, and in stored counts after the next batch flush).

---

## 5. API

Full request/response details are in [docs/api.md](docs/api.md).

| API | Purpose | Behaviour |
|-----|---------|-----------|
| `GET /suggest?q=<prefix>&mode=basic\|recency` | Fetch suggestions | Returns up to 10 prefix-matching suggestions sorted by ranking. |
| `POST /search` `{ "query": "..." }` | Submit a search | Returns `{"message":"Searched"}` and records the submitted query. |
| `GET /cache/debug?prefix=<prefix>` | Debug cache routing | Shows which cache node is responsible for the prefix and whether it is a hit or miss. |
| `GET /trending?n=10` | Trending searches | Returns the most-searched queries within the recency window. |
| `GET /stats` | Reporting | Latency percentiles, cache hit rate, DB read/write counts, and batch write reduction. |

---

## 6. Data storage and caching

**Primary data store — SQLite.** One table
`queries(query PRIMARY KEY, count, last_searched)`. Queries are stored
normalized (lower-cased) so prefix lookups are case-insensitive. A prefix search
is an indexed range scan (`query >= prefix AND query <= prefix + '￿'`) using the
primary-key index; the matched rows are ordered by `count` and the top 10 kept.
SQLite is durable, needs no server, and runs anywhere, which keeps the system
easy to run locally while still allowing real read/write counts to be measured.

**The suggestion flow uses the cache before the store.** On a cache miss the
store is read, the suggestion list is built, and the result is written into the
cache. Subsequent requests for the same prefix are served from the cache.

**Distributed cache.** The cache is split across several logical cache nodes
(`cache-0 … cache-3` by default). Each node is an in-process store with:
* **per-entry TTL** (default 30s) — so stale data does not remain forever;
* **LRU eviction** at a per-node capacity — so memory stays bounded.

**Consistent hashing chooses the owner node.** The cache key is
`"<mode>:<prefix>"`. A hash ring with **virtual nodes** (150 per physical node)
maps each key to exactly one node. Compared with `hash % N`, consistent hashing
only reshuffles ~1/N of keys when a node is added or removed, and virtual nodes
keep each node's share of the key space even. `GET /cache/debug` reports the
routing for any prefix, and on startup the server logs the ring layout and how a
sample of prefixes distributes across the nodes.

---

## 7. Trending searches

The **same** `/suggest` API supports two rankings, selected with `?mode=`:

* **Basic** (`mode=basic`) — sort matching suggestions purely by **overall
  search count**, so historically popular queries appear first.
* **Recency-aware** (`mode=recency`, default) — blend overall popularity with
  recent activity so recently searched queries get higher priority:

  ```
  score = overall_count + recent_count * (RECENCY_BOOST_FRACTION * top_count)
  ```
  where `top_count` is the most popular candidate's count for that prefix, so a
  recent search is worth a fraction of the leader — making the boost work
  whether counts are in the hundreds or the billions.

How the recency-aware version works:

1. **Tracking recent searches** — a sliding window
   (`TRENDING_WINDOW_SECONDS`, default 600s) split into buckets
   (`TRENDING_BUCKETS`, default 10). Each search increments the current bucket;
   `recent_count` is the sum across the live buckets (`app/trending.py`).
2. **Effect on ranking** — `recent_count` feeds the blended score above. In
   recency mode a wider candidate set (`CANDIDATE_LIMIT`, default 50) is pulled
   from the store and re-ranked; each recent search adds
   `RECENCY_BOOST_FRACTION` (default 0.35) of the prefix's top count, so a
   recently-hot query with a modest overall count can still surface.
3. **Avoiding permanent over-ranking** — a query's contributions live only in
   the window's buckets; once those buckets age past the window they are
   dropped, so a short-lived spike's boost decays automatically.
4. **Cache update/invalidation** — when counts change on a batch flush, the
   cached suggestion lists for the prefixes of the changed queries are
   invalidated (up to `MAX_INVALIDATION_PREFIX_LEN`), with the TTL as a backstop
   for deeper prefixes, so new rankings appear without recomputing everything.
5. **Trade-offs** — freshness vs latency vs complexity: a shorter TTL or smaller
   window is fresher but causes more misses and recomputation; a larger
   `RECENCY_BOOST_FRACTION` lets recency dominate, a smaller one barely changes
   order. The defaults are env-configurable.

The difference between the two rankings can be seen by searching the same prefix
with `mode=basic` versus `mode=recency` after submitting a few searches for a
lower-ranked query — it rises only in recency mode. The UI radio buttons switch
the mode live.

---

## 8. Batch writes

`POST /search` does not write to SQLite synchronously. Instead
(`app/batch_writer.py`):

1. The query is appended to an in-memory **buffer**.
2. A background loop **flushes** when the buffer reaches `BATCH_SIZE`
   (default 200) **or** `FLUSH_INTERVAL_SECONDS` (default 2s) elapses —
   whichever comes first.
3. On flush, repeated queries are **aggregated** (e.g. `{"new york": +5}`) and
   applied in **one transaction**.
4. The cached prefixes for the changed queries are invalidated.

**Write reduction.** `GET /stats.batch_writer` reports
`total_searches_enqueued` versus `total_rows_written` and a
`write_reduction_ratio`. In a sample run, 2000 search requests across 40
distinct queries resulted in ~200 row writes — about **90% fewer database
writes**.

**Failure trade-off.** The buffer lives in memory, so a crash before a flush
loses the not-yet-written increments (counts are slightly under-counted, never
corrupted). The loss is bounded by the short flush interval, and a final flush
runs on graceful shutdown. Stronger durability (a write-ahead log or a durable
queue such as Kafka) would add latency and complexity — an explicit trade-off
that is acceptable for a popularity counter where small, rare losses do not
matter.

---

## 9. UI

The single-page UI (`static/`) provides:
* a search input box;
* a suggestion dropdown that updates as the user types (debounced);
* search submission on **Enter** or the **Search** button;
* display of the dummy search response;
* a **trending searches** section;
* loading and error states;
* keyboard navigation of suggestions (Arrow Up/Down, Enter, Escape);
* a clean, usable layout.

---

## 10. Non-functional notes and performance report

* The system runs locally with one `uvicorn` command and a single SQLite file.
* The suggestions API is optimized for low latency via the cache layer.
* `GET /stats` and `scripts/benchmark.py` report **p95 latency**, **cache hit
  rate**, **database read/write counts**, and **batch write reduction**.

To generate the report (with the server running):
```bash
python scripts/benchmark.py
```
Representative results on the ~250k dataset (local machine):

| Metric | Value |
|--------|-------|
| Suggest latency p95 — warm (cache hit) | ~0.5 ms |
| Suggest latency p95 — cold (cache miss) | ~1.3 ms |
| Cache hit rate (cold + warm pass) | ~50% |
| Batch write reduction | ~90% (2000 searches → ~200 row writes) |

Consistent-hashing behaviour is logged at startup (look for
`Consistent-hashing ring:` and `Routing of … sample prefixes across nodes`).

---

## 11. Architecture

```mermaid
flowchart TD
    UI["Browser UI<br/>(debounced typeahead, keyboard nav, trending)"]

    subgraph API["FastAPI app (app/main.py)"]
        SUGGEST["GET /suggest"]
        SEARCH["POST /search"]
        TREND["GET /trending"]
        DEBUG["GET /cache/debug"]
        STATS["GET /stats"]
    end

    subgraph SVC["SuggestionService (app/suggest.py)"]
        direction TB
        S1["read path: cache -> store -> rank"]
        S2["write path: recency + enqueue"]
    end

    subgraph CACHE["DistributedCache (app/cache.py)"]
        RING["HashRing<br/>(consistent hashing + vnodes)"]
        N0["cache-0 (TTL+LRU)"]
        N1["cache-1 (TTL+LRU)"]
        N2["cache-2 (TTL+LRU)"]
        N3["cache-3 (TTL+LRU)"]
    end

    RECENCY["RecencyTracker<br/>(sliding-window buckets)"]
    BATCH["BatchWriter<br/>(buffer -> aggregate -> flush)"]
    DB[("SQLite primary store<br/>query, count, last_searched")]

    UI -->|type| SUGGEST --> S1
    UI -->|submit| SEARCH --> S2
    UI --> TREND --> RECENCY
    UI --> DEBUG --> RING

    S1 -->|"key = mode:prefix"| RING
    RING --> N0 & N1 & N2 & N3
    S1 -->|on miss| DB
    S1 -->|recency mode| RECENCY

    S2 --> RECENCY
    S2 --> BATCH
    BATCH -->|"flush (size or interval)"| DB
    BATCH -->|invalidate prefixes| CACHE
    STATS --> CACHE & DB & BATCH
```

The request flows (read path / write path) are described step by step in
[docs/architecture.md](docs/architecture.md). Module map:

```
app/consistent_hash.py  consistent-hashing ring (virtual nodes)
app/cache.py            distributed cache = N logical TTL + LRU nodes on the ring
app/datastore.py        SQLite primary store (source of truth for counts)
app/trending.py         sliding-window recency tracker
app/batch_writer.py     buffered + aggregated background writes
app/suggest.py          read/write orchestration + ranking
app/metrics.py          latency percentiles
app/main.py             FastAPI routes + startup wiring
static/                 search UI (HTML / CSS / JS)
scripts/load_dataset.py dataset ingestion
scripts/benchmark.py    performance report
docs/                   API docs and architecture
```

---

## 12. Configuration

All tunables live in [app/config.py](app/config.py) and are overridable via
environment variables, for example:
```bash
CACHE_TTL_SECONDS=10 BATCH_SIZE=500 RECENCY_BOOST_FRACTION=0.5 uvicorn app.main:app
```

---

## 13. Mapping to the assignment requirements

| Requirement | Where implemented |
|-------------|-------------------|
| Dataset ingestion (≥100k, query + count) | §2, `scripts/load_dataset.py` |
| Search UI | §9, `static/` |
| Suggestions API | §4.1, §5, `app/suggest.py`, `app/main.py` |
| Search API + query-count updates | §4.2, `app/suggest.py`, `app/batch_writer.py` |
| Distributed cache with consistent hashing | §6, `app/cache.py`, `app/consistent_hash.py` |
| Trending searches (basic + recency) | §7, `app/trending.py`, `app/suggest.py` |
| Batch writes | §8, `app/batch_writer.py` |
| Performance reporting | §10, `app/metrics.py`, `scripts/benchmark.py`, `GET /stats` |

---

## 14. Screenshots

Screenshots demonstrating the working application live in `docs/screenshots/`.

| # | What it shows | File |
|---|---------------|------|
| 1 | Dataset loaded (249,770 queries) | `docs/screenshots/01-dataset-loaded.png` |
| 2 | Server startup + consistent-hashing ring/routing logs | `docs/screenshots/02-consistent-hashing-logs.png` |
| 3 | Typeahead suggestions for a prefix (sorted by count) | `docs/screenshots/03-suggestions.png` |
| 4 | Search submission and the `"Searched"` response | `docs/screenshots/04-search-response.png` |
| 5 | Trending searches section | `docs/screenshots/05-trending.png` |
| 6 | Basic ranking (by count) for prefix `credit` | `docs/screenshots/06-ranking-basic.png` |
| 7 | Recency ranking — `credit score` boosted to the top | `docs/screenshots/07-ranking-recency.png` |
| 8 | Cache routing for a prefix (`/cache/debug`) | `docs/screenshots/08-cache-debug.png` |
| 9 | Performance stats (`/stats`) | `docs/screenshots/09-stats.png` |

![Dataset loaded](docs/screenshots/01-dataset-loaded.png)
![Consistent-hashing logs](docs/screenshots/02-consistent-hashing-logs.png)
![Suggestions](docs/screenshots/03-suggestions.png)
![Search response](docs/screenshots/04-search-response.png)
![Trending](docs/screenshots/05-trending.png)
![Basic ranking](docs/screenshots/06-ranking-basic.png)
![Recency ranking](docs/screenshots/07-ranking-recency.png)
![Cache debug](docs/screenshots/08-cache-debug.png)
![Stats](docs/screenshots/09-stats.png)
