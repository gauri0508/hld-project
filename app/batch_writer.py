"""Batch writer: turns a flood of single search submissions into a few
aggregated database writes.

Flow:
    POST /search  ->  enqueue(query)          (cheap, in-memory, no DB hit)
    background loop:
        flush when buffer >= BATCH_SIZE  OR  FLUSH_INTERVAL elapsed
        aggregate repeated queries (e.g. {"iphone": +5})
        ONE transaction applies all increments to the store
        invalidate cached prefixes for the changed queries

Write reduction = total_enqueued (search requests) vs total_rows_written
(rows actually UPSERTed). If 1000 searches hit 50 distinct queries in a window,
we do ~50 row writes instead of 1000.

Failure trade-off (discussed in the README): the buffer lives in memory. A
crash before a flush loses the not-yet-written increments. We bound that loss
with a short flush interval and flush again on graceful shutdown; durability
could be strengthened with a write-ahead log or a durable queue (Kafka), at the
cost of latency/complexity.
"""
import asyncio
import threading
import time


class BatchWriter:
    def __init__(self, datastore, cache, *, batch_size, flush_interval,
                 max_prefix_len, suggest_modes):
        self.ds = datastore
        self.cache = cache
        self.batch_size = batch_size
        self.flush_interval = flush_interval
        self.max_prefix_len = max_prefix_len
        self.suggest_modes = suggest_modes

        self._buffer = []                 # list of (query, ts)
        self._lock = threading.Lock()
        self._task = None
        self._stop = None                 # asyncio.Event, created on start()

        # metrics
        self.total_enqueued = 0
        self.total_rows_written = 0
        self.flush_count = 0
        self.last_flush_rows = 0

    # -- producer side --------------------------------------------------------
    def enqueue(self, query):
        ts = time.time()
        with self._lock:
            self._buffer.append((query, ts))
            self.total_enqueued += 1
            return len(self._buffer)

    def _drain(self):
        with self._lock:
            buf = self._buffer
            self._buffer = []
            return buf

    @staticmethod
    def _aggregate(buf):
        """Collapse repeated queries into {query: (delta, latest_ts)}."""
        inc = {}
        for query, ts in buf:
            if query in inc:
                delta, last = inc[query]
                inc[query] = (delta + 1, ts if ts > last else last)
            else:
                inc[query] = (1, ts)
        return inc

    # -- consumer side --------------------------------------------------------
    async def flush(self):
        buf = self._drain()
        if not buf:
            return 0
        inc = self._aggregate(buf)
        # Offload the (blocking) SQLite write so we never stall the event loop.
        rows = await asyncio.to_thread(self.ds.apply_batch, inc)
        self.total_rows_written += rows
        self.flush_count += 1
        self.last_flush_rows = rows
        self._invalidate(inc.keys())
        return rows

    def _invalidate(self, queries):
        """Drop cached suggestion lists whose prefix could include a changed
        query, so the new counts show up without waiting for the TTL."""
        keys = set()
        for query in queries:
            limit = min(len(query), self.max_prefix_len)
            for length in range(1, limit + 1):
                prefix = query[:length]
                for mode in self.suggest_modes:
                    keys.add("{}:{}".format(mode, prefix))
        for key in keys:
            self.cache.delete(key)

    async def _run(self):
        last_flush = time.time()
        tick = min(0.25, self.flush_interval)
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=tick)
            except asyncio.TimeoutError:
                pass
            now = time.time()
            with self._lock:
                size = len(self._buffer)
            size_trigger = size >= self.batch_size
            time_trigger = size > 0 and (now - last_flush) >= self.flush_interval
            if size_trigger or time_trigger:
                await self.flush()
                last_flush = now

    def start(self):
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._stop:
            self._stop.set()
        if self._task:
            await self._task
        await self.flush()   # flush whatever is left on graceful shutdown

    def stats(self):
        with self._lock:
            pending = len(self._buffer)
        reduction = 0.0
        if self.total_enqueued:
            reduction = round(
                1 - (self.total_rows_written / self.total_enqueued), 4
            )
        return {
            "total_searches_enqueued": self.total_enqueued,
            "total_rows_written": self.total_rows_written,
            "write_reduction_ratio": reduction,
            "flush_count": self.flush_count,
            "last_flush_rows": self.last_flush_rows,
            "pending_in_buffer": pending,
            "batch_size": self.batch_size,
            "flush_interval_seconds": self.flush_interval,
        }
