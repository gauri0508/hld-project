"""SQLite primary data store - the source of truth for query counts.

Schema (one table):
    queries(query TEXT PRIMARY KEY, count INTEGER, last_searched REAL)

* ``query`` is stored normalized (lower-cased, trimmed) so prefix lookups are
  case-insensitive.
* The PRIMARY KEY gives us an index on ``query``; a prefix search is therefore
  an indexed *range scan* ``query >= prefix AND query <= prefix+'\\uffff'``
  rather than a full table scan.
* The matched rows are then ordered by ``count`` and the top-N kept. For very
  short prefixes the matched set can be large; that cost is exactly what the
  cache layer in front of this store is there to absorb.

SQLite is used because it is a real, durable database that needs no server and
runs anywhere, which fits the "easy to run locally" non-functional requirement,
while still letting us count real disk reads/writes.
"""
import sqlite3
import threading


class DataStore:
    def __init__(self, path):
        self.path = path
        # check_same_thread=False: we serialise all access with our own lock,
        # and the batch flush runs on a worker thread (asyncio.to_thread).
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.Lock()
        self.db_reads = 0     # number of prefix SELECT queries served
        self.db_writes = 0    # number of rows UPSERTed (the batch-write metric)
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS queries("
                "  query TEXT PRIMARY KEY,"
                "  count INTEGER NOT NULL DEFAULT 0,"
                "  last_searched REAL"
                ")"
            )
            self._conn.commit()

    def row_count(self):
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM queries").fetchone()[0]

    def bulk_load(self, rows, batch=5000):
        """Load (query, count) pairs. Repeated queries add up (aggregation)."""
        inserted = 0
        with self._lock:
            cur = self._conn.cursor()
            buf = []
            for query, count in rows:
                buf.append((query, int(count)))
                if len(buf) >= batch:
                    cur.executemany(
                        "INSERT INTO queries(query, count, last_searched) "
                        "VALUES(?, ?, NULL) "
                        "ON CONFLICT(query) DO UPDATE SET count = count + excluded.count",
                        buf,
                    )
                    inserted += len(buf)
                    buf = []
            if buf:
                cur.executemany(
                    "INSERT INTO queries(query, count, last_searched) "
                    "VALUES(?, ?, NULL) "
                    "ON CONFLICT(query) DO UPDATE SET count = count + excluded.count",
                    buf,
                )
                inserted += len(buf)
            self._conn.commit()
        return inserted

    def get_suggestions(self, prefix, limit):
        """Top ``limit`` queries that start with ``prefix`` ordered by count."""
        upper = prefix + "￿"   # range upper bound for the prefix scan
        with self._lock:
            self.db_reads += 1
            cur = self._conn.execute(
                "SELECT query, count, last_searched FROM queries "
                "WHERE query >= ? AND query <= ? "
                "ORDER BY count DESC LIMIT ?",
                (prefix, upper, limit),
            )
            return [
                {"query": r[0], "count": r[1], "last_searched": r[2]}
                for r in cur.fetchall()
            ]

    def apply_batch(self, increments):
        """Apply aggregated increments in one transaction.

        ``increments`` maps query -> (delta, last_searched_ts). A brand-new
        query is inserted with its delta as the starting count; an existing one
        has its count incremented. ``db_writes`` counts the rows touched, which
        is what we compare against the number of search requests to show the
        write reduction achieved by batching.
        """
        if not increments:
            return 0
        data = [
            (query, delta, ts, delta, ts)
            for query, (delta, ts) in increments.items()
        ]
        with self._lock:
            self._conn.executemany(
                "INSERT INTO queries(query, count, last_searched) VALUES(?, ?, ?) "
                "ON CONFLICT(query) DO UPDATE SET "
                "  count = count + ?, last_searched = ?",
                data,
            )
            self._conn.commit()
            self.db_writes += len(data)
        return len(data)

    def get_count(self, query):
        with self._lock:
            self.db_reads += 1
            row = self._conn.execute(
                "SELECT count FROM queries WHERE query = ?", (query,)
            ).fetchone()
            return row[0] if row else 0

    def close(self):
        with self._lock:
            self._conn.close()
