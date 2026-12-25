"""Factor API: declarative base class, causal panel context, and matrix evaluator.

Drop any ``.py`` module defining a :class:`Factor` subclass into ``factors/``
and it is automatically discovered by CLI, Web UI, and ``SetupContext.factor()``
-- mirroring ``strategies/`` and ``indicators/``.

A factor's :meth:`Factor.compute` receives a :class:`FactorContext` over the
loaded ``MarketData`` universe and returns either:
- a 2D ``float64`` array of shape ``(n_symbols, n_bars)`` aligned to
  ``ctx.symbols`` and ``ctx.dates``, or
- a ``dict[str, np.ndarray]`` mapping symbol code -> 1D ``float64[n_bars]``.

All built-in accessors (``adjusted_ohlc(anchor='first')``, ``carry()``,
``panel_adjusted()``, ``panel_weighted()``) are strictly causal so appending
future sessions never revises historical factor values.
"""

from __future__ import annotations

import json
from typing import Dict, List, Optional, Tuple

import numpy as np

from core.market import MarketData
from core.params import Categorical, Float, Int, Spec, Str, validated_overrides

__all__ = [
    'Factor',
    'FactorContext',
    'VALID_CATEGORIES',
    'VALID_MODES',
    'Int',
    'Float',
    'Categorical',
    'Str',
    'Spec',
    'describe_errors',
    'evaluate_factor_matrix',
]

VALID_CATEGORIES = frozenset({
    'momentum',
    'carry',
    'volatility',
    'flow',
    'mean_reversion',
    'custom',
})
VALID_MODES = frozenset({'cs', 'ts', 'both'})


class Factor:
    """Base class for pluggable commodity futures factors."""

    label: str = ''
    category: str = 'custom'
    mode: str = 'both'
    direction: int = 1
    recommended_symbols: tuple[str, ...] = ()
    params: dict = {}
    space: dict = {}
    constraints: tuple = ()

    def __init__(self, **overrides):
        self.p = {**type(self).params, **overrides}

    def compute(self, ctx: "FactorContext") -> np.ndarray | dict[str, np.ndarray]:
        raise NotImplementedError


def describe_errors(cls: type) -> list[str]:
    """Validate declarative class attributes on ``cls`` without executing it."""
    errors: list[str] = []
    cat = getattr(cls, 'category', 'custom')
    if cat not in VALID_CATEGORIES:
        errors.append(f'{cls.__name__}.category must be one of {sorted(VALID_CATEGORIES)}, got {cat!r}')
    mode = getattr(cls, 'mode', 'both')
    if mode not in VALID_MODES:
        errors.append(f'{cls.__name__}.mode must be one of {sorted(VALID_MODES)}, got {mode!r}')
    direction = getattr(cls, 'direction', 1)
    if direction not in (1, -1):
        errors.append(f'{cls.__name__}.direction must be 1 or -1, got {direction!r}')
    return errors


def _freeze_params(params: Optional[dict]) -> str:
    if not params:
        return ''
    return json.dumps(params, sort_keys=True, default=str)


