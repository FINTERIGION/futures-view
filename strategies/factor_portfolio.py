"""Generic factor-to-portfolio bridge strategy (CS + TS, vol-targeted, margin-safe).

Turns any registered single factor or multi-factor composite from ``factors/``
into a realistic futures account simulation through ``core.engine.Engine``:

- **Signal generation**: calls :func:`core.factor_eval.synthesize_factors` on
  the run's own ``FactorContext`` so research and strategy backtest share the
  exact same causal factor definitions with zero drift.
- **Cross-sectional mode (``mode='cs'``)**: every ``rebalance_days``, longs
  the top ``top_pct`` slice and shorts the bottom ``top_pct`` slice of the
  tradable cross-section (flat in between).
- **Time-series mode (``mode='ts'``)**: maps each symbol's standardized causal
  signal (with optional deadzone ``ts_threshold``) to signed directional weight.
- **Position sizing**: PySystemTrade-inspired volatility targeting
  (``target_vol`` distributed across active legs by inverse EWMA volatility or
  equal weight), plus a ``turnover_buffer`` hysteresis band and hard
  ``max_slot_margin`` / ``max_gross_margin`` caps.
"""

from __future__ import annotations

import logging
import math

import numpy as np

from core.factor_eval import synthesize_factors
from core.factor_ops import ts_ewma_vol, ts_returns
from datafeed.products import product_costs
from factors import load_registered_factor, validate_factor_spec

from .base import Categorical, Float, Int, Str, Strategy

logger = logging.getLogger(__name__)


def _valid_factor_spec(params: dict) -> bool:
    try:
        items = validate_factor_spec(params['factor_spec'])
    except (ValueError, KeyError, TypeError):
        return False
    mode = str(params.get('mode', 'cs'))
    preprocess = str(params.get('preprocess', 'auto'))
    if mode == 'ts' and preprocess in ('rank', 'zscore'):
        return False
    for item in items:
        try:
            cls = load_registered_factor(item['key'])
        except KeyError:
            return False
        if getattr(cls, 'mode', 'both') not in ('both', mode):
            return False
    return True


