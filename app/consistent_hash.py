"""Consistent-hashing ring with virtual nodes.

Why consistent hashing?
    A plain ``hash(key) % N`` mapping re-shuffles almost every key whenever a
    cache node is added or removed. A consistent-hashing ring only moves the
    keys that sat between the changed node and its predecessor, so adding or
    removing a node disturbs roughly 1/N of the keys.

Why virtual nodes?
    A physical node placed at a single point on the ring tends to own an uneven
    arc. Placing each physical node at many points ("virtual nodes") averages
    the load out so each node owns a similar share of the key space.
"""
import bisect
import hashlib
from collections import Counter


class HashRing:
    def __init__(self, nodes=None, vnodes=150):
        self.vnodes = vnodes
        self._ring = {}        # vnode_hash -> physical node name
        self._sorted = []      # sorted list of vnode hashes (the ring positions)
        self._nodes = set()
        for node in (nodes or []):
            self.add_node(node)

    @staticmethod
    def _hash(key):
        """Map an arbitrary string onto the 128-bit ring as an integer."""
        return int(hashlib.md5(key.encode("utf-8")).hexdigest(), 16)

    def add_node(self, node):
        if node in self._nodes:
            return
        self._nodes.add(node)
        for i in range(self.vnodes):
            h = self._hash("{}#{}".format(node, i))
            self._ring[h] = node
            bisect.insort(self._sorted, h)

    def remove_node(self, node):
        if node not in self._nodes:
            return
        self._nodes.discard(node)
        for i in range(self.vnodes):
            h = self._hash("{}#{}".format(node, i))
            self._ring.pop(h, None)
            idx = bisect.bisect_left(self._sorted, h)
            if idx < len(self._sorted) and self._sorted[idx] == h:
                self._sorted.pop(idx)

    def get_node(self, key):
        """Return the node that owns ``key`` (first vnode clockwise from key)."""
        if not self._sorted:
            return None
        h = self._hash(key)
        idx = bisect.bisect(self._sorted, h)
        if idx == len(self._sorted):   # wrapped past the end of the ring
            idx = 0
        return self._ring[self._sorted[idx]]

    def get_node_debug(self, key):
        """Like :meth:`get_node` but also returns the routing math, used by the
        /cache/debug endpoint to show *why* a key landed on a node."""
        h = self._hash(key)
        idx = bisect.bisect(self._sorted, h)
        wrapped = idx == len(self._sorted)
        if wrapped:
            idx = 0
        vnode_hash = self._sorted[idx]
        return {
            "key": key,
            "key_hash": str(h),
            "owner_node": self._ring[vnode_hash],
            "vnode_position": str(vnode_hash),
            "wrapped_around_ring": wrapped,
        }

    def distribution(self, keys):
        """How a sample of keys spreads across nodes (for the demo logs)."""
        return dict(Counter(self.get_node(k) for k in keys))

    @property
    def nodes(self):
        return sorted(self._nodes)
