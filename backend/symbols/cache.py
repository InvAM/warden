"""Per-process LRU caches for parsed artifacts (source maps, ProGuard mappings, symbol tables)."""

import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any


class LRU:
    def __init__(self, maxsize: int):
        self.maxsize = maxsize
        self._data: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    def get_or_load(self, key, loader: Callable[[], Any]):
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                self.hits += 1
                return self._data[key]
        value = loader()
        with self._lock:
            self.misses += 1
            self._data[key] = value
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)
        return value

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self.hits = self.misses = 0

    def __len__(self) -> int:
        return len(self._data)


SOURCE_MAPS = LRU(32)
SOURCES = LRU(128)
PROGUARD = LRU(8)
SYMBOL_TABLES = LRU(16)
ALL = (SOURCE_MAPS, SOURCES, PROGUARD, SYMBOL_TABLES)


def clear_all() -> None:
    for cache in ALL:
        cache.clear()
