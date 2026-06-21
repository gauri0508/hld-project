#!/usr/bin/env python3
"""Produce the numbers for the performance report.

Run the server first (uvicorn app.main:app), then:
    python scripts/benchmark.py

It measures three things the assignment asks for:
  1. Suggestion latency, cold (mostly cache misses) vs warm (mostly hits),
     including p95.
  2. Cache hit rate (from /stats).
  3. Write reduction from batching: fires many /search requests at a small set
     of distinct queries, waits for a flush, and compares searches enqueued vs
     DB rows written.
"""
import argparse
import statistics
import time

import httpx

PREFIXES = []
for c1 in "abcdefghijklmnopqrstuvwxyz":
    PREFIXES.append(c1)
    for c2 in "aeiounrt":
        PREFIXES.append(c1 + c2)


def percentile(values, p):
    if not values:
        return 0.0
    s = sorted(values)
    idx = int(round((p / 100.0) * len(s) + 0.5)) - 1
    return s[min(max(idx, 0), len(s) - 1)]


def run_suggest_pass(client, base, mode, label):
    latencies = []
    for p in PREFIXES:
        t0 = time.perf_counter()
        r = client.get(f"{base}/suggest", params={"q": p, "mode": mode})
        r.raise_for_status()
        latencies.append((time.perf_counter() - t0) * 1000)
    print(f"  {label:<22} n={len(latencies):3d}  "
          f"avg={statistics.mean(latencies):6.2f}ms  "
          f"p50={percentile(latencies,50):6.2f}ms  "
          f"p95={percentile(latencies,95):6.2f}ms  "
          f"p99={percentile(latencies,99):6.2f}ms")
    return latencies


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--mode", default="recency", choices=["basic", "recency"])
    ap.add_argument("--search-requests", type=int, default=2000)
    ap.add_argument("--distinct-queries", type=int, default=40)
    args = ap.parse_args()

    with httpx.Client(timeout=30.0) as client:
        print("== Suggestion latency ==")
        run_suggest_pass(client, args.base, args.mode, "cold (cache filling)")
        run_suggest_pass(client, args.base, args.mode, "warm (cache hits)")

        print("\n== Cache hit rate (from /stats) ==")
        cache = client.get(f"{args.base}/stats").json()["cache"]
        print(f"  hit_rate={cache['hit_rate']}  hits={cache['hits']}  "
              f"misses={cache['misses']}  lookups={cache['total_lookups']}")

        print("\n== Batch write reduction ==")
        before = client.get(f"{args.base}/stats").json()
        rows_before = before["datastore"]["db_writes"]
        enq_before = before["batch_writer"]["total_searches_enqueued"]

        queries = [f"benchmark query {i}" for i in range(args.distinct_queries)]
        for i in range(args.search_requests):
            client.post(f"{args.base}/search", json={"query": queries[i % len(queries)]})
        print(f"  fired {args.search_requests} /search requests across "
              f"{args.distinct_queries} distinct queries; waiting for flush ...")
        time.sleep(3.0)

        after = client.get(f"{args.base}/stats").json()
        rows_after = after["datastore"]["db_writes"]
        enq_after = after["batch_writer"]["total_searches_enqueued"]
        enq = enq_after - enq_before
        rows = rows_after - rows_before
        print(f"  searches enqueued : {enq}")
        print(f"  DB rows written   : {rows}")
        if enq:
            print(f"  write reduction   : {100*(1-rows/enq):.1f}%  "
                  f"({enq} writes -> {rows})")
        print(f"  batch_writer stats: {after['batch_writer']}")

        print("\n== Suggest latency snapshot (from /stats) ==")
        print(" ", after["suggest_latency"])


if __name__ == "__main__":
    main()
