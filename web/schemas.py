"""Pydantic request models for the web API.

Responses are deliberately plain dicts (built by each router, run through
``web.serialize.jsonable``) rather than response models: the payloads mirror
whatever the engine already returns (``compute_metrics``'s dict),
and re-declaring their shape here would be a second copy of
core/metrics.py's field list that drifts the moment a field is added there.
Requests get real models because they are hand-authored by this layer and
validation here is what turns a bad form submission into a clean 422 instead
of a traceback three calls deep in the engine.
"""

from __future__ import annotations

import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from core.alert import DEFAULT_ALERT_CASH


class ProductIn(BaseModel):
    exchange: str
    name: str
    name_zh: str
    start_year: int
    multiplier: float
    tick_size: float
    margin_rate: Optional[float] = None
    commission_rate: Optional[float] = None
    commission_per_lot: Optional[float] = None
    close_today_rate: Optional[float] = None
    close_today_per_lot: Optional[float] = None
    main_months: Optional[List[int]] = None
    roll_lead_months: Optional[int] = None

    def to_registry_entry(self) -> dict:
        return {k: v for k, v in self.model_dump().items() if v is not None}


class DataUpdateRequest(BaseModel):
    """The three update modes are mutually exclusive, the same way the CLI's
    ``--force`` / ``--rebuild-only`` group is: with both set, ``DataUpdate``
    skips the sync entirely and ``force`` is silently dropped, so a caller
    asking for a re-download gets a cache rebuild and no warning."""

    # ``None`` (the field omitted) means every registered product; an explicit
    # ``[]`` is a caller who picked nothing and is a 422 in the router. They
    # used to be the same thing, so submitting the panel's product picker with
    # nothing selected kicked off a download of the entire catalogue -- close
    # to an hour on a cold cache, from a click that asked for no products at
    # all.
    symbols: Optional[List[str]] = None
    force: bool = False
    rebuild_only: bool = False

    @model_validator(mode='after')
    def _one_mode_only(self):
        if self.force and self.rebuild_only:
            raise ValueError(
                'force and rebuild_only are mutually exclusive: pick '
                'force (re-download everything), rebuild_only (rebuild from '
                'the local cache), or neither (incremental update).'
            )
        return self


# Slippage is a cost, so it only ever moves a fill against you. A negative
# value moves it *for* you -- every entry and exit filling better than the
# market -- which does not fail, it just quietly inflates the result: on this
# repo's own SA/double_ma window, slippage=-50 takes Sharpe from 0.54 to 3.21
# and the run is recorded in history looking like any other. Rejected here
# rather than clamped, because a caller who asked for -50 asked for something
# that cannot be honoured, and silently substituting 0 would hand them numbers
# for a run they did not request.
_SLIPPAGE = Field(
    default=0.0, ge=0, allow_inf_nan=False,
    description='Per-fill slippage; a cost, so it cannot be negative.',
)


class BacktestRequest(BaseModel):
    """Everything checked here is something the run could only fail on --
    or, worse, finish on -- after it had already been queued: a bad date
    string raised inside the job, a reversed window came back as "filtered
    data is empty", and zero cash ran to a "blown up" result on bar 0 that
    reads like a strategy failure. As a 422 each is refused before a run row
    or a job exists.
    """

    strategy: str
    symbols: List[str]
    start: str
    end: str
    cash: float = Field(
        default=100_000.0, gt=0, allow_inf_nan=False,
        description='Initial cash; an account that starts with nothing has nothing to test.',
    )
    slippage: float = _SLIPPAGE
    params: Dict[str, object] = Field(default_factory=dict)
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    limit_lock_pct: float = Field(
        default=0.0, ge=0.0, lt=1.0, allow_inf_nan=False,
        description='One-tick limit-up/down lock threshold (e.g. 0.035); 0 disables the guard.',
    )
    min_volume: float = Field(
        default=0.0, ge=0.0, allow_inf_nan=False,
        description='Minimum execution-contract session volume required for non-reducing entries; 0 disables.',
    )
    compound: bool = Field(
        default=True,
        description='True compounds sizing with simulated equity; False pins sizing and margin checks to initial cash.',
    )

    @field_validator('start', 'end')
    @classmethod
    def _iso_date(cls, value: str) -> str:
        # Normalized, so run history stores one spelling of each date.
        try:
            return datetime.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @model_validator(mode='after')
    def _window_in_order(self):
        if self.start > self.end:
            raise ValueError(f'start {self.start} is after end {self.end}')
        return self


