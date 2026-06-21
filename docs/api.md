# API Documentation

Base URL: `http://127.0.0.1:8000`

All responses are JSON.

---

## `GET /suggest`
Fetch typeahead suggestions for a prefix.

| Param | Type | Default | Notes |
|-------|------|---------|-------|
| `q`   | string | `""` | The prefix the user typed. Trimmed + lower-cased server-side (case-insensitive). |
| `mode`| string | `recency` | `basic` = sort by all-time count. `recency` = recency-aware ranking. Invalid/missing falls back to the default. |

Rules: returns **at most 10** suggestions, each **starting with the prefix**,
**sorted by ranking (descending)**. Empty/blank `q` returns an empty list (no error).

**Example**
```
GET /suggest?q=iph&mode=recency
```
```json
{
  "query": "iph",
  "normalized_prefix": "iph",
  "mode": "recency",
  "cache": "miss",
  "suggestions": [
    {"query": "iphone", "count": 100000, "recent_count": 0, "score": 100000.0},
    {"query": "iphone 15", "count": 85000, "recent_count": 0, "score": 85000.0}
  ]
}
```
`cache` is `hit`, `miss`, or `skipped` (blank prefix). In `basic` mode each item
is `{query, count}`; in `recency` mode it also has `recent_count` and `score`.

---

## `POST /search`
Submit a search. Records the query (via the batch writer + recency tracker) and
returns the dummy response.

**Body**
```json
{ "query": "iphone 15" }
```
**Response**
```json
{ "message": "Searched" }
```
A new query is inserted on the next flush; an existing one has its count
incremented. The update is reflected in `/suggest` and `/trending` after the
next batch flush (counts) / immediately (recency window).

---

## `GET /trending`
Most-searched queries inside the recency window.

| Param | Type | Default | Notes |
|-------|------|---------|-------|
| `n` | int | 10 | 1..50 |

```json
{ "trending": [ {"query": "iphone 15", "recent_count": 7} ] }
```

---

## `GET /cache/debug`
Show which cache node owns a prefix key and whether it is currently a hit/miss
— i.e. the consistent-hashing routing.

| Param | Type | Default |
|-------|------|---------|
| `prefix` | string | `""` |
| `mode` | string | `recency` |

```json
{
  "prefix": "iphone",
  "normalized_prefix": "iphone",
  "mode": "recency",
  "cache_key": "recency:iphone",
  "routing": {
    "key": "recency:iphone",
    "key_hash": "3120...",
    "owner_node": "cache-2",
    "vnode_position": "3155...",
    "wrapped_around_ring": false,
    "present": true,
    "expired": false,
    "expires_in": 21.4,
    "would_be_cache_hit": true
  }
}
```

---

## `GET /stats`
Performance snapshot used for the report.

```json
{
  "dataset_rows": 100000,
  "suggest_latency": {"samples": 312, "p50_ms": 0.2, "p95_ms": 1.1, "p99_ms": 2.3, "max_ms": 8.0},
  "cache": {"hit_rate": 0.82, "hits": 410, "misses": 90, "total_lookups": 500, "ttl_seconds": 30.0, "nodes": [...]},
  "datastore": {"db_reads": 90, "db_writes": 40},
  "batch_writer": {"total_searches_enqueued": 2000, "total_rows_written": 40, "write_reduction_ratio": 0.98, ...}
}
```
