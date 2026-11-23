"""Turn sampled stacks into time: sample weights, function stats (self/total), call trees, histograms.

Time model (same as Sentry): a sample stands for the time until the next sample *of the same thread*; the
last sample of a thread gets the median interval of that thread (one sampling period). Weights are capped
at 10x the median so a pause of the sampler does not inflate the stack that happened to be sampled before it.

- **self time** of a function = sum of the weights of the samples where it is the leaf frame;
- **total time** = sum of the weights of the samples where it appears anywhere in the stack (counted once per
  sample, so recursion does not double count).

Functions are identified by `fingerprint` = hash(package + function), so different lines of one function merge.
"""

import math
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median

DEFAULT_INTERVAL_NS = 10_000_000  # 10 ms, the usual SDK sampling period (101 Hz Python, 100 Hz Node/browser)
WEIGHT_CAP_FACTOR = 10
SDK_THREAD_PREFIXES = ("sentry.", "sentry-")


# --- histograms (log buckets: 4 per power of two from 1 µs, about ±9 % precision) ----------------------


def hist_bucket(ns: int) -> int:
    if ns <= 1000:
        return 0
    return max(0, min(200, int(math.floor(math.log2(ns / 1000) * 4))))


def hist_value(bucket: int) -> float:
    """Representative value (geometric middle) of a bucket, in ns."""
    return 1000 * 2 ** ((bucket + 0.5) / 4)


def hist_add(hist: dict, ns: int, count: int = 1) -> dict:
    key = str(hist_bucket(ns))
    hist[key] = hist.get(key, 0) + count
    return hist


def hist_merge(into: dict, other: dict) -> dict:
    for key, count in (other or {}).items():
        into[key] = into.get(key, 0) + int(count)
    return into


def hist_percentile(hist: dict, q: float) -> float | None:
    """q in [0, 1]; returns ns or None for an empty histogram."""
    items = sorted((int(k), int(v)) for k, v in (hist or {}).items() if int(v) > 0)
    total = sum(v for _, v in items)
    if not total:
        return None
    rank = max(1, math.ceil(q * total))
    seen = 0
    for bucket, count in items:
        seen += count
        if seen >= rank:
            return hist_value(bucket)
    return hist_value(items[-1][0])


# --- weights and threads ---------------------------------------------------------------------------


def sample_weights(times: list[int], threads: list[int]) -> list[int]:
    """Weight (ns) of every sample; `times` sorted ascending, `threads` the thread index of each sample."""
    by_thread: dict[int, list[int]] = defaultdict(list)
    for i, h in enumerate(threads):
        by_thread[h].append(i)
    weights = [0] * len(times)
    for indexes in by_thread.values():
        deltas = [times[b] - times[a] for a, b in zip(indexes, indexes[1:], strict=False) if times[b] > times[a]]
        interval = int(median(deltas)) if deltas else DEFAULT_INTERVAL_NS
        cap = max(interval * WEIGHT_CAP_FACTOR, 1)
        for pos, i in enumerate(indexes):
            if pos + 1 < len(indexes):
                delta = times[indexes[pos + 1]] - times[i]
                weights[i] = min(delta, cap) if delta > 0 else 0
            else:
                weights[i] = interval
    return weights


def is_sdk_thread(thread: dict) -> bool:
    return str(thread.get("name") or "").startswith(SDK_THREAD_PREFIXES)


def thread_summaries(doc: dict) -> list[dict]:
    counts: dict[int, int] = defaultdict(int)
    for h in doc["samples"]["h"]:
        counts[h] += 1
    active = str(doc.get("activeThreadId") or "")
    return [
        {
            "id": thread["id"],
            "name": thread.get("name") or "",
            "samples": counts.get(i, 0),
            "active": thread["id"] == active,
            "sdk": is_sdk_thread(thread),
        }
        for i, thread in enumerate(doc["threads"])
    ]


def stats_threads(doc: dict) -> set[int]:
    """Threads whose samples feed the function stats and the aggregated flame graph.

    Transaction profiles: the transaction's active thread (fallback: the busiest non-SDK thread).
    Chunks: every thread except the SDK's own (sampler, monitor, transport)."""
    threads = doc["threads"]
    counts: dict[int, int] = defaultdict(int)
    for h in doc["samples"]["h"]:
        counts[h] += 1
    if doc.get("kind") == "transaction":
        active = str(doc.get("activeThreadId") or "")
        for i, thread in enumerate(threads):
            if thread["id"] == active and counts.get(i):
                return {i}
        candidates = [i for i, t in enumerate(threads) if not is_sdk_thread(t) and counts.get(i)]
        if not candidates:
            candidates = [i for i in range(len(threads)) if counts.get(i)]
        return {max(candidates, key=lambda i: counts[i])} if candidates else set()
    chosen = {i for i, t in enumerate(threads) if not is_sdk_thread(t)}
    return chosen or set(range(len(threads)))


def default_thread(doc: dict) -> str | None:
    chosen = stats_threads(doc)
    if not chosen:
        return None
    if len(chosen) == 1:
        return doc["threads"][next(iter(chosen))]["id"]
    # Chunks: prefer the main thread, else the busiest one.
    for i in chosen:
        if (doc["threads"][i].get("name") or "") in ("MainThread", "main"):
            return doc["threads"][i]["id"]
    counts: dict[int, int] = defaultdict(int)
    for h in doc["samples"]["h"]:
        counts[h] += 1
    return doc["threads"][max(chosen, key=lambda i: counts[i])]["id"]