class FactorItemIn(BaseModel):
    key: str = Field(min_length=1, max_length=120)
    weight: float = Field(default=1.0, allow_inf_nan=False)
    params: Dict[str, object] = Field(default_factory=dict)

    @field_validator('weight')
    @classmethod
    def _nonzero_weight(cls, value: float) -> float:
        if value == 0.0:
            raise ValueError('factor weight must be non-zero')
        return value


class FactorEvaluateRequest(BaseModel):
    """Request payload for ``POST /api/factors/evaluate``."""

    factors: List[FactorItemIn] = Field(min_length=1, max_length=12)
    symbols: List[str] = Field(min_length=1)
    start: str
    end: str
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    mode: Literal['cs', 'ts'] = 'cs'
    preprocess: Literal[
        'auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw',
    ] = 'auto'
    combine_method: Literal['weighted', 'icir_weighted', 'orthogonal'] = 'weighted'
    horizons: List[int] = Field(default_factory=lambda: [1, 5, 10, 20], min_length=1, max_length=6)
    rebalance_days: int = Field(default=5, ge=1, le=60)
    n_quantiles: int = Field(default=5, ge=2, le=10)
    weighting: Literal['inv_vol', 'equal'] = 'inv_vol'
    vol_window: int = Field(default=20, ge=5, le=120)
    cost_bps: float = Field(default=2.0, ge=0.0, le=100.0, allow_inf_nan=False)
    buffer: float = Field(default=0.0, ge=0.0, le=0.5, allow_inf_nan=False)
    ts_threshold: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)
    check_library_corr: bool = False

    @field_validator('start', 'end')
    @classmethod
    def _iso_date(cls, value: str) -> str:
        try:
            return datetime.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @field_validator('horizons')
    @classmethod
    def _valid_horizons(cls, value: List[int]) -> List[int]:
        cleaned = sorted({int(h) for h in value})
        if not cleaned or any(h < 1 or h > 120 for h in cleaned):
            raise ValueError('horizons must contain integers between 1 and 120')
        return cleaned

    @model_validator(mode='after')
    def _window_in_order(self):
        if self.start > self.end:
            raise ValueError(f'start {self.start} is after end {self.end}')
        if self.mode == 'ts' and self.preprocess in ('rank', 'zscore'):
            raise ValueError(
                f"Cross-sectional preprocess {self.preprocess!r} cannot be used in time-series ('ts') mode"
            )
        return self


