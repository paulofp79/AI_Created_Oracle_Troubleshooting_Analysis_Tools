"""Follows settings and states that should not change, and reports when they do."""
from __future__ import annotations

from .base import Result


class Tracker:
    def __init__(self) -> None:
        self.seen: dict[tuple[str, str, str], list[tuple[str, int]]] = {}

    def see(self, host: str, item: str, key: str, value: str, t: int) -> None:
        self.seen.setdefault((host, item, key), []).append((value, t))

    def runs(self, host: str, item: str, key: str) -> list[tuple[str, int]]:
        """The value and since when, one entry per change, in time order (files can come in any order)."""
        out: list[tuple[str, int]] = []
        for value, t in sorted(self.seen[(host, item, key)], key=lambda x: x[1]):
            if not out or out[-1][0] != value:
                out.append((value, t))
        return out

    def changed(self) -> list[tuple[str, str, str, list[tuple[str, int]]]]:
        return [(h, i, k, r) for (h, i, k) in self.seen if len(r := self.runs(h, i, k)) > 1]

    def last(self) -> list[tuple[str, str, str, str]]:
        return [(h, i, k, self.runs(h, i, k)[-1][0]) for h, i, k in self.seen]

    def table(self, res: Result, title: str, item: str) -> None:
        """The state at the end as one table, and every change as another."""
        rows = [[h, i, k, v] for h, i, k, v in self.last()]
        res.table("state", title, [("host", "Host"), ("item", item), ("key", "Setting"), ("value", "Value", "wrap")], rows, "As last seen.", fixed=True)
        changes = [[t, h, i, k, old, new] for h, i, k, r in self.changed() for (old, _), (new, t) in zip(r, r[1:])]
        changes.sort()
        if changes:
            res.table("changes", "Changes", [("t", "Time", "time"), ("host", "Host"), ("item", item), ("key", "Setting"), ("old", "Before", "wrap"), ("new", "After", "wrap")], changes)
