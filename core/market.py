"""Market data: per-product weighted series and per-contract lifecycles.

Built from ``datafeed.data_manager.DataManager.get_universe_bundle()``. Each
contract stores only the bars where it actually printed a real exchange
quote, not padded to the full union calendar -- a 63-contract x 1610-bar
union calendar is ~85% padding; storing only real rows is the point of this
module.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from .series import (
    adjusted_ohlc as _adjusted_ohlc,
    basis_daily_returns as _basis_daily_returns,
    term_structure_carry as _term_structure_carry,
)

OHLCV_COLS = ['open', 'high', 'low', 'close', 'settle', 'oi', 'volume']


@dataclass
class ContractSeries:
    code: str
    start: int                  # bar index of the first live print
    live_bars: np.ndarray       # int64[n_live], strictly ascending
    ohlcv: np.ndarray           # float64[n_live, 7]: open high low close settle oi volume

    def row_at(self, bar_index: int) -> Optional[np.ndarray]:
        """This contract's OHLCV row for ``bar_index``, or None if it did not print."""
        pos = int(np.searchsorted(self.live_bars, bar_index))
        if pos < len(self.live_bars) and self.live_bars[pos] == bar_index:
            return self.ohlcv[pos]
        return None


@dataclass
class ProductPanel:
    symbol: str
    weighted: Dict[str, np.ndarray]     # 'open'..'volume','session', each float64[n_bars]
    contracts: Dict[str, ContractSeries]
    contract_by_bar: np.ndarray         # object[n_bars]; '' where no contract has a live print
    first_bar: int                      # bar index of the product's listing date
    roll_mode: str = 'calendar'
    oi_roll_pending: Optional[dict] = None
    _derived_cache: Dict[tuple, Any] = field(default_factory=dict, repr=False, compare=False)
    _derived_lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def is_listed(self, i: int) -> bool:
        return i >= self.first_bar

    def has_session(self, i: int) -> bool:
        return bool(self.weighted['session'][i])

    def active_contract(self, i: int) -> str:
        return self.contract_by_bar[i] or ''

    def can_trade(self, i: int) -> bool:
        return self.is_listed(i) and self.has_session(i) and bool(self.active_contract(i))

    def _adjusted_ohlc_cached(self, *, anchor: str = 'first') -> Dict[str, np.ndarray]:
        """Internal read-only cached roll-adjusted OHLC dict (do not mutate)."""
        key = ('adjusted_ohlc', anchor)
        with self._derived_lock:
            cached = self._derived_cache.get(key)
        if cached is None:
            computed = _adjusted_ohlc(self, anchor=anchor)
            with self._derived_lock:
                cached = self._derived_cache.setdefault(key, computed)
        return cached

    def adjusted_ohlc(self, *, anchor: str = 'first') -> Dict[str, np.ndarray]:
        """Cached roll-adjusted OHLC dict; returns fresh copies so callers cannot mutate cache."""
        cached = self._adjusted_ohlc_cached(anchor=anchor)
        return {k: v.copy() for k, v in cached.items()}

    def carry(
        self,
        dates: np.ndarray,
        *,
        min_months: int = 1,
        max_months: int = 14,
    ) -> np.ndarray:
        """Cached causal annualized near-vs-far log carry; returns a fresh copy."""
        n = len(dates)
        first_d = int(dates[0].astype('int64')) if n else 0
        last_d = int(dates[-1].astype('int64')) if n else 0
        key = ('carry', n, first_d, last_d, int(min_months), int(max_months))
        with self._derived_lock:
            cached = self._derived_cache.get(key)
        if cached is None:
            computed = _term_structure_carry(
                self, dates, min_months=min_months, max_months=max_months,
            )
            with self._derived_lock:
                cached = self._derived_cache.setdefault(key, computed)
        return cached.copy()

    def basis_returns(
        self,
        dates: np.ndarray,
        *,
        min_months: int = 1,
        max_months: int = 14,
    ) -> np.ndarray:
        """Cached causal roll-free near-minus-far daily log returns; returns a fresh copy."""
        n = len(dates)
        first_d = int(dates[0].astype('int64')) if n else 0
        last_d = int(dates[-1].astype('int64')) if n else 0
        key = ('basis_returns', n, first_d, last_d, int(min_months), int(max_months))
        with self._derived_lock:
            cached = self._derived_cache.get(key)
        if cached is None:
            computed = _basis_daily_returns(
                self, dates, min_months=min_months, max_months=max_months,
            )
            with self._derived_lock:
                cached = self._derived_cache.setdefault(key, computed)
        return cached.copy()


@dataclass
class MarketData:
    dates: np.ndarray                   # datetime64[D][n_bars]
    products: Dict[str, ProductPanel]

    @property
    def symbols(self) -> List[str]:
        return list(self.products)

    @property
    def n_bars(self) -> int:
        return len(self.dates)


def build_market_data(universe: dict) -> MarketData:
    """Build a :class:`MarketData` from ``DataManager.get_universe_bundle()``."""
    calendar: pd.DatetimeIndex = universe['calendar']
    dates = calendar.values.astype('datetime64[D]')

    products: Dict[str, ProductPanel] = {}
    for symbol in universe['symbols']:
        bundle = universe['products'][symbol]
        products[symbol] = _build_panel(symbol, bundle, calendar)

    return MarketData(dates=dates, products=products)


def _build_panel(symbol: str, bundle: dict, calendar: pd.DatetimeIndex) -> ProductPanel:
    weighted_df = bundle['weighted_df']
    weighted = {
        col: weighted_df[col].to_numpy(dtype='float64')
        for col in ('open', 'high', 'low', 'close', 'settle', 'oi', 'volume', 'session')
    }

    contracts: Dict[str, ContractSeries] = {}
    for code, frame in bundle['contract_frames'].items():
        idx = calendar.get_indexer(frame.index)
        keep = idx >= 0
        idx = idx[keep]
        if len(idx) == 0:
            continue
        order = np.argsort(idx)
        live_bars = idx[order].astype('int64')
        ohlcv = frame[OHLCV_COLS].to_numpy(dtype='float64')[keep][order]
        contracts[code] = ContractSeries(
            code=code, start=int(live_bars[0]), live_bars=live_bars, ohlcv=ohlcv,
        )

    exec_price_df = bundle['exec_price_df']
    contract_by_bar = exec_price_df['contract'].reindex(calendar).fillna('').to_numpy(dtype=object)

    first_print = pd.Timestamp(bundle['first_print'])
    first_bar = int(calendar.searchsorted(first_print))

    return ProductPanel(
        symbol=symbol,
        weighted=weighted,
        contracts=contracts,
        contract_by_bar=contract_by_bar,
        first_bar=first_bar,
        roll_mode=bundle.get('roll_mode', 'calendar'),
        oi_roll_pending=bundle.get('oi_roll_pending'),
    )
