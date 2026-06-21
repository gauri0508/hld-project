"""Recency tracking for trending searches and recency-aware ranking.

Design: a sliding window split into fixed-size time buckets.

    window = TRENDING_WINDOW_SECONDS (e.g. 600s)
    buckets = TRENDING_BUCKETS       (e.g. 10  ->  one bucket per 60s)

Every search bumps a counter in the *current* bucket. The recent count of a
query is the sum of its counters across all live buckets. As time advances,
buckets that fall outside the window are dropped.

This directly answers the assignment's trending questions:
  * How are recent searches tracked?  -> per-bucket counters in a sliding window.
  * How does recent activity affect ranking?  -> recent_count feeds the blended
    score  (all_time_count + RECENCY_WEIGHT * recent_count)  used by /suggest.
  * How do we avoid permanently over-ranking a briefly popular query?  -> its
    bucket contributions expire once they age past the window, so the boost
    fades automatically instead of sticking forever.
"""
import threading
import time
from collections import Counter, deque


class RecencyTracker:
    def __init__(self, window_seconds, buckets):
        self.window = window_seconds
        self.num_buckets = max(1, buckets)
        self.bucket_seconds = window_seconds / self.num_buckets
        self._buckets = deque()   # each item: [bucket_start_ts, Counter]
        self._lock = threading.Lock()

    def _roll(self, now):
        """Drop expired buckets and open a fresh current bucket if needed.
        Caller must hold the lock."""
        while self._buckets and (now - self._buckets[0][0]) >= self.window:
            self._buckets.popleft()
        if not self._buckets or (now - self._buckets[-1][0]) >= self.bucket_seconds:
            self._buckets.append([now, Counter()])

    def record(self, query):
        now = time.time()
        with self._lock:
            self._roll(now)
            self._buckets[-1][1][query] += 1

    def recent_count(self, query):
        now = time.time()
        with self._lock:
            self._roll(now)
            return sum(bucket[query] for _, bucket in self._buckets)

    def totals(self):
        now = time.time()
        with self._lock:
            self._roll(now)
            agg = Counter()
            for _, bucket in self._buckets:
                agg.update(bucket)
            return agg

    def top(self, n):
        """The ``n`` most-searched queries within the current window."""
        return self.totals().most_common(n)
