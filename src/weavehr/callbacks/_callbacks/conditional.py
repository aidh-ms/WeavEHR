import csv
import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Optional

import polars as pl
from polars import LazyFrame

from weavehr.callbacks.proto import AstValue, CallbackResult, OutputCallbackProtocol, to_expr, with_output
from weavehr.callbacks.registry import register_callback_cls
from weavehr.config.inheritance import get_search_roots


@register_callback_cls
class Replace(OutputCallbackProtocol):
    def __init__(
        self,
        condition: AstValue,
        then_value: AstValue,
        else_value: AstValue,
        output: Optional[str] = None,
    ) -> None:
        self.condition = condition
        self.then_value = then_value
        self.else_value = else_value
        self.output = output

    def __call__(self, lf: LazyFrame) -> CallbackResult:
        expr = (
            pl.when(to_expr(lf, self.condition))
            .then(to_expr(lf, self.then_value))
            .otherwise(to_expr(lf, self.else_value))
        )

        return with_output(expr, self.output)


@lru_cache(maxsize=16)
def _read_lookup(path: Path, mtime_ns: int) -> dict[str, str]:
    """Read exact string pairs, keeping leading zeros in terminology codes."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.reader(stream)
        if next(reader, None) != ["source", "target"]:
            raise ValueError(f"{path} requires a source,target header")
        return _lookup_pairs(reader)


def _lookup_pairs(pairs: Iterable[list[str]]) -> dict[str, str]:
    values: dict[str, str] = {}
    for pair in pairs:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(item) is not str for item in pair):
            raise ValueError("lookup expects pairs of quoted source and target strings")
        key, value = pair
        if key in values:
            raise ValueError(f"Duplicate lookup key {key!r}")
        values[key] = value
    return values


def _named_lookup(name: str) -> dict[str, str]:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("lookup table names may contain letters, digits, underscores and hyphens")
    roots = get_search_roots()
    if not roots:
        from weavehr.utils.loader import bundled_config_path

        if root := bundled_config_path():
            roots = [root]
    for root in roots:
        path = root / "lookups" / f"{name}.csv"
        if path.is_file():
            return _read_lookup(path, path.stat().st_mtime_ns)
    raise FileNotFoundError(f"Lookup table {name!r} was not found under lookups/ in the configuration roots")


@register_callback_cls
class Lookup(OutputCallbackProtocol):
    """Recode exact string values. Missing and unlisted values return null."""

    def __init__(self, column: AstValue, pairs: list[list[str]] | str, output: str | None = None) -> None:
        self.column = column
        if type(pairs) is str:
            self.values = _named_lookup(pairs)
        elif isinstance(pairs, list):
            self.values = _lookup_pairs(pairs)
        else:
            raise ValueError("lookup expects a quoted table name or a list of string pairs")
        self.output = output

    def __call__(self, lf: LazyFrame) -> CallbackResult:
        expr = to_expr(lf, self.column).replace_strict(self.values, default=None, return_dtype=pl.String)
        return with_output(expr, self.output)