class FactorContext:
    """Strictly causal full-universe panel view handed to ``Factor.compute``."""

    def __init__(self, market: MarketData):
        self.market = market
        self.symbols: List[str] = list(market.symbols)
        self.dates: np.ndarray = market.dates
        self.n_symbols: int = len(self.symbols)
        self.n_bars: int = market.n_bars
        self._sym_index: Dict[str, int] = {s: idx for idx, s in enumerate(self.symbols)}
        self._adj_cache: Dict[Tuple[str, str], Dict[str, np.ndarray]] = {}
        self._panel_adj_cache: Dict[Tuple[str, str], np.ndarray] = {}
        self._panel_weighted_cache: Dict[str, np.ndarray] = {}
        self._panel_carry_cache: Dict[Tuple[int, int], np.ndarray] = {}
        self._panel_basis_ret_cache: Dict[Tuple[int, int], np.ndarray] = {}
        self._tradable_cache: Optional[np.ndarray] = None
        self._factor_cache: Dict[Tuple[str, str], np.ndarray] = {}
        self._in_progress: set[Tuple[str, str]] = set()

    def symbol_index(self, sym: str) -> int:
        return self._sym_index[sym]

    def adjusted_ohlc(self, sym: str, *, anchor: str = 'first') -> Dict[str, np.ndarray]:
        """Causal (default ``anchor='first'``) roll-adjusted OHLC for ``sym``."""
        key = (sym, anchor)
        cached = self._adj_cache.get(key)
        if cached is None:
            cached = self.market.products[sym].adjusted_ohlc(anchor=anchor)
            self._adj_cache[key] = cached
        return cached

    def carry(
        self, sym: str, *, min_months: int = 1, max_months: int = 14,
    ) -> np.ndarray:
        """Strictly causal annualized near-vs-far log carry for ``sym``."""
        return self.market.products[sym].carry(
            self.dates, min_months=min_months, max_months=max_months,
        )

    def basis_returns(
        self, sym: str, *, min_months: int = 1, max_months: int = 14,
    ) -> np.ndarray:
        """Strictly causal roll-free daily near-minus-far log returns for ``sym``."""
        return self.market.products[sym].basis_returns(
            self.dates, min_months=min_months, max_months=max_months,
        )

    def panel_carry(self, *, min_months: int = 1, max_months: int = 14) -> np.ndarray:
        """2D ``(n_symbols, n_bars)`` annualized carry panel (cached read-only)."""
        key = (int(min_months), int(max_months))
        cached = self._panel_carry_cache.get(key)
        if cached is None:
            mat = np.full((self.n_symbols, self.n_bars), np.nan, dtype='float64')
            for si, sym in enumerate(self.symbols):
                mat[si] = self.carry(sym, min_months=key[0], max_months=key[1])
            mat.setflags(write=False)
            self._panel_carry_cache[key] = mat
            cached = mat
        return cached

    def panel_basis_returns(self, *, min_months: int = 1, max_months: int = 14) -> np.ndarray:
        """2D ``(n_symbols, n_bars)`` roll-free near-minus-far daily log returns (cached read-only)."""
        key = (int(min_months), int(max_months))
        cached = self._panel_basis_ret_cache.get(key)
        if cached is None:
            mat = np.full((self.n_symbols, self.n_bars), np.nan, dtype='float64')
            for si, sym in enumerate(self.symbols):
                mat[si] = self.basis_returns(sym, min_months=key[0], max_months=key[1])
            mat.setflags(write=False)
            self._panel_basis_ret_cache[key] = mat
            cached = mat
        return cached

    def panel_adjusted(self, field: str, *, anchor: str = 'first') -> np.ndarray:
        """2D ``(n_symbols, n_bars)`` array from ``adjusted_ohlc`` (cached read-only)."""
        key = (field, anchor)
        cached = self._panel_adj_cache.get(key)
        if cached is None:
            dtype = bool if field == 'valid' else 'float64'
            fill = False if field == 'valid' else np.nan
            mat = np.full((self.n_symbols, self.n_bars), fill, dtype=dtype)
            for si, sym in enumerate(self.symbols):
                mat[si] = self.adjusted_ohlc(sym, anchor=anchor)[field]
            mat.setflags(write=False)
            self._panel_adj_cache[key] = mat
            cached = mat
        return cached

    def panel_weighted(self, field: str) -> np.ndarray:
        """2D ``(n_symbols, n_bars)`` array from ``ProductPanel.weighted`` (cached read-only)."""
        cached = self._panel_weighted_cache.get(field)
        if cached is None:
            mat = np.full((self.n_symbols, self.n_bars), np.nan, dtype='float64')
            for si, sym in enumerate(self.symbols):
                mat[si] = self.market.products[sym].weighted[field]
            mat.setflags(write=False)
            self._panel_weighted_cache[field] = mat
            cached = mat
        return cached

    def tradable_mask(self) -> np.ndarray:
        """Boolean ``(n_symbols, n_bars)`` mask matching ``ProductPanel.can_trade(i)``."""
        if self._tradable_cache is None:
            mask = np.zeros((self.n_symbols, self.n_bars), dtype=bool)
            for si, sym in enumerate(self.symbols):
                panel = self.market.products[sym]
                if panel.first_bar >= self.n_bars:
                    continue
                sess = panel.weighted['session'] > 0
                has_c = panel.contract_by_bar != ''
                row = sess & has_c
                if panel.first_bar > 0:
                    row[:panel.first_bar] = False
                mask[si] = row
            mask.setflags(write=False)
            self._tradable_cache = mask
        return self._tradable_cache

    def factor(self, key: str, **overrides) -> np.ndarray:
        """Compute and cache another registered factor matrix (with cycle guard)."""
        from factors import load_registered_factor

        cls = load_registered_factor(key)
        clean = validated_overrides(cls, overrides) if overrides else {}
        cache_key = (key, _freeze_params(clean))
        cached = self._factor_cache.get(cache_key)
        if cached is not None:
            return cached.copy()
        if cache_key in self._in_progress:
            raise ValueError(f'Cyclic factor dependency detected involving {key!r}')
        self._in_progress.add(cache_key)
        try:
            mat = evaluate_factor_matrix(cls, self, clean)
        finally:
            self._in_progress.discard(cache_key)
        mat.setflags(write=False)
        self._factor_cache[cache_key] = mat
        return mat.copy()


def evaluate_factor_matrix(
    factor_cls: type,
    ctx: FactorContext,
    overrides: Optional[dict] = None,
    *,
    apply_direction: bool = True,
) -> np.ndarray:
    """Run ``factor_cls(**overrides).compute(ctx)`` and normalize to ``float64[n_syms, n_bars]``."""
    instance = factor_cls(**(overrides or {}))
    raw = instance.compute(ctx)

    expected = (ctx.n_symbols, ctx.n_bars)
    if isinstance(raw, dict):
        mat = np.full(expected, np.nan, dtype='float64')
        for si, sym in enumerate(ctx.symbols):
            if sym not in raw:
                continue
            arr = np.asarray(raw[sym], dtype='float64')
            if arr.shape != (ctx.n_bars,):
                raise ValueError(
                    f'{factor_cls.__name__}.compute[{sym!r}] returned shape {arr.shape}, '
                    f'expected ({ctx.n_bars},)'
                )
            mat[si] = arr
    else:
        mat = np.asarray(raw, dtype='float64')
        if mat.shape != expected:
            raise ValueError(
                f'{factor_cls.__name__}.compute returned shape {mat.shape}, expected {expected}'
            )
        mat = mat.copy()

    # Replace inf with NaN and mask out non-tradable bars so unlisted / dark
    # sessions can never pollute cross-sectional ranks or time-series stats.
    bad = ~np.isfinite(mat) | ~ctx.tradable_mask()
    mat[bad] = np.nan

    if apply_direction:
        direction = int(getattr(factor_cls, 'direction', 1))
        if direction not in (1, -1):
            raise ValueError(f'{factor_cls.__name__}.direction must be 1 or -1, got {direction!r}')
        if direction == -1:
            mat = -mat

    return mat
