"""N+1 query detection over the spans of one transaction.

A finding is a run of at least `min_repeats` DB spans that
- share the same parent span (the loop that issued them),
- have the same normalized query (literals stripped, see `normalize.normalize_sql`),
- are sequential: each one starts after the previous one ended (parallel identical queries are not N+1),
- are consecutive among the DB spans of that parent (a different query in between ends the run; non-DB spans
  in between, e.g. template rendering inside the loop, do not),
- and together take at least `min_total_ms`.
"""

from dataclasses import dataclass

from .normalize import NormalizedSpan

# Allow tiny overlaps from clock rounding between sequential queries.
OVERLAP_TOLERANCE_S = 0.0005
_IGNORED_QUERIES = {"BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE SAVEPOINT", "SET", "SHOW"}


@dataclass
class NPlusOneFinding:
    group_hash: str
    op: str
    query: str  # normalized
    example: str  # first raw description
    parent_span_id: str
    repeats: int
    duration_ms: float
    span_ids: list[str]


def _is_db_query(span: NormalizedSpan) -> bool:
    if span.category != "db" or not span.normalized or span.op.startswith("db.redis"):
        return False
    first_word = span.normalized.split(" ", 1)[0].upper()
    return first_word not in _IGNORED_QUERIES and not span.normalized.upper().startswith(("SAVEPOINT", "RELEASE"))


def find_n_plus_one(spans: list[NormalizedSpan], *, min_repeats: int, min_total_ms: float = 0) -> list[NPlusOneFinding]:
    by_parent: dict[str, list[NormalizedSpan]] = {}
    for span in spans:
        if _is_db_query(span):
            by_parent.setdefault(span.parent_span_id, []).append(span)

    best: dict[str, NPlusOneFinding] = {}

    def close(run: list[NormalizedSpan]) -> None:
        if len(run) < min_repeats:
            return
        total = sum(s.duration_ms for s in run)
        if total < min_total_ms:
            return
        head = run[0]
        finding = NPlusOneFinding(
            group_hash=head.group_hash,
            op=head.op,
            query=head.normalized,
            example=head.description,
            parent_span_id=head.parent_span_id,
            repeats=len(run),
            duration_ms=round(total, 3),
            span_ids=[s.span_id for s in run][:100],
        )
        current = best.get(head.group_hash)
        if current is None or finding.repeats > current.repeats:
            best[head.group_hash] = finding

    for siblings in by_parent.values():
        siblings.sort(key=lambda s: (s.start, s.end))
        run: list[NormalizedSpan] = []
        for span in siblings:
            if run and span.group_hash == run[-1].group_hash and span.start >= run[-1].end - OVERLAP_TOLERANCE_S:
                run.append(span)
                continue
            close(run)
            run = [span]
        close(run)
    return sorted(best.values(), key=lambda f: -f.duration_ms)
