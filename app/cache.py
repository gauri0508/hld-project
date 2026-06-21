"""Distributed suggestion cache.

The cache is split across several *logical* cache nodes (think: separate
Redis/Memcached servers). A consistent-hashing ring decides which node owns a
given prefix key, so the work and memory are spread out and adding/removing a
node only reshuffles a fraction of the keys.

Each node is an in-process store with:
  * per-entry TTL  -> satisfies "expiry so stale data does not remain forever",
  * LRU eviction    -> bounded memory per node.
"""
import threading
import time
from collections import OrderedDict

from .consistent_hash import HashRing


class CacheNode:
    """One logical cache server: a TTL + LRU key/value store."""

    def __init__(self, name, capacity, default_ttl):
        self.name = name
        self.capacity = capacity
        self.default_ttl = default_ttl
        self._store = OrderedDict()   # key -> (value, expiry_epoch or None)
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.expirations = 0
        self.evictions = 0

    def get(self, key):
        """Return (hit: bool, value). Counts hits/misses and lazily expires."""
        with self._lock:
            item = self._store.get(key)
            if item is None:
                self.misses += 1
                return False, None
            value, expiry = item
            if expiry is not None and time.time() >= expiry:
                self._store.pop(key, None)
                self.expirations += 1
                self.misses += 1
                return False, None
            self._store.move_to_end(key)   # mark most-recently-used
            self.hits += 1
            return True, value

    def set(self, key, value, ttl=None):
        with self._lock:
            ttl = self.default_ttl if ttl is None else ttl
            expiry = None if ttl is None else time.time() + ttl
            self._store[key] = (value, expiry)
            self._store.move_to_end(key)
            while len(self._store) > self.capacity:
                self._store.popitem(last=False)   # evict least-recently-used
                self.evictions += 1

    def delete(self, key):
        with self._lock:
            return self._store.pop(key, None) is not None

    def peek(self, key):
        """Inspect a key WITHOUT counting a hit/miss (used by /cache/debug)."""
        with self._lock:
            item = self._store.get(key)
            if item is None:
                return {"present": False, "expired": False, "expires_in": None}
            _, expiry = item
            if expiry is None:
                return {"present": True, "expired": False, "expires_in": None}
            remaining = expiry - time.time()
            return {
                "present": True,
                "expired": remaining <= 0,
                "expires_in": round(remaining, 3),
            }

    def size(self):
        with self._lock:
            return len(self._store)

    def stats(self):
        total = self.hits + self.misses
        return {
            "node": self.name,
            "size": self.size(),
            "capacity": self.capacity,
            "hits": self.hits,
            "misses": self.misses,
            "hit_rate": round(self.hits / total, 4) if total else 0.0,
            "expirations": self.expirations,
            "evictions": self.evictions,
        }


class DistributedCache:
    def __init__(self, node_names, vnodes, capacity, default_ttl):
        self.ring = HashRing(node_names, vnodes=vnodes)
        self.nodes = {n: CacheNode(n, capacity, default_ttl) for n in node_names}
        self.default_ttl = default_ttl

    def _node_for(self, key):
        return self.nodes[self.ring.get_node(key)]

    def get(self, key):
        return self._node_for(key).get(key)

    def set(self, key, value, ttl=None):
        self._node_for(key).set(key, value, ttl)

    def delete(self, key):
        return self._node_for(key).delete(key)

    def debug(self, key):
        """Routing + presence info for a key, without disturbing hit/miss stats."""
        info = self.ring.get_node_debug(key)
        node = self.nodes[info["owner_node"]]
        presence = node.peek(key)
        info.update(presence)
        info["would_be_cache_hit"] = presence["present"] and not presence["expired"]
        return info

    def stats(self):
        per_node = [n.stats() for n in self.nodes.values()]
        hits = sum(n.hits for n in self.nodes.values())
        misses = sum(n.misses for n in self.nodes.values())
        total = hits + misses
        return {
            "hit_rate": round(hits / total, 4) if total else 0.0,
            "hits": hits,
            "misses": misses,
            "total_lookups": total,
            "ttl_seconds": self.default_ttl,
            "nodes": per_node,
        }
