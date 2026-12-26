"""Bounded discovery and single-writer handoff for local agents.

The provider owns network access, matching, per-item verification and the durable
receipt ledger. A queue entry alone never authorizes a side effect.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum, auto
from itertools import zip_longest
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class SearchPage:
    ids: tuple[int, ...]
    has_next: bool


class PageSource(Protocol):
    def page(self, query: str, index: int) -> SearchPage: ...


@dataclass(frozen=True)
class SearchResults:
    ids: tuple[int, ...]
    pages: int
    duplicates: int


@dataclass(frozen=True)
class PagedSearch:
    """Visit one page of each query per round. Stop on repeated pages or source exhaustion."""

    max_pages: int
    max_results: int

    def __post_init__(self):
        if any(type(n) is not int or n < 1 for n in (self.max_pages, self.max_results)):
            raise ValueError("Search limits must be positive integers")

    def collect(self, source: PageSource, queries: Iterable[str]) -> SearchResults:
        active = dict.fromkeys(queries)
        fingerprints = {q: set() for q in active}
        seen: dict[int, None] = {}
        pages = duplicates = 0
        for index in range(self.max_pages):
            if not active:
                break
            rows = []
            for query in tuple(active):
                page = source.page(query, index)
                pages += 1
                fingerprint = frozenset(page.ids)
                repeated = bool(fingerprint) and fingerprint in fingerprints[query]
                if not page.has_next or repeated:
                    del active[query]
                fingerprints[query].add(fingerprint)
                rows.append(page.ids)
            for column in zip_longest(*rows):
                for key in column:
                    if key is None:
                        continue
                    if key in seen:
                        duplicates += 1
                    else:
                        seen[key] = None
                        if len(seen) == self.max_results:
                            return SearchResults(tuple(seen), pages, duplicates)
        return SearchResults(tuple(seen), pages, duplicates)


@dataclass(frozen=True)
class ReviewSelection:
    ids: tuple[int, ...]
    excluded: int
    recent: int
    remaining: int

    @classmethod
    def select(cls, ids: Iterable[int], excluded: set[int], recent: set[int], limit: int):
        """Count each unique result once. Leave overflow eligible for the next scan."""
        if type(limit) is not int or limit < 1:
            raise ValueError("Invalid review limit")
        results = dict.fromkeys(ids)
        skipped = len(results.keys() & excluded)
        fresh = [key for key in results if key not in excluded and key not in recent]
        return cls(
            tuple(fresh[:limit]), skipped, len(results) - skipped - len(fresh), max(0, len(fresh) - limit)
        )


class Outcome(Enum):
    CONFIRMED = auto()  # A receipt is already durable.
    SKIP = auto()  # No action needed.
    HOLD = auto()  # Stop the batch. The caller must reconcile before another attempt.


class MatchQueue:
    """FIFO of opaque IDs. Hold the worker's exclusive lock across read, write and dispatch."""

    def __init__(self, path: Path):
        self.path = path
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            values = []
        if not isinstance(values, list) or not all(type(key) is int and key > 0 for key in values):
            raise ValueError("Invalid match queue")
        self._ids = dict.fromkeys(values)

    def __len__(self):
        return len(self._ids)

    def select(self, limit: int) -> list[int]:
        if type(limit) is not int or limit < 1:
            raise ValueError("Invalid selection limit")
        return list(self._ids)[:limit]

    def update(self, matches: Iterable[int] = (), *, discard: Iterable[int] = ()):
        values = self._ids.copy()
        for key in matches:
            if type(key) is not int or key < 1:
                raise ValueError("Invalid match ID")
            values[key] = None
        for key in discard:
            values.pop(key, None)
        if values == self._ids:
            return
        fd, tmp = tempfile.mkstemp(dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as out:
                json.dump(list(values), out)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, self.path)
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._ids = values

    def dispatch(self, reviewed: Iterable[int], attempt: Callable[[int], Outcome], limit: int) -> int:
        """Only process freshly reviewed entries. Fail closed on an unknown result."""
        if type(limit) is not int or limit < 1:
            raise ValueError("Invalid delivery limit")
        allowed = set(reviewed)
        confirmed = 0
        for key in tuple(self._ids):
            if key not in allowed:
                continue
            outcome = attempt(key)
            if outcome is Outcome.HOLD:
                break
            if outcome not in (Outcome.CONFIRMED, Outcome.SKIP):
                raise ValueError("Unrecognized delivery outcome")
            self.update(discard=[key])
            if outcome is Outcome.CONFIRMED:
                confirmed += 1
                if confirmed == limit:
                    break
        return confirmed