def thread_indexes(doc: dict, thread: str | None) -> set[int]:
    """Indexes for an API `thread` parameter: a thread id, "all" (every non-SDK thread) or None (default)."""
    if thread == "all":
        chosen = {i for i, t in enumerate(doc["threads"]) if not is_sdk_thread(t)}
        return chosen or set(range(len(doc["threads"])))
    if thread is None:
        thread = default_thread(doc)
    return {i for i, t in enumerate(doc["threads"]) if t["id"] == thread}


# --- function stats --------------------------------------------------------------------------------


@dataclass
class FunctionTotals:
    function: str
    package: str
    in_app: bool
    self_ns: int = 0
    total_ns: int = 0
    self_samples: int = 0
    total_samples: int = 0


def function_stats(doc: dict, threads: set[int] | None = None) -> dict[str, FunctionTotals]:
    """Self/total time per function fingerprint over the samples of `threads` (default: `stats_threads`)."""
    threads = stats_threads(doc) if threads is None else threads
    frames, stacks = doc["frames"], doc["stacks"]
    samples = doc["samples"]
    weights = sample_weights(samples["t"], samples["h"])
    result: dict[str, FunctionTotals] = {}

    def entry(frame: dict) -> FunctionTotals:
        fp = frame["fingerprint"]
        totals = result.get(fp)
        if totals is None:
            totals = result[fp] = FunctionTotals(frame["function"], frame["package"], frame["inApp"])
        elif frame["inApp"] and not totals.in_app:
            totals.in_app = True
        return totals

    stack_fps: dict[int, tuple[str, ...]] = {}
    for i, stack_index in enumerate(samples["s"]):
        if samples["h"][i] not in threads:
            continue
        stack = stacks[stack_index]
        if not stack:
            continue
        weight = weights[i]
        fps = stack_fps.get(stack_index)
        if fps is None:
            fps = stack_fps[stack_index] = tuple(dict.fromkeys(frames[f]["fingerprint"] for f in stack))
            for f in stack:
                entry(frames[f])
        for fp in fps:
            totals = result[fp]
            totals.total_ns += weight
            totals.total_samples += 1
        leaf = result[frames[stack[-1]]["fingerprint"]]
        leaf.self_ns += weight
        leaf.self_samples += 1
    return result


def top_functions(stats: dict[str, FunctionTotals], limit: int) -> dict[str, FunctionTotals]:
    """Keep the `limit` functions with most total time, plus every in-app function with self time."""
    if len(stats) <= limit:
        return stats
    ranked = sorted(stats.items(), key=lambda kv: (kv[1].total_ns, kv[1].self_ns), reverse=True)
    kept = dict(ranked[:limit])
    for fp, totals in ranked[limit:]:
        if totals.in_app and totals.self_ns > 0 and len(kept) < limit * 2:
            kept[fp] = totals
    return kept


# --- call trees ------------------------------------------------------------------------------------


@dataclass
class Node:
    func: int
    total_ns: int = 0
    self_ns: int = 0
    samples: int = 0
    children: dict[int, "Node"] = field(default_factory=dict)


class TreeBuilder:
    """Merges stacks into a top-down call tree keyed by function (fingerprint), across profiles."""

    def __init__(self):
        self.functions: list[dict] = []
        self._index: dict[str, int] = {}
        self.root = Node(func=-1)
        self.profiles = 0

    def _func(self, frame: dict) -> int:
        fp = frame["fingerprint"]
        index = self._index.get(fp)
        if index is None:
            index = self._index[fp] = len(self.functions)
            self.functions.append(
                {
                    "function": frame["function"],
                    "package": frame["package"],
                    "filename": frame.get("filename") or "",
                    "lineno": frame.get("lineno"),
                    "inApp": frame["inApp"],
                    "fingerprint": fp,
                }
            )
        elif frame["inApp"] and not self.functions[index]["inApp"]:
            self.functions[index]["inApp"] = True
        return index

    def add_document(self, doc: dict, threads: set[int]) -> None:
        frames, stacks, samples = doc["frames"], doc["stacks"], doc["samples"]
        weights = sample_weights(samples["t"], samples["h"])
        path_cache: dict[int, list[int]] = {}
        self.profiles += 1
        for i, stack_index in enumerate(samples["s"]):
            if samples["h"][i] not in threads:
                continue
            path = path_cache.get(stack_index)
            if path is None:
                path = path_cache[stack_index] = [self._func(frames[f]) for f in stacks[stack_index]]
            weight = weights[i]
            node = self.root
            node.total_ns += weight
            node.samples += 1
            for func in path:
                child = node.children.get(func)
                if child is None:
                    child = node.children[func] = Node(func=func)
                child.total_ns += weight
                child.samples += 1
                node = child
            if node is not self.root:
                node.self_ns += weight

    def to_json(self, min_fraction: float = 0.0) -> dict:
        """`{"functions": [...], "root": node}` with nodes `{"f", "t", "s", "n", "c"}`, children by total desc.

        Nodes below `min_fraction` of the root total are pruned (their time stays in the parent's total)."""
        threshold = self.root.total_ns * min_fraction
        pruned = 0

        def dump(node: Node) -> dict:
            nonlocal pruned
            children = []
            for child in sorted(node.children.values(), key=lambda n: n.total_ns, reverse=True):
                if threshold and child.total_ns < threshold:
                    pruned += 1
                    continue
                children.append(dump(child))
            return {"f": node.func, "t": node.total_ns, "s": node.self_ns, "n": node.samples, "c": children}

        root = dump(self.root)
        return {"functions": self.functions, "root": root, "totalNs": self.root.total_ns, "prunedNodes": pruned}
