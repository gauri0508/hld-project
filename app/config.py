"""Central configuration.

Every value can be overridden with an environment variable so the same code can
be tuned for the demo without editing source. The defaults are sensible for a
local run on a ~100k-row dataset.
"""
import os


def _int(name, default):
    return int(os.environ.get(name, default))


def _float(name, default):
    return float(os.environ.get(name, default))


class Config:
    # ---- Primary data store -------------------------------------------------
    DB_PATH = os.environ.get("DB_PATH", "data/typeahead.db")

    # ---- Suggestions --------------------------------------------------------
    # The assignment requires "at most 10 suggestions".
    SUGGEST_LIMIT = _int("SUGGEST_LIMIT", 10)
    # For the recency-aware mode we pull a larger candidate set from the store
    # (top-N by all-time count) and then re-rank it with the recency boost,
    # because a recently-hot query may have a low all-time count.
    CANDIDATE_LIMIT = _int("CANDIDATE_LIMIT", 50)
    # "basic" = sort by overall count, "recency" = recency-aware ranking.
    DEFAULT_MODE = os.environ.get("DEFAULT_MODE", "recency")

    # ---- Distributed cache (consistent hashing) -----------------------------
    CACHE_NODES = os.environ.get(
        "CACHE_NODES", "cache-0,cache-1,cache-2,cache-3"
    ).split(",")
    # Virtual nodes per physical node -> smooth key distribution on the ring.
    VNODES_PER_NODE = _int("VNODES_PER_NODE", 150)
    # TTL gives us "expiry so stale data does not remain forever".
    CACHE_TTL_SECONDS = _float("CACHE_TTL_SECONDS", 30.0)
    # Per-node capacity -> bounded memory, LRU eviction beyond this.
    CACHE_CAPACITY_PER_NODE = _int("CACHE_CAPACITY_PER_NODE", 5000)

    # ---- Batch writes -------------------------------------------------------
    # Flush when the buffer reaches this many queued searches ...
    BATCH_SIZE = _int("BATCH_SIZE", 200)
    # ... or when this many seconds have elapsed (whichever comes first).
    FLUSH_INTERVAL_SECONDS = _float("FLUSH_INTERVAL_SECONDS", 2.0)
    # When counts change we invalidate cached prefixes of the changed queries
    # up to this length (a short prefix like "i" is expensive to recompute, so
    # we cap the work and rely on TTL as a backstop for deeper prefixes).
    MAX_INVALIDATION_PREFIX_LEN = _int("MAX_INVALIDATION_PREFIX_LEN", 6)

    # ---- Trending / recency -------------------------------------------------
    # Sliding window length and how many buckets it is split into. Activity
    # older than the window is dropped, so a short burst stops boosting a query.
    TRENDING_WINDOW_SECONDS = _float("TRENDING_WINDOW_SECONDS", 600.0)
    TRENDING_BUCKETS = _int("TRENDING_BUCKETS", 10)
    # How much each recent (windowed) search is worth, expressed as a FRACTION
    # of the most popular candidate's count for that prefix:
    #     score = all_time_count + recent_count * RECENCY_BOOST_FRACTION * top_count
    # Using a fraction of the prefix's top count (instead of a fixed weight)
    # makes the boost dataset-agnostic: it works whether counts are in the
    # hundreds or the billions. With the default, ~3 recent searches can lift a
    # mid-ranked query towards the top, and the boost still decays as the
    # recency window's buckets expire.
    RECENCY_BOOST_FRACTION = _float("RECENCY_BOOST_FRACTION", 0.35)

    SUGGEST_MODES = ("basic", "recency")


config = Config()
