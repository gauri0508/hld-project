"""FastAPI application and HTTP routes.

Endpoints (see docs/api.md):
    GET  /suggest?q=<prefix>&mode=basic|recency   -> up to 10 suggestions
    POST /search          {"query": "..."}         -> {"message": "Searched"}
    GET  /trending?n=10                            -> recent trending searches
    GET  /cache/debug?prefix=<p>&mode=recency      -> consistent-hashing routing
    GET  /stats                                    -> latency / cache / batch report
    GET  /                                          -> the search UI
"""
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .batch_writer import BatchWriter
from .cache import DistributedCache
from .config import config
from .datastore import DataStore
from .metrics import Metrics
from .suggest import SuggestionService
from .trending import RecencyTracker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("typeahead")

STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")

# Built on startup, shared by all requests.
state = {}


def _log_consistent_hashing(cache):
    """Show the ring layout and how a sample of prefixes spreads across nodes
    (satisfies "include logs showing consistent-hashing behavior")."""
    ring = cache.ring
    log.info(
        "Consistent-hashing ring: %d nodes %s, %d virtual nodes each (%d ring points)",
        len(ring.nodes), ring.nodes, ring.vnodes, len(ring._sorted),
    )
    sample = []
    for c1 in "abcdefghijklmnopqrstuvwxyz":
        sample.append(c1)
        for c2 in "aeiou":
            sample.append(c1 + c2)
    dist = ring.distribution(sample)
    log.info("Routing of %d sample prefixes across nodes: %s", len(sample), dist)
    for p in ("i", "ip", "iphone", "java", "a", "the"):
        log.info("  prefix %-7r -> %s", p, ring.get_node("recency:" + p))


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = config
    log.info("Opening data store at %s", cfg.DB_PATH)
    os.makedirs(os.path.dirname(cfg.DB_PATH) or ".", exist_ok=True)
    datastore = DataStore(cfg.DB_PATH)
    rows = datastore.row_count()
    log.info("Data store has %d queries loaded", rows)
    if rows == 0:
        log.warning(
            "Data store is EMPTY. Load a dataset first: "
            "python scripts/load_dataset.py --help"
        )

    cache = DistributedCache(
        cfg.CACHE_NODES, cfg.VNODES_PER_NODE,
        cfg.CACHE_CAPACITY_PER_NODE, cfg.CACHE_TTL_SECONDS,
    )
    _log_consistent_hashing(cache)

    recency = RecencyTracker(cfg.TRENDING_WINDOW_SECONDS, cfg.TRENDING_BUCKETS)
    metrics = Metrics()
    batch = BatchWriter(
        datastore, cache,
        batch_size=cfg.BATCH_SIZE,
        flush_interval=cfg.FLUSH_INTERVAL_SECONDS,
        max_prefix_len=cfg.MAX_INVALIDATION_PREFIX_LEN,
        suggest_modes=cfg.SUGGEST_MODES,
    )
    service = SuggestionService(datastore, cache, recency, batch, metrics, cfg)

    batch.start()
    log.info(
        "Batch writer started (flush every %.1fs or %d queued searches)",
        cfg.FLUSH_INTERVAL_SECONDS, cfg.BATCH_SIZE,
    )

    state.update(
        cfg=cfg, datastore=datastore, cache=cache, recency=recency,
        metrics=metrics, batch=batch, service=service,
    )
    try:
        yield
    finally:
        log.info("Shutting down: flushing batch writer ...")
        await batch.stop()
        datastore.close()


app = FastAPI(title="Search Typeahead System", version="1.0", lifespan=lifespan)


class SearchBody(BaseModel):
    query: str = ""


@app.get("/suggest")
def suggest(q: str = Query(default=""), mode: str = Query(default=None)):
    """Return up to 10 prefix-matching suggestions sorted by ranking."""
    return state["service"].suggest(q, mode)


@app.post("/search")
def search(body: SearchBody):
    """Dummy search: record the query (batched) and return {"message":"Searched"}."""
    return state["service"].record_search(body.query)


@app.get("/trending")
def trending(n: int = Query(default=10, ge=1, le=50)):
    """Most-searched queries within the recency window."""
    return {"trending": state["service"].trending(n)}


@app.get("/cache/debug")
def cache_debug(prefix: str = Query(default=""), mode: str = Query(default=None)):
    """Show which cache node owns this prefix key and whether it is a hit/miss."""
    cfg = state["cfg"]
    service = state["service"]
    norm = service.normalize(prefix)
    use_mode = mode if mode in cfg.SUGGEST_MODES else cfg.DEFAULT_MODE
    key = "{}:{}".format(use_mode, norm)
    info = state["cache"].debug(key)
    return {
        "prefix": prefix,
        "normalized_prefix": norm,
        "mode": use_mode,
        "cache_key": key,
        "routing": info,
    }


@app.get("/stats")
def stats():
    """Performance snapshot: latency percentiles, cache hit rate, DB I/O,
    and batch-write reduction."""
    ds = state["datastore"]
    return {
        "dataset_rows": ds.row_count(),
        "suggest_latency": state["metrics"].percentiles(),
        "cache": state["cache"].stats(),
        "datastore": {"db_reads": ds.db_reads, "db_writes": ds.db_writes},
        "batch_writer": state["batch"].stats(),
    }


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC_DIR, "index.html"))


# Serve the JS/CSS assets.
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.exception_handler(Exception)
async def on_error(request, exc):   # pragma: no cover - safety net for the UI
    log.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"error": str(exc)})
