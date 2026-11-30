from typing import Optional

import polars as pl
from polars import LazyFrame

from weavehr.callbacks.proto import AstValue, CallbackResult, OutputCallbackProtocol, to_expr, with_output
from weavehr.callbacks.registry import register_callback_cls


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


@register_callback_cls
class Lookup(OutputCallbackProtocol):
    """Recode exact string values. Missing and unlisted values return null."""

    def __init__(self, column: AstValue, pairs: list[list[str]], output: str | None = None) -> None:
        self.column = column
        self.values: dict[str, str] = {}
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2 or any(type(item) is not str for item in pair):
                raise ValueError("lookup expects pairs of quoted source and target strings")
            key, value = pair
            if key in self.values:
                raise ValueError(f"Duplicate lookup key {key!r}")
            self.values[key] = value
        self.output = output

    def __call__(self, lf: LazyFrame) -> CallbackResult:
        expr = to_expr(lf, self.column).replace_strict(self.values, default=None, return_dtype=pl.String)
        return with_output(expr, self.output)
