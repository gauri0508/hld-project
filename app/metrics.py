"""Latency metrics for the suggestions API.

Keeps the most recent N latency samples (in milliseconds) and computes
percentiles on demand. p95 is the headline number the assignment asks for.
"""
import threading
from collections import deque


class Metrics:
    def __init__(self, maxlen=10000):
        self._latencies = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def record_latency_ms(self, value):
        with self._lock:
            self._latencies.append(value)

    def percentiles(self):
        with self._lock:
            data = sorted(self._latencies)
        if not data:
            return {"samples": 0}

        def pct(p):
            idx = int(round((p / 100.0) * len(data) + 0.5)) - 1
            idx = min(max(idx, 0), len(data) - 1)
            return round(data[idx], 3)

        return {
            "samples": len(data),
            "p50_ms": pct(50),
            "p95_ms": pct(95),
            "p99_ms": pct(99),
            "max_ms": round(data[-1], 3),
        }