class FactorPortfolioStrategy(Strategy):
    """Bridge any registered factor or composite directly into the backtest engine."""

    params = {
        'factor_spec': 'vol_adj_momentum',
        'mode': 'cs',
        'preprocess': 'auto',
        'combine_method': 'weighted',
        'rebalance_days': 5,
        'top_pct': 0.20,
        'ts_threshold': 0.0,
        'weighting': 'inv_vol',
        'vol_window': 20,
        'target_vol': 0.15,
        'turnover_buffer': 0.10,
        'max_gross_margin': 0.60,
        'max_slot_margin': 0.20,
        'min_universe': 4,
    }
    space = {
        'factor_spec': Str(max_length=2048),
        'mode': Categorical(['cs', 'ts']),
        'preprocess': Categorical(['auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw']),
        'combine_method': Categorical(['weighted', 'icir_weighted', 'orthogonal']),
        'rebalance_days': Int(1, 60),
        'top_pct': Float(0.05, 0.50),
        'ts_threshold': Float(0.0, 2.0),
        'weighting': Categorical(['inv_vol', 'equal']),
        'vol_window': Int(5, 120),
        'target_vol': Float(0.05, 0.50),
        'turnover_buffer': Float(0.0, 0.50),
        'max_gross_margin': Float(0.10, 0.90),
        'max_slot_margin': Float(0.05, 0.50),
        'min_universe': Int(1, 30),
    }
    constraints = (
        _valid_factor_spec,
        lambda p: float(p['max_slot_margin']) <= float(p['max_gross_margin']) + 1e-9,
    )

    def setup(self, ctx) -> None:
        items = validate_factor_spec(self.p['factor_spec'])
        mode = str(self.p['mode'])
        preprocess = str(self.p['preprocess'])
        combine = str(self.p['combine_method'])
        vol_win = int(self.p['vol_window'])
        reb = int(self.p['rebalance_days'])
        min_u = int(self.p['min_universe'])

        fctx = ctx.factor_context()
        synth = synthesize_factors(
            fctx,
            items,
            mode=mode,
            preprocess=preprocess,
            combine_method=combine,
            horizon=reb,
            min_cs=min_u,
        )
        self._signal = synth['signal']
        adj_close = fctx.panel_adjusted('close')
        cc_ret = ts_returns(adj_close, 1, log=True)
        self._ann_vol = ts_ewma_vol(cc_ret, span=vol_win, annualize=True)
        self._real_close = fctx.panel_adjusted('real_close')
        self._sym_idx = {s: idx for idx, s in enumerate(ctx.symbols)}
        self._mult = {s: float(product_costs(s)['multiplier']) for s in ctx.symbols}
        self._mrate = {s: float(product_costs(s)['margin_rate']) for s in ctx.symbols}
        self._next_rebalance = -1

        for si, sym in enumerate(ctx.symbols):
            row = self._signal[si]
            ready = np.where(np.isfinite(row), 1.0, np.nan)
            ctx.add_indicator('factor_ready', sym, ready, allow_gaps=True)

        if mode == 'cs' and len(ctx.symbols) < min_u:
            logger.warning(
                'FactorPortfolioStrategy: %d symbol(s) loaded < min_universe=%d in CS mode.',
                len(ctx.symbols), min_u,
            )

    def _compute_target_weights(self, ctx, tradable: list[str]) -> tuple[dict[str, float], int]:
        """Compute signed per-leg target weights and diversification count ``n_scale``.

        - In ``mode='cs'``: longs the top ``top_pct`` slice and shorts the bottom
          ``top_pct`` slice. Each leg receives ``+/- 0.5 / len(bucket)``, which
          acts as its **risk-budget share** when ``weighting='inv_vol'`` (so
          dividing once by ``contract_vol = px * mult * ann_vol`` yields equal
          risk per leg and notional proportional to ``1 / vol``) or its
          **notional share** when ``weighting='equal'``.
        - In ``mode='ts'``: divides active signals by ``n_ready`` (all tradable
          symbols with a finite signal and valid vol, including flat/deadzone
          ``0.0`` symbols) so neutral symbols remain in cash without concentrating
          leverage onto the remaining active legs.
        """
        i = ctx.i
        mode = str(self.p['mode'])
        weighting = str(self.p['weighting'])

        if mode == 'cs':
            min_u = int(self.p['min_universe'])
            scored = []
            for sym in tradable:
                v = float(self._signal[self._sym_idx[sym], i])
                if math.isfinite(v):
                    scored.append((v, sym))
            if len(scored) < max(2, min_u):
                # If already holding positions, flatten instead of freezing stale legs;
                # during initial warmup (all flat), stay idle without advancing schedule.
                if any(ctx.position(sym) != 0 for sym in tradable):
                    return {sym: 0.0 for sym in tradable}, 0
                return {}, 0
            scored.sort(key=lambda pair: (pair[0], pair[1]))
            k = max(1, min(len(scored) // 2, int(math.floor(len(scored) * float(self.p['top_pct'])))))
            shorts = [sym for _, sym in scored[:k]]
            longs = [sym for _, sym in scored[-k:]]
            weights: dict[str, float] = {sym: 0.0 for sym in tradable}

            for side, bucket in ((1.0, longs), (-1.0, shorts)):
                if not bucket:
                    continue
                for sym in bucket:
                    weights[sym] = side * 0.5 / len(bucket)
            n_active = len(longs) + len(shorts)
            return weights, n_active

        # Time-series mode
        thresh = float(self.p['ts_threshold'])
        ready_syms: list[tuple[str, float]] = []
        for sym in tradable:
            si = self._sym_idx[sym]
            v = float(self._signal[si, i])
            if not math.isfinite(v):
                continue
            if weighting == 'inv_vol':
                vol = float(self._ann_vol[si, i])
                if not (math.isfinite(vol) and vol > 1e-6):
                    continue
            ready_syms.append((sym, v))

        weights = {sym: 0.0 for sym in tradable}
        n_ready = len(ready_syms)
        if n_ready == 0:
            if any(ctx.position(sym) != 0 for sym in tradable):
                return weights, 0
            return {}, 0

        cap = 2.0 if weighting == 'inv_vol' else 1.0
        for sym, v in ready_syms:
            if abs(v) <= thresh:
                continue
            weights[sym] = max(-cap, min(cap, v)) / float(n_ready)
        return weights, n_ready

    def _raw_lots_for(self, ctx, sym: str, weight: float, n_scale: int) -> tuple[int, float]:
        """Convert signed weight into integer lots and margin-per-lot."""
        i = ctx.i
        si = self._sym_idx[sym]
        px = float(self._real_close[si, i])
        if not (math.isfinite(px) and px > 0.0):
            px = float(ctx.bar(sym).close)
        if not (math.isfinite(px) and px > 0.0):
            return 0, math.nan

        mult = self._mult[sym]
        mrate = self._mrate[sym]
        mpl = px * mult * mrate
        if not (math.isfinite(mpl) and mpl > 0.0):
            return 0, math.nan

        eq = float(ctx.equity)
        if not (math.isfinite(eq) and eq > 0.0) or weight == 0.0:
            return 0, mpl

        side = 1 if weight > 0.0 else -1
        weighting = str(self.p['weighting'])
        target_vol = float(self.p['target_vol'])
        ann_vol = float(self._ann_vol[si, i])

        if weighting == 'inv_vol' and math.isfinite(ann_vol) and ann_vol > 1e-6:
            # Dollar volatility per single contract = price * multiplier * ann_vol.
            # Both CS (weight = +/- 0.5/k, n_scale = 2k) and TS (weight = signal/n_ready,
            # n_scale = n_ready) allocate equal risk share scaled by sqrt(n_scale)
            # diversification, then divide ONCE by contract_vol -> notional ~ 1 / ann_vol.
            contract_vol = px * mult * ann_vol
            leg_risk_budget = eq * target_vol * abs(weight) * math.sqrt(max(1.0, float(n_scale)))
            lots_f = leg_risk_budget / contract_vol
        else:
            # Equal-notional fallback bounded by gross margin budget
            notional_budget = eq * float(self.p['max_gross_margin']) / max(mrate, 0.05) * abs(weight)
            lots_f = notional_budget / (px * mult)

        slot_cap_lots = int((eq * float(self.p['max_slot_margin'])) // (mpl * 1.05))
        lots = min(int(math.floor(lots_f + 1e-9)), max(0, slot_cap_lots))
        return side * max(0, lots), mpl

    def _held_non_tradable_margin(self, ctx, tradable_set: set[str]) -> float:
        """Estimate margin already occupied by open positions in currently dark symbols."""
        used = 0.0
        for sym in ctx.symbols:
            if sym in tradable_set:
                continue
            pos = ctx.position(sym)
            if pos == 0:
                continue
            px = ctx.last_mark(sym)
            if px is None or not (math.isfinite(px) and px > 0.0):
                px = float(ctx.bar(sym).close)
            if math.isfinite(px) and px > 0.0:
                used += abs(pos) * px * self._mult[sym] * self._mrate[sym]
        return used

    def on_bar(self, ctx) -> None:
        if ctx.i < self._next_rebalance:
            return
        eq = float(ctx.equity)
        if not (math.isfinite(eq) and eq > 0.0):
            return

        tradable = [s for s in ctx.symbols if ctx.can_trade(s)]
        if not tradable:
            return

        weights, n_scale = self._compute_target_weights(ctx, tradable)
        if not weights:
            return

        buf = float(self.p['turnover_buffer'])
        dark_mgn = self._held_non_tradable_margin(ctx, set(tradable))
        gross_mgn_cap = max(0.0, eq * float(self.p['max_gross_margin']) - dark_mgn)

        # First pass: raw target lots + turnover buffer
        targets: dict[str, int] = {}
        mpls: dict[str, float] = {}
        for sym in tradable:
            w = weights.get(sym, 0.0)
            cur = ctx.position(sym)
            if abs(w) <= 1e-12:
                targets[sym] = 0
                continue
            raw_lots, mpl = self._raw_lots_for(ctx, sym, w, n_scale)
            mpls[sym] = mpl
            if buf > 0.0 and cur != 0 and raw_lots != 0 and (cur * raw_lots > 0):
                rel = abs(raw_lots - cur) / max(1.0, float(abs(raw_lots)))
                if rel < buf:
                    raw_lots = cur
            targets[sym] = raw_lots

        # Second pass: scale down proportionally if total target margin exceeds remaining gross cap
        total_mgn = sum(
            abs(lots) * mpls[sym]
            for sym, lots in targets.items()
            if lots != 0 and sym in mpls and math.isfinite(mpls[sym])
        )
        if total_mgn > gross_mgn_cap and total_mgn > 1e-12:
            scale = (gross_mgn_cap * 0.96) / total_mgn if gross_mgn_cap > 0.0 else 0.0
            for sym, lots in list(targets.items()):
                if lots != 0:
                    side = 1 if lots > 0 else -1
                    targets[sym] = side * int(math.floor(abs(lots) * scale))

        for sym, lots in targets.items():
            if lots == 0:
                ctx.close(sym)
            else:
                ctx.set_target(sym, lots)

        self._next_rebalance = ctx.i + int(self.p['rebalance_days'])