class FactorMineRequest(BaseModel):
    """Request payload for ``POST /api/mining/run``."""

    symbols: List[str] = Field(min_length=1)
    start: str
    end: str
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    mode: Literal['cs', 'ts'] = 'cs'
    method: Literal['template', 'gp', 'hybrid'] = 'hybrid'
    split_mode: Literal['holdout', 'walk_forward'] = 'holdout'
    train_ratio: float = Field(default=0.60, ge=0.20, le=0.80, allow_inf_nan=False)
    val_ratio: float = Field(default=0.20, ge=0.10, le=0.50, allow_inf_nan=False)
    val_start: Optional[str] = None
    oos_start: Optional[str] = None
    feature_groups: List[Literal['ohlc', 'flow', 'term_structure']] = Field(
        default_factory=lambda: ['ohlc', 'flow', 'term_structure'], min_length=1,
    )
    op_groups: List[Literal['trend', 'extremes', 'volatility_corr', 'cross_section', 'math']] = Field(
        default_factory=lambda: ['trend', 'extremes', 'volatility_corr', 'cross_section', 'math'], min_length=1,
    )
    windows: List[int] = Field(default_factory=lambda: [5, 10, 20, 40, 60, 120], min_length=1, max_length=12)
    horizon: int = Field(default=5, ge=1, le=60)
    rebalance_days: int = Field(default=5, ge=1, le=60)
    preprocess: Literal[
        'auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw',
    ] = 'auto'
    cost_bps: float = Field(default=2.0, ge=0.0, le=100.0, allow_inf_nan=False)
    vol_window: int = Field(default=20, ge=5, le=120)
    ts_threshold: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)
    objective: Literal['icir', 'sharpe', 'ic', 'composite'] = 'icir'
    max_corr: float = Field(default=0.70, ge=0.20, le=0.98, allow_inf_nan=False)
    exclude_library_redundant: bool = True
    use_pool_orthogonal: bool = True
    max_depth: int = Field(default=4, ge=2, le=6)
    max_nodes: int = Field(default=20, ge=6, le=40)
    max_turnover: float = Field(default=40.0, ge=5.0, le=250.0, allow_inf_nan=False)
    parsimony: float = Field(default=0.008, ge=0.0, le=0.1, allow_inf_nan=False)
    population_size: int = Field(default=160, ge=20, le=600)
    generations: int = Field(default=15, ge=1, le=50)
    seed: int = Field(default=42, ge=0, le=2_147_483_647)
    top_k: int = Field(default=20, ge=1, le=50)
    custom_seeds: List[str] = Field(default_factory=list, max_length=20)

    @field_validator('start', 'end')
    @classmethod
    def _iso_date(cls, value: str) -> str:
        try:
            return datetime.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @field_validator('val_start', 'oos_start')
    @classmethod
    def _opt_iso_date(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @field_validator('windows')
    @classmethod
    def _valid_windows(cls, value: List[int]) -> List[int]:
        cleaned = sorted({int(w) for w in value})
        if not cleaned or any(w < 2 or w > 252 for w in cleaned):
            raise ValueError('windows must contain integers between 2 and 252')
        return cleaned

    @model_validator(mode='after')
    def _validate_mine(self):
        if self.start > self.end:
            raise ValueError(f'start {self.start} is after end {self.end}')
        if self.mode == 'ts' and self.preprocess in ('rank', 'zscore'):
            raise ValueError(
                f"Cross-sectional preprocess {self.preprocess!r} cannot be used in time-series ('ts') mode"
            )
        if self.split_mode == 'holdout':
            if bool(self.val_start) != bool(self.oos_start):
                raise ValueError('val_start and oos_start must both be provided for custom date splits')
            if self.val_start and self.oos_start:
                if not (self.start < self.val_start < self.oos_start < self.end):
                    raise ValueError('Custom split dates must satisfy start < val_start < oos_start < end')
            elif self.train_ratio + self.val_ratio > 0.90:
                raise ValueError('train_ratio + val_ratio must be <= 0.90 to leave at least 10% for OOS')
        return self


class ExprEvalRequest(BaseModel):
    """Request payload for ``POST /api/mining/eval-expr``."""

    expr: str = Field(min_length=1, max_length=1000)
    symbols: List[str] = Field(min_length=1)
    start: str
    end: str
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    mode: Literal['cs', 'ts'] = 'cs'
    split_mode: Literal['holdout', 'walk_forward'] = 'holdout'
    train_ratio: float = Field(default=0.60, ge=0.20, le=0.80, allow_inf_nan=False)
    val_ratio: float = Field(default=0.20, ge=0.10, le=0.50, allow_inf_nan=False)
    val_start: Optional[str] = None
    oos_start: Optional[str] = None
    horizon: int = Field(default=5, ge=1, le=60)
    rebalance_days: int = Field(default=5, ge=1, le=60)
    preprocess: Literal[
        'auto', 'rank', 'zscore', 'forecast', 'ts_zscore', 'ts_rank', 'sign', 'raw',
    ] = 'auto'
    cost_bps: float = Field(default=2.0, ge=0.0, le=100.0, allow_inf_nan=False)
    vol_window: int = Field(default=20, ge=5, le=120)
    ts_threshold: float = Field(default=0.0, ge=0.0, le=2.0, allow_inf_nan=False)
    direction: Optional[Literal[1, -1]] = None
    preview_symbol: Optional[str] = None

    @field_validator('start', 'end')
    @classmethod
    def _iso_date(cls, value: str) -> str:
        try:
            return datetime.date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @field_validator('val_start', 'oos_start')
    @classmethod
    def _opt_iso_date(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @model_validator(mode='after')
    def _window_in_order(self):
        if self.start > self.end:
            raise ValueError(f'start {self.start} is after end {self.end}')
        if self.mode == 'ts' and self.preprocess in ('rank', 'zscore'):
            raise ValueError(
                f"Cross-sectional preprocess {self.preprocess!r} cannot be used in time-series ('ts') mode"
            )
        return self


class MiningExportRequest(BaseModel):
    """Request payload for ``POST /api/mining/export`` & ``/export/preview``."""

    key: str = Field(min_length=2, max_length=48)
    expr: str = Field(min_length=1, max_length=1000)
    label: str = Field(default='', max_length=80)
    category: Literal['momentum', 'carry', 'volatility', 'flow', 'mean_reversion', 'custom'] = 'custom'
    mode: Literal['cs', 'ts', 'both'] = 'both'
    direction: Literal[1, -1] = 1
    parameterize_windows: bool = True
    overwrite_custom: bool = False
    description: str = Field(default='', max_length=400)


# Alert previews replay the engine up to the latest bar but are not a run:
# nothing is written to history, and the form does not ask for cash, slippage,
# or a window. The window still has to be a pair of real dates in order so a
# caller who *does* name one cannot sneak a reversed range past the job.
_ALERT_START = '2018-01-01'


class AlertPreviewRequest(BaseModel):
    strategy: str
    symbols: List[str]
    params: Dict[str, object] = Field(default_factory=dict)
    cash: float = Field(
        default=DEFAULT_ALERT_CASH, gt=0, allow_inf_nan=False,
        description='Reference account equity (CNY) for capital-aware sizing and margin checks.',
    )
    start: Optional[str] = None
    end: Optional[str] = None
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    monitor_id: Optional[str] = None

    @field_validator('start', 'end')
    @classmethod
    def _iso_date(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None

    @model_validator(mode='after')
    def _default_window_in_order(self):
        if self.start is None:
            self.start = _ALERT_START
        if self.end is None:
            self.end = datetime.date.today().isoformat()
        if self.start > self.end:
            raise ValueError(f'start {self.start} is after end {self.end}')
        return self


class AlertMonitorRequest(BaseModel):
    name: str = Field(default='', max_length=120)
    strategy: str = Field(min_length=1, max_length=120)
    symbols: List[str] = Field(min_length=1)
    params: Dict[str, object] = Field(default_factory=dict)
    cash: float = Field(
        default=DEFAULT_ALERT_CASH, gt=0, allow_inf_nan=False,
        description='Reference account equity (CNY) used during alert replay.',
    )
    start: Optional[str] = None
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    notify_enabled: bool = True

    @field_validator('start')
    @classmethod
    def _iso_start(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None


class AlertMonitorImportItem(BaseModel):
    id: Optional[str] = Field(default=None, max_length=64)
    name: str = Field(default='', max_length=120)
    strategy: str = Field(min_length=1, max_length=120)
    symbols: List[str] = Field(default_factory=list)
    params: Dict[str, object] = Field(default_factory=dict)
    cash: float = Field(default=DEFAULT_ALERT_CASH, gt=0, allow_inf_nan=False)
    start: Optional[str] = None
    roll_mode: Literal['calendar', 'oi'] = 'calendar'
    notify_enabled: bool = True
    created_at: Optional[float] = Field(default=None, allow_inf_nan=False)

    @field_validator('start')
    @classmethod
    def _iso_start(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.date.fromisoformat(text).isoformat()
        except ValueError:
            raise ValueError(f'expected a date as YYYY-MM-DD, got {value!r}') from None


class AlertMonitorImportRequest(BaseModel):
    entries: List[AlertMonitorImportItem] = Field(default_factory=list)


class NotifyChannelRequest(BaseModel):
    kind: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=120)
    enabled: bool = True
    config: Dict[str, object] = Field(default_factory=dict)


class AlertScheduleRequest(BaseModel):
    enabled: bool = False
    times: List[str] = Field(default_factory=lambda: ['15:30'])
    timezone: str = Field(default='Asia/Shanghai', min_length=1, max_length=64)
    weekdays_only: bool = True
    update_data: bool = True
    language: Literal['zh', 'en'] = 'zh'


class AlertDispatchRequest(BaseModel):
    update_data: Optional[bool] = None
    monitor_ids: Optional[List[str]] = None
    channel_ids: Optional[List[str]] = None


class BatchDeleteRunsRequest(BaseModel):
    ids: List[str] = Field(min_length=1, max_length=200)

    @field_validator('ids')
    @classmethod
    def _non_empty_ids(cls, value: List[str]) -> List[str]:
        cleaned = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if not cleaned:
            raise ValueError('At least one run id is required.')
        return cleaned


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class PasswordUpdateRequest(BaseModel):
    """Set, change, or clear the optional web-access password.

    ``password`` omitted or empty means "clear". A first-time set leaves
    ``current`` out; once a password exists, ``current`` has to match it.
    Length is checked in ``web.auth.set_password`` so an empty value can
    still mean clear rather than fail a min-length validator.
    """

    current: Optional[str] = Field(default=None, max_length=256)
    password: Optional[str] = Field(default=None, max_length=256)

    @field_validator('current', 'password')
    @classmethod
    def _empty_as_none(cls, value: Optional[str]) -> Optional[str]:
        if value is None or value == '':
            return None
        return value
