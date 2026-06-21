"""Suggestion service - ties the cache, the store and the ranking together.

Read path for GET /suggest:
    normalize prefix (trim + lowercase)
    -> look in the distributed cache (keyed by "<mode>:<prefix>")
       -> HIT  : return cached list (fast path, no DB read)
       -> MISS : read candidates from the primary store, rank them, cache, return

Write path for POST /search:
    normalize query
    -> record it in the recency tracker (visible immediately to trending/ranking)
    -> enqueue it for the batch writer (count is persisted on the next flush)
"""
import time


class SuggestionService:
    def __init__(self, datastore, cache, recency, batch_writer, metrics, cfg):
        self.ds = datastore
        self.cache = cache
        self.recency = recency
        self.batch = batch_writer
        self.metrics = metrics
        self.cfg = cfg

    @staticmethod
    def normalize(text):
        return (text or "").strip().lower()

    def _cache_key(self, mode, prefix):
        return "{}:{}".format(mode, prefix)

    def suggest(self, raw_prefix, mode=None):
        t0 = time.perf_counter()
        prefix = self.normalize(raw_prefix)
        mode = mode if mode in self.cfg.SUGGEST_MODES else self.cfg.DEFAULT_MODE

        result = {
            "query": raw_prefix,
            "normalized_prefix": prefix,
            "mode": mode,
            "cache": "skipped",
            "suggestions": [],
        }

        # Graceful handling of empty / missing input: no work, empty list.
        if not prefix:
            self.metrics.record_latency_ms((time.perf_counter() - t0) * 1000)
            return result

        key = self._cache_key(mode, prefix)
        hit, cached = self.cache.get(key)
        if hit:
            result["cache"] = "hit"
            result["suggestions"] = cached
            self.metrics.record_latency_ms((time.perf_counter() - t0) * 1000)
            return result

        result["cache"] = "miss"
        if mode == "basic":
            # Basic version: pure all-time count ordering.
            rows = self.ds.get_suggestions(prefix, self.cfg.SUGGEST_LIMIT)
            suggestions = [
                {"query": r["query"], "count": r["count"]} for r in rows
            ]
        else:
            # Recency-aware version: pull a wider candidate set by all-time
            # count, then blend in the windowed recent count and re-rank.
            # Each recent search is worth a fraction of this prefix's top count,
            # so the boost scales with the data instead of a fixed weight.
            candidates = self.ds.get_suggestions(prefix, self.cfg.CANDIDATE_LIMIT)
            top_count = max((r["count"] for r in candidates), default=1) or 1
            boost_per_search = self.cfg.RECENCY_BOOST_FRACTION * top_count
            scored = []
            for r in candidates:
                recent = self.recency.recent_count(r["query"])
                score = r["count"] + recent * boost_per_search
                scored.append({
                    "query": r["query"],
                    "count": r["count"],
                    "recent_count": recent,
                    "score": round(score, 3),
                })
            # Sort by blended score, then all-time count, then name (stable).
            scored.sort(key=lambda x: (-x["score"], -x["count"], x["query"]))
            suggestions = scored[: self.cfg.SUGGEST_LIMIT]

        self.cache.set(key, suggestions)
        result["suggestions"] = suggestions
        self.metrics.record_latency_ms((time.perf_counter() - t0) * 1000)
        return result

    def record_search(self, raw_query):
        query = self.normalize(raw_query)
        if not query:
            return {"message": "Searched", "recorded": False}
        self.recency.record(query)
        self.batch.enqueue(query)
        # The assignment specifies the dummy response is exactly this.
        return {"message": "Searched"}

    def trending(self, n):
        out = []
        for query, recent in self.recency.top(n):
            out.append({"query": query, "recent_count": recent})
        return out
