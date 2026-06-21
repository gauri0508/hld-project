# Architecture

## Component diagram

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

## Read path (`GET /suggest`)
1. Normalize the prefix (trim, lower-case) — handles mixed case and blanks.
2. Build the cache key `"<mode>:<prefix>"` and ask the **distributed cache**.
   The **consistent-hash ring** maps the key to exactly one logical cache node.
3. **Hit** → return the cached list (no DB read). **Miss** → read candidates
   from the **SQLite store** (indexed prefix range scan ordered by count).
4. In `recency` mode, blend each candidate's all-time count with its windowed
   recent count and re-rank; keep the top 10.
5. Store the result in the owning cache node (with TTL) and return it.

## Write path (`POST /search`)
1. Normalize the query.
2. Record it in the **RecencyTracker** (instantly affects trending + ranking).
3. **Enqueue** it in the **BatchWriter** — no synchronous DB write.
4. The background flusher aggregates repeated queries and writes them in one
   transaction when the buffer hits `BATCH_SIZE` or `FLUSH_INTERVAL` elapses,
   then invalidates the affected cached prefixes.

## Why these pieces
| Concern | Choice | Reason |
|--------|--------|--------|
| Source of truth | SQLite | Durable, serverless, runs anywhere; lets us count real reads/writes. |
| Low-latency reads | Distributed in-memory cache | Avoids hitting the store for hot prefixes. |
| Cache scale-out | Consistent hashing + virtual nodes | Even key spread; adding/removing a node moves only ~1/N of keys. |
| Stale data | Per-entry TTL + targeted invalidation | Bounded staleness without recomputing everything. |
| Recency | Sliding-window buckets | Recent bursts decay automatically as buckets expire. |
| Write pressure | Batch writer | Many search submissions collapse into a few aggregated row writes. |
```
