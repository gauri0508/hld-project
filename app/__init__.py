"""Search Typeahead System (HLD101 assignment).

Package layout:
    config.py           - all tunable parameters (env-overridable)
    consistent_hash.py  - consistent-hashing ring with virtual nodes
    cache.py            - distributed cache (N logical nodes routed by the ring)
    datastore.py        - SQLite primary store (source of truth for counts)
    trending.py         - sliding-window recency tracker
    batch_writer.py     - buffered + aggregated background writes to the store
    metrics.py          - latency percentiles
    suggest.py          - suggestion service wiring everything together
    main.py             - FastAPI app + HTTP routes
"""
