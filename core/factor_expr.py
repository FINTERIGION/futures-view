"""Strongly-typed causal expression engine for CTA futures factor mining.

Provides a safe recursive-descent parser (no ``eval``), static type checking
(``panel`` vs ``window`` vs ``scalar``), canonicalization and structural AST
deduplication, a bounded DAG common-subexpression cache (CSE), deterministic
bilingual (``zh`` / ``en``) explanations, and clean Python ``Factor`` code
generation.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import math
import re
from typing import Any, Callable, Dict, Literal, Optional, Tuple

import numpy as np

from core.factor_ops import (
    cs_demean,
    cs_rank,
    cs_zscore,
    op_abs,
    op_neg,
    op_safe_div,
    op_sign,
    op_signed_log,
    op_signed_power,
    op_tanh,
    ts_argmax,
    ts_argmin,
    ts_corr,
    ts_cov,
    ts_decay_linear,
    ts_delay,
    ts_delta,
    ts_ema,
    ts_ir,
    ts_max,
    ts_min,
    ts_rank_pct,
    ts_resid,
    ts_returns,
    ts_skew,
    ts_slope,
    ts_sma,
    ts_std,
    ts_zscore,
)
from core.registry import snake_name
from factors.base import FactorContext

__all__ = [
    'ExprType',
    'ExprError',
    'ExprNode',
    'FeatureNode',
    'WindowNode',
    'ScalarNode',
    'OpNode',
    'FeatureSpec',
    'OpSpec',
    'FEATURE_GROUPS',
    'OP_GROUPS',
    'FEATURES',
    'OPERATORS',
    'PROTECTED_FACTOR_KEYS',
    'DEFAULT_WINDOWS',
    'WINDOW_PRESETS',
    'parse_expr',
    'format_expr',
    'canonical_expr',
    'expr_stats',
    'collect_subtrees',
    'subtree_jaccard',
    'ast_to_dict',
    'explain_expr',
    'ExprEvalContext',
    'evaluate_expr',
    'validate_export_key',
    'key_to_class_name',
    'generate_factor_code',
    'mining_metadata',
]

ExprType = Literal['panel', 'window', 'scalar']

WINDOW_MIN = 1
WINDOW_MAX = 252
SCALAR_MIN = -3.0
SCALAR_MAX = 3.0

DEFAULT_WINDOWS: Tuple[int, ...] = (5, 10, 20, 40, 60, 120)
WINDOW_PRESETS: Dict[str, Tuple[int, ...]] = {
    'short': (3, 5, 10, 15, 20),
    'medium': (5, 10, 20, 40, 60),
    'full': (5, 10, 20, 40, 60, 120),
    'long': (10, 20, 40, 60, 120, 180, 240),
}

PROTECTED_FACTOR_KEYS = frozenset({
    'vol_adj_momentum',
    'term_structure_carry',
    'basis_momentum',
    'oi_inflow',
    'vol_compression',
    'return_skewness',
    'ewmac',
    'my_factor',
    'base',
    '__init__',
})


class ExprError(ValueError):
    """Structured parse, type, feature, operator, or mode error."""

    def __init__(
        self,
        message: str,
        *,
        pos: Optional[int] = None,
        token: Optional[str] = None,
        kind: Literal['syntax', 'type', 'feature', 'operator', 'mode'] = 'syntax',
    ):
        super().__init__(message)
        self.message = message
        self.pos = pos
        self.token = token
        self.kind = kind

    def to_dict(self) -> dict[str, Any]:
        return {
            'message': self.message,
            'pos': self.pos,
            'token': self.token,
            'kind': self.kind,
        }


# ---------------------------------------------------------------------
# Immutable typed AST nodes
# ---------------------------------------------------------------------

class ExprNode:
    expr_type: ExprType


@dataclass(frozen=True)
class FeatureNode(ExprNode):
    name: str
    expr_type: ExprType = 'panel'


@dataclass(frozen=True)
class WindowNode(ExprNode):
    value: int
    expr_type: ExprType = 'window'


@dataclass(frozen=True)
class ScalarNode(ExprNode):
    value: float
    expr_type: ExprType = 'scalar'


@dataclass(frozen=True)
class OpNode(ExprNode):
    op: str
    args: Tuple[ExprNode, ...]
    expr_type: ExprType = 'panel'


# ---------------------------------------------------------------------
# Feature & Operator registries
# ---------------------------------------------------------------------

@dataclass(frozen=True)
class FeatureSpec:
    name: str
    group: str
    label_zh: str
    label_en: str
    desc_zh: str
    desc_en: str


@dataclass(frozen=True)
class OpSpec:
    name: str
    group: str
    arg_types: Tuple[ExprType, ...]
    fn: Callable[..., np.ndarray]
    label_zh: str
    label_en: str
    signature: str
    min_window: int = 2
    max_window: int = WINDOW_MAX
    cs_only: bool = False
    commutative: bool = False
    commutative_pair: bool = False  # first two args are commutative (ts_corr, ts_cov)
    infix: Optional[str] = None


FEATURE_GROUPS: Tuple[dict[str, str], ...] = (
    {'key': 'ohlc', 'label_zh': '基础量价', 'label_en': 'Price & OHLC'},
    {'key': 'flow', 'label_zh': '量仓资金流', 'label_en': 'Volume & OI Flow'},
    {'key': 'term_structure', 'label_zh': '期限结构', 'label_en': 'Term Structure'},
)

OP_GROUPS: Tuple[dict[str, Any], ...] = (
    {'key': 'trend', 'label_zh': '趋势均线', 'label_en': 'Trend & Moving Avg', 'cs_only': False},
    {'key': 'extremes', 'label_zh': '极值分位', 'label_en': 'Extremes & Rank', 'cs_only': False},
    {'key': 'volatility_corr', 'label_zh': '波动与相关', 'label_en': 'Volatility & Corr', 'cs_only': False},
    {'key': 'cross_section', 'label_zh': '截面变换', 'label_en': 'Cross-Sectional', 'cs_only': True},
    {'key': 'math', 'label_zh': '算术非线性', 'label_en': 'Arithmetic & Nonlinear', 'cs_only': False},
)

FEATURES: Dict[str, FeatureSpec] = {
    spec.name: spec
    for spec in (
        FeatureSpec('close', 'ohlc', '复权收盘价', 'Adjusted Close', '无跳空复权收盘价', 'Causal roll-adjusted close'),
        FeatureSpec('open', 'ohlc', '复权开盘价', 'Adjusted Open', '无跳空复权开盘价', 'Causal roll-adjusted open'),
        FeatureSpec('high', 'ohlc', '复权最高价', 'Adjusted High', '无跳空复权最高价', 'Causal roll-adjusted high'),
        FeatureSpec('low', 'ohlc', '复权最低价', 'Adjusted Low', '无跳空复权最低价', 'Causal roll-adjusted low'),
        FeatureSpec('settle', 'ohlc', '复权结算价', 'Adjusted Settle', '无跳空复权结算价', 'Causal roll-adjusted settle'),
        FeatureSpec('ret1', 'ohlc', '日对数收益', '1d Log Return', '1日复权收盘对数收益率', '1-bar log return on adjusted close'),
        FeatureSpec('intraday_ret', 'ohlc', '日内收益', 'Intraday Return', '(收盘-开盘)/开盘', '(close - open) / open'),
        FeatureSpec('overnight_ret', 'ohlc', '隔夜跳空收益', 'Overnight Return', '无换月跳空的隔夜对数收益 ln(开盘/昨收)', 'Roll-free overnight log return'),
        FeatureSpec('vwap_wedge', 'ohlc', '收盘结算偏离', 'Close-VWAP Wedge', '收盘价相对全日结算价(VWAP)对数偏离 ln(close/settle)', 'Log close-over-settle VWAP wedge'),
        FeatureSpec('hl_range', 'ohlc', '日内振幅', 'High-Low Range', '(最高-最低)/收盘', '(high - low) / close'),
        FeatureSpec('close_pos', 'ohlc', '收盘位置', 'Close Position', '(收盘-最低)/(最高-最低)', '(close - low) / (high - low)'),
        FeatureSpec('volume', 'flow', '加权成交量', 'Weighted Volume', '持仓加权连续成交量', 'OI-weighted continuous volume'),
        FeatureSpec('oi', 'flow', '加权持仓量', 'Weighted OI', '持仓加权连续持仓量', 'OI-weighted continuous open interest'),
        FeatureSpec('vol_chg', 'flow', '成交量变化', 'Volume Change', '1日成交量对数变化', '1-bar log change in volume'),
        FeatureSpec('oi_chg', 'flow', '持仓量变化', 'OI Change', '1日持仓量对数变化', '1-bar log change in open interest'),
        FeatureSpec('vol_oi_ratio', 'flow', '量仓比', 'Volume/OI Ratio', '成交量/持仓量（投机活跃度）', 'volume / open interest'),
        FeatureSpec('amihud', 'flow', '相对冲击成本', 'Relative Amihud', '量纲无关的单位相对成交量收益冲击 |ret1|/(vol/sma20)', 'Scale-free return impact per relative volume'),
        FeatureSpec('carry', 'term_structure', '展期收益', 'Annualized Carry', '年化近远月期限结构贴水率', 'Annualized near-vs-far log carry'),
        FeatureSpec('basis_ret', 'term_structure', '基差日收益', 'Basis Return', '无跳空近月减远月日对数收益', 'Roll-free near-minus-far daily log return'),
        FeatureSpec('far_ret', 'term_structure', '远月日收益', 'Deferred Return', '无跳空次主力远月合约日对数收益 (ret1 - basis_ret)', 'Roll-free deferred contract daily log return'),
    )
}


def _op_add(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(invalid='ignore', over='ignore'):
        res = a + b
    return np.where(np.isfinite(res), res, np.nan)


def _op_sub(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(invalid='ignore', over='ignore'):
        res = a - b
    return np.where(np.isfinite(res), res, np.nan)


def _op_mul(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    with np.errstate(invalid='ignore', over='ignore'):
        res = a * b
    return np.where(np.isfinite(res), np.clip(res, -1e12, 1e12), np.nan)


def _op_ts_returns(x: np.ndarray, w: int) -> np.ndarray:
    return ts_returns(x, int(w), log=True)


def _op_ts_sma(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_sma(x, wi, min_periods=max(2, wi // 3))


def _op_ts_std(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_std(x, wi, min_periods=max(2, wi // 3))


def _op_ts_min(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_min(x, wi, min_periods=max(2, wi // 3))


def _op_ts_max(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_max(x, wi, min_periods=max(2, wi // 3))


def _op_ts_argmax(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_argmax(x, wi, min_periods=max(2, wi // 3))


def _op_ts_argmin(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_argmin(x, wi, min_periods=max(2, wi // 3))


def _op_ts_decay_linear(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_decay_linear(x, wi, min_periods=max(2, wi // 3))


def _op_cs_rank(x: np.ndarray) -> np.ndarray:
    return cs_rank(x, center=True)


def _op_ts_ir(x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_ir(x, wi, min_periods=max(3, wi // 3))


def _op_ts_resid(y: np.ndarray, x: np.ndarray, w: int) -> np.ndarray:
    wi = int(w)
    return ts_resid(y, x, wi, min_periods=max(5, wi // 3))


OPERATORS: Dict[str, OpSpec] = {
    spec.name: spec
    for spec in (
        # Trend / Moving average
        OpSpec('ts_returns', 'trend', ('panel', 'window'), _op_ts_returns, '对数收益率', 'Log Return', 'ts_returns(x, w)', min_window=1),
        OpSpec('ts_delta', 'trend', ('panel', 'window'), ts_delta, '时序差分', 'Delta', 'ts_delta(x, w)', min_window=1),
        OpSpec('ts_delay', 'trend', ('panel', 'window'), ts_delay, '时序滞后', 'Delay', 'ts_delay(x, w)', min_window=1),
        OpSpec('ts_sma', 'trend', ('panel', 'window'), _op_ts_sma, '简单均线', 'Rolling Mean', 'ts_sma(x, w)', min_window=2),
        OpSpec('ts_ema', 'trend', ('panel', 'window'), ts_ema, '指数均线', 'EMA', 'ts_ema(x, w)', min_window=2),
        OpSpec('ts_decay_linear', 'trend', ('panel', 'window'), _op_ts_decay_linear, '线性衰减均值', 'Linear Decay Mean', 'ts_decay_linear(x, w)', min_window=2),
        OpSpec('ts_slope', 'trend', ('panel', 'window'), ts_slope, '线性趋势斜率', 'OLS Slope', 'ts_slope(x, w)', min_window=3),
        # Extremes / Rank
        OpSpec('ts_min', 'extremes', ('panel', 'window'), _op_ts_min, '滚动最小值', 'Rolling Min', 'ts_min(x, w)', min_window=2),
        OpSpec('ts_max', 'extremes', ('panel', 'window'), _op_ts_max, '滚动最大值', 'Rolling Max', 'ts_max(x, w)', min_window=2),
        OpSpec('ts_rank_pct', 'extremes', ('panel', 'window'), ts_rank_pct, '时序分位排名', 'TS Percentile Rank', 'ts_rank_pct(x, w)', min_window=3),
        OpSpec('ts_argmax', 'extremes', ('panel', 'window'), _op_ts_argmax, '新高距今位置', 'TS Argmax Pos', 'ts_argmax(x, w)', min_window=2),
        OpSpec('ts_argmin', 'extremes', ('panel', 'window'), _op_ts_argmin, '新低距今位置', 'TS Argmin Pos', 'ts_argmin(x, w)', min_window=2),
        # Volatility & Correlation
        OpSpec('ts_std', 'volatility_corr', ('panel', 'window'), _op_ts_std, '滚动标准差', 'Rolling Std', 'ts_std(x, w)', min_window=2),
        OpSpec('ts_zscore', 'volatility_corr', ('panel', 'window'), ts_zscore, '时序标准化', 'TS Z-Score', 'ts_zscore(x, w)', min_window=3),
        OpSpec('ts_ir', 'volatility_corr', ('panel', 'window'), _op_ts_ir, '滚动信息比', 'Rolling IR', 'ts_ir(x, w)', min_window=5),
        OpSpec('ts_skew', 'volatility_corr', ('panel', 'window'), ts_skew, '滚动偏度', 'Rolling Skewness', 'ts_skew(x, w)', min_window=5),
        OpSpec('ts_corr', 'volatility_corr', ('panel', 'panel', 'window'), ts_corr, '滚动相关性', 'Rolling Corr', 'ts_corr(x, y, w)', min_window=5, commutative_pair=True),
        OpSpec('ts_cov', 'volatility_corr', ('panel', 'panel', 'window'), ts_cov, '滚动协方差', 'Rolling Cov', 'ts_cov(x, y, w)', min_window=5, commutative_pair=True),
        OpSpec('ts_resid', 'volatility_corr', ('panel', 'panel', 'window'), _op_ts_resid, '滚动正交残差', 'Rolling Orth Residual', 'ts_resid(x, y, w)', min_window=10),
        # Cross-sectional
        OpSpec('cs_rank', 'cross_section', ('panel',), _op_cs_rank, '截面排名', 'CS Rank', 'cs_rank(x)', cs_only=True),
        OpSpec('cs_zscore', 'cross_section', ('panel',), cs_zscore, '截面标准化', 'CS Z-Score', 'cs_zscore(x)', cs_only=True),
        OpSpec('cs_demean', 'cross_section', ('panel',), cs_demean, '截面去均值', 'CS Demean', 'cs_demean(x)', cs_only=True),
        # Arithmetic / Nonlinear
        OpSpec('add', 'math', ('panel', 'panel'), _op_add, '相加', 'Add', 'add(x, y)', commutative=True, infix='+'),
        OpSpec('sub', 'math', ('panel', 'panel'), _op_sub, '相减', 'Subtract', 'sub(x, y)', infix='-'),
        OpSpec('mul', 'math', ('panel', 'panel'), _op_mul, '相乘', 'Multiply', 'mul(x, y)', commutative=True, infix='*'),
        OpSpec('div', 'math', ('panel', 'panel'), op_safe_div, '安全相除', 'Safe Divide', 'div(x, y)', infix='/'),
        OpSpec('abs', 'math', ('panel',), op_abs, '绝对值', 'Abs', 'abs(x)'),
        OpSpec('neg', 'math', ('panel',), op_neg, '取反', 'Negate', 'neg(x)'),
        OpSpec('sign', 'math', ('panel',), op_sign, '符号函数', 'Sign', 'sign(x)'),
        OpSpec('signed_log', 'math', ('panel',), op_signed_log, '带符号对数', 'Signed Log', 'signed_log(x)'),
        OpSpec('tanh', 'math', ('panel',), op_tanh, '双曲正切压缩', 'Tanh Squash', 'tanh(x)'),
        OpSpec('signed_power', 'math', ('panel', 'scalar'), op_signed_power, '带符号幂次', 'Signed Power', 'signed_power(x, p)'),
    )
}

_OP_ALIASES: Dict[str, str] = {
    'safe_div': 'div',
    'ts_mean': 'ts_sma',
}


# ---------------------------------------------------------------------
# Tokenizer & Recursive-Descent Parser (with strict static type checks)
# ---------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r'\s*(?:'
    r'(?P<NUMBER>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)'
    r'|(?P<IDENT>[A-Za-z_][A-Za-z0-9_]*)'
    r'|(?P<OP>[+\-*/(),])'
    r'|(?P<BAD>.)'
    r')'
)


@dataclass(frozen=True)
class _Token:
    kind: str  # NUMBER | IDENT | OP | EOF
    value: str
    pos: int


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN_RE.match(text, pos)
        if not m:
            break
        kind = m.lastgroup
        val = m.group(kind)
        tok_pos = m.start(kind)
        if kind == 'BAD':
            raise ExprError(f'Unexpected character {val!r} at position {tok_pos}', pos=tok_pos, token=val, kind='syntax')
        tokens.append(_Token(kind, val, tok_pos))
        pos = m.end()
    tokens.append(_Token('EOF', '', n))
    return tokens


class _Parser:
    def __init__(self, tokens: list[_Token], *, mode: Literal['cs', 'ts', 'both'] = 'cs'):
        self.tokens = tokens
        self.i = 0
        self.mode = mode

    def _peek(self) -> _Token:
        return self.tokens[self.i]

    def _next(self) -> _Token:
        tok = self.tokens[self.i]
        if self.i < len(self.tokens) - 1:
            self.i += 1
        return tok

    def parse(self) -> ExprNode:
        if self._peek().kind == 'EOF':
            raise ExprError('Expression must not be empty', pos=0, kind='syntax')
        node = self._parse_add_sub()
        if self._peek().kind != 'EOF':
            tok = self._peek()
            raise ExprError(
                f'Unexpected token {tok.value!r} at position {tok.pos}',
                pos=tok.pos, token=tok.value, kind='syntax',
            )
        if node.expr_type != 'panel':
            raise ExprError(
                'Top-level expression must evaluate to a panel series, not a bare number',
                pos=0, kind='type',
            )
        return node

    def _parse_add_sub(self) -> ExprNode:
        node = self._parse_mul_div()
        while self._peek().kind == 'OP' and self._peek().value in ('+', '-'):
            op_tok = self._next()
            right = self._parse_mul_div()
            op_name = 'add' if op_tok.value == '+' else 'sub'
            node = self._build_binary_math(op_name, node, right, op_tok.pos)
        return node

    def _parse_mul_div(self) -> ExprNode:
        node = self._parse_unary()
        while self._peek().kind == 'OP' and self._peek().value in ('*', '/'):
            op_tok = self._next()
            right = self._parse_unary()
            op_name = 'mul' if op_tok.value == '*' else 'div'
            node = self._build_binary_math(op_name, node, right, op_tok.pos)
        return node

    def _parse_unary(self) -> ExprNode:
        tok = self._peek()
        if tok.kind == 'OP' and tok.value == '-':
            self._next()
            inner = self._parse_unary()
            if isinstance(inner, ScalarNode):
                return ScalarNode(-inner.value)
            if isinstance(inner, WindowNode):
                return ScalarNode(-float(inner.value))
            return OpNode('neg', (inner,))
        if tok.kind == 'OP' and tok.value == '+':
            self._next()
            return self._parse_unary()
        return self._parse_primary()

    def _parse_primary(self) -> ExprNode:
        tok = self._peek()
        if tok.kind == 'OP' and tok.value == '(':
            self._next()
            inner = self._parse_add_sub()
            if self._peek().kind != 'OP' or self._peek().value != ')':
                cur = self._peek()
                raise ExprError(
                    f"Expected ')' at position {cur.pos}",
                    pos=cur.pos, token=cur.value or None, kind='syntax',
                )
            self._next()
            return inner

        if tok.kind == 'NUMBER':
            self._next()
            raw = tok.value
            if '.' not in raw and 'e' not in raw.lower():
                return WindowNode(int(raw))
            val = float(raw)
            if not math.isfinite(val):
                raise ExprError(f'Non-finite numeric literal {raw!r}', pos=tok.pos, token=raw, kind='syntax')
            return ScalarNode(val)

        if tok.kind == 'IDENT':
            self._next()
            name = tok.value
            if self._peek().kind == 'OP' and self._peek().value == '(':
                return self._parse_call(name, tok.pos)
            if name in FEATURES:
                return FeatureNode(name)
            if name in OPERATORS or name in _OP_ALIASES:
                raise ExprError(
                    f'Operator {name!r} must be called with parentheses, e.g. {OPERATORS.get(_OP_ALIASES.get(name, name), OPERATORS.get(name)).signature}',
                    pos=tok.pos, token=name, kind='syntax',
                )
            raise ExprError(
                f'Unknown feature {name!r}. Available: {", ".join(sorted(FEATURES))}',
                pos=tok.pos, token=name, kind='feature',
            )

        raise ExprError(
            f'Unexpected token {tok.value!r} at position {tok.pos}',
            pos=tok.pos, token=tok.value or None, kind='syntax',
        )

    def _parse_call(self, raw_name: str, pos: int) -> ExprNode:
        op_name = _OP_ALIASES.get(raw_name, raw_name)
        spec = OPERATORS.get(op_name)
        if spec is None:
            raise ExprError(
                f'Unknown operator {raw_name!r}',
                pos=pos, token=raw_name, kind='operator',
            )
        if spec.cs_only and self.mode == 'ts':
            raise ExprError(
                f'Cross-sectional operator {op_name!r} cannot be used in TS mode',
                pos=pos, token=raw_name, kind='mode',
            )

        self._next()  # consume '('
        args: list[Tuple[ExprNode, int]] = []
        if not (self._peek().kind == 'OP' and self._peek().value == ')'):
            while True:
                arg_pos = self._peek().pos
                arg = self._parse_add_sub()
                args.append((arg, arg_pos))
                if self._peek().kind == 'OP' and self._peek().value == ',':
                    self._next()
                    continue
                break
        if self._peek().kind != 'OP' or self._peek().value != ')':
            cur = self._peek()
            raise ExprError(
                f"Expected ')' to close {raw_name}(...) at position {cur.pos}",
                pos=cur.pos, token=cur.value or None, kind='syntax',
            )
        self._next()  # consume ')'

        if len(args) != len(spec.arg_types):
            raise ExprError(
                f'{op_name} expects {len(spec.arg_types)} argument(s) ({spec.signature}), got {len(args)}',
                pos=pos, token=raw_name, kind='type',
            )

        if op_name in ('add', 'sub', 'mul', 'div'):
            return self._build_binary_math(op_name, args[0][0], args[1][0], pos)

        coerced: list[ExprNode] = []
        for idx, ((arg, arg_pos), expected) in enumerate(zip(args, spec.arg_types), start=1):
            if expected == 'panel':
                if arg.expr_type != 'panel':
                    raise ExprError(
                        f'{op_name} argument #{idx} expects a panel series, got constant {format_expr(arg)!r}',
                        pos=arg_pos, token=format_expr(arg), kind='type',
                    )
                coerced.append(arg)
            elif expected == 'window':
                if not isinstance(arg, WindowNode):
                    raise ExprError(
                        f'{op_name} argument #{idx} expects an integer window [{spec.min_window}, {spec.max_window}], '
                        f'got {format_expr(arg)!r}',
                        pos=arg_pos, token=format_expr(arg), kind='type',
                    )
                if not (spec.min_window <= arg.value <= spec.max_window):
                    raise ExprError(
                        f'{op_name} window must be in [{spec.min_window}, {spec.max_window}], got {arg.value}',
                        pos=arg_pos, token=str(arg.value), kind='type',
                    )
                coerced.append(arg)
            elif expected == 'scalar':
                if isinstance(arg, WindowNode):
                    val = float(arg.value)
                elif isinstance(arg, ScalarNode):
                    val = float(arg.value)
                else:
                    raise ExprError(
                        f'{op_name} argument #{idx} expects a scalar number, got {format_expr(arg)!r}',
                        pos=arg_pos, token=format_expr(arg), kind='type',
                    )
                if op_name == 'signed_power' and (val == 0.0 or not (SCALAR_MIN <= val <= SCALAR_MAX)):
                    raise ExprError(
                        f'signed_power exponent must be non-zero in [{SCALAR_MIN}, {SCALAR_MAX}], got {val}',
                        pos=arg_pos, token=str(val), kind='type',
                    )
                coerced.append(ScalarNode(val))
        return OpNode(op_name, tuple(coerced))

    def _build_binary_math(self, op_name: str, left: ExprNode, right: ExprNode, pos: int) -> ExprNode:
        # Allow constant folding on scalar/window literals, and panel-op-scalar convenience in sandbox.
        l_num = float(left.value) if isinstance(left, (WindowNode, ScalarNode)) else None
        r_num = float(right.value) if isinstance(right, (WindowNode, ScalarNode)) else None
        if l_num is not None and r_num is not None:
            if op_name == 'add':
                folded = l_num + r_num
            elif op_name == 'sub':
                folded = l_num - r_num
            elif op_name == 'mul':
                folded = l_num * r_num
            else:
                if abs(r_num) <= 1e-12:
                    raise ExprError('Division by zero in constant expression', pos=pos, kind='type')
                folded = l_num / r_num
            if not math.isfinite(folded):
                raise ExprError(
                    'Constant expression overflowed to a non-finite value',
                    pos=pos, kind='type',
                )
            return ScalarNode(folded)
        l_node = ScalarNode(l_num) if isinstance(left, WindowNode) else left
        r_node = ScalarNode(r_num) if isinstance(right, WindowNode) else right
        return OpNode(op_name, (l_node, r_node))


def parse_expr(text: str, *, mode: Literal['cs', 'ts', 'both'] = 'cs') -> ExprNode:
    """Parse and statically type-check a formula expression string."""
    if not isinstance(text, str):
        raise ExprError(f'Expression must be a string, got {type(text).__name__}', kind='syntax')
    if len(text) > 1000:
        raise ExprError('Expression exceeds maximum length (1000 chars)', kind='syntax')
    tokens = _tokenize(text)
    node = _Parser(tokens, mode=mode).parse()
    stats = expr_stats(node)
    if stats['nodes'] > 64:
        raise ExprError(f'Expression exceeds maximum complexity (64 nodes, got {stats["nodes"]})', kind='syntax')
    return node


# ---------------------------------------------------------------------
# Formatting, canonicalization, stats, AST inspection & explanation
# ---------------------------------------------------------------------

def _fmt_scalar(v: float) -> str:
    if float(v).is_integer():
        return f'{v:.1f}'
    return f'{v:.4g}'


def format_expr(node: ExprNode) -> str:
    """Render an AST node as a clean, human-readable expression string."""
    if isinstance(node, FeatureNode):
        return node.name
    if isinstance(node, WindowNode):
        return str(node.value)
    if isinstance(node, ScalarNode):
        return _fmt_scalar(node.value)
    if isinstance(node, OpNode):
        spec = OPERATORS[node.op]
        if node.op == 'neg':
            arg = node.args[0]
            inner = format_expr(arg)
            if isinstance(arg, OpNode) and OPERATORS[arg.op].infix:
                return f'-({inner})'
            return f'-{inner}'
        if spec.infix and len(node.args) == 2:
            a, b = node.args
            sa, sb = format_expr(a), format_expr(b)
            if isinstance(a, OpNode) and OPERATORS[a.op].infix in ('+', '-') and spec.infix in ('*', '/'):
                sa = f'({sa})'
            if isinstance(b, OpNode) and OPERATORS[b.op].infix:
                if spec.infix in ('-', '/') or (spec.infix == '*' and OPERATORS[b.op].infix in ('+', '-')):
                    sb = f'({sb})'
            return f'{sa} {spec.infix} {sb}'
        inner = ', '.join(format_expr(a) for a in node.args)
        return f'{node.op}({inner})'
    raise TypeError(f'Unsupported ExprNode: {type(node).__name__}')


def canonical_expr(node: ExprNode) -> str:
    """Canonical string representation with commutative operands sorted for CSE & dedup."""
    if isinstance(node, FeatureNode):
        return node.name
    if isinstance(node, WindowNode):
        return str(node.value)
    if isinstance(node, ScalarNode):
        return _fmt_scalar(node.value)
    if isinstance(node, OpNode):
        spec = OPERATORS[node.op]
        parts = [canonical_expr(a) for a in node.args]
        if spec.commutative and len(parts) == 2:
            parts.sort()
        elif spec.commutative_pair and len(parts) >= 2:
            parts[:2] = sorted(parts[:2])
        return f'{node.op}({",".join(parts)})'
    raise TypeError(f'Unsupported ExprNode: {type(node).__name__}')


def expr_stats(node: ExprNode) -> dict[str, Any]:
    """Return structural complexity and lookback metadata for an AST."""
    features: set[str] = set()
    ops: set[str] = set()

    def _walk(n: ExprNode) -> Tuple[int, int, int]:
        if isinstance(n, FeatureNode):
            features.add(n.name)
            lb = (
                20 if n.name == 'amihud'
                else (1 if n.name in ('ret1', 'overnight_ret', 'vol_chg', 'oi_chg', 'basis_ret', 'far_ret') else 0)
            )
            return 1, 1, lb
        if isinstance(n, (WindowNode, ScalarNode)):
            return 1, 1, 0
        if isinstance(n, OpNode):
            ops.add(n.op)
            child_res = [_walk(a) for a in n.args]
            nodes = 1 + sum(r[0] for r in child_res)
            depth = 1 + max((r[1] for r in child_res), default=0)
            child_lb = max((r[2] for r in child_res), default=0)
            own_lb = 0
            for a in n.args:
                if isinstance(a, WindowNode):
                    own_lb = max(own_lb, a.value)
            return nodes, depth, child_lb + own_lb
        return 1, 1, 0

    nodes, depth, max_lookback = _walk(node)
    return {
        'nodes': nodes,
        'depth': depth,
        'max_lookback': max_lookback,
        'features': sorted(features),
        'ops': sorted(ops),
    }


def collect_subtrees(node: ExprNode) -> set[str]:
    """Collect canonical representations of all panel-valued subtrees."""
    out: set[str] = set()

    def _walk(n: ExprNode) -> None:
        if n.expr_type == 'panel':
            out.add(canonical_expr(n))
        if isinstance(n, OpNode):
            for a in n.args:
                _walk(a)

    _walk(node)
    return out


def subtree_jaccard(a: ExprNode, b: ExprNode) -> float:
    """Structural Jaccard similarity in ``[0, 1]`` over canonical subtrees."""
    sa = collect_subtrees(a)
    sb = collect_subtrees(b)
    union = sa | sb
    if not union:
        return 0.0
    return float(len(sa & sb)) / float(len(union))


def ast_to_dict(node: ExprNode) -> dict[str, Any]:
    """Serialize AST into a nested dict for UI tree inspection."""
    if isinstance(node, FeatureNode):
        spec = FEATURES[node.name]
        return {'kind': 'feature', 'name': node.name, 'label_zh': spec.label_zh, 'label_en': spec.label_en}
    if isinstance(node, WindowNode):
        return {'kind': 'window', 'value': node.value}
    if isinstance(node, ScalarNode):
        return {'kind': 'scalar', 'value': node.value}
    if isinstance(node, OpNode):
        spec = OPERATORS[node.op]
        return {
            'kind': 'op',
            'op': node.op,
            'label_zh': spec.label_zh,
            'label_en': spec.label_en,
            'args': [ast_to_dict(a) for a in node.args],
        }
    raise TypeError(f'Unsupported ExprNode: {type(node).__name__}')


def explain_expr(node: ExprNode, *, lang: Literal['zh', 'en'] = 'zh') -> str:
    """Deterministic rule-based human-readable explanation of an expression tree."""
    if isinstance(node, FeatureNode):
        spec = FEATURES[node.name]
        return spec.label_zh if lang == 'zh' else spec.label_en
    if isinstance(node, WindowNode):
        return f'{node.value}日' if lang == 'zh' else f'{node.value}d'
    if isinstance(node, ScalarNode):
        return _fmt_scalar(node.value)
    if isinstance(node, OpNode):
        op = node.op
        e = [explain_expr(a, lang=lang) for a in node.args]
        if lang == 'zh':
            templates_zh = {
                'ts_returns': lambda: f'{e[0]}的{e[1]}对数收益率',
                'ts_delta': lambda: f'{e[0]}的{e[1]}变化量',
                'ts_delay': lambda: f'{e[1]}前的{e[0]}',
                'ts_sma': lambda: f'{e[0]}的{e[1]}均值',
                'ts_ema': lambda: f'{e[0]}的{e[1]}指数均线',
                'ts_decay_linear': lambda: f'{e[0]}的{e[1]}线性衰减均值',
                'ts_slope': lambda: f'{e[0]}的{e[1]}线性斜率',
                'ts_min': lambda: f'{e[0]}的{e[1]}最低值',
                'ts_max': lambda: f'{e[0]}的{e[1]}最高值',
                'ts_rank_pct': lambda: f'{e[0]}在过去{e[1]}的分位排名',
                'ts_argmax': lambda: f'{e[0]}过去{e[1]}高点距今位置',
                'ts_argmin': lambda: f'{e[0]}过去{e[1]}低点距今位置',
                'ts_std': lambda: f'{e[0]}的{e[1]}波动率',
                'ts_zscore': lambda: f'{e[0]}的{e[1]}时序标准化(Z-Score)',
                'ts_ir': lambda: f'{e[0]}的{e[1]}信息比(均值/波动)',
                'ts_skew': lambda: f'{e[0]}的{e[1]}偏度',
                'ts_corr': lambda: f'{e[0]}与{e[1]}的{e[2]}相关性',
                'ts_cov': lambda: f'{e[0]}与{e[1]}的{e[2]}协方差',
                'ts_resid': lambda: f'{e[0]}对{e[1]}的{e[2]}滚动正交残差',
                'cs_rank': lambda: f'对[{e[0]}]做截面排序',
                'cs_zscore': lambda: f'对[{e[0]}]做截面标准化',
                'cs_demean': lambda: f'对[{e[0]}]做截面去均值',
                'add': lambda: f'({e[0]} + {e[1]})',
                'sub': lambda: f'({e[0]} - {e[1]})',
                'mul': lambda: f'({e[0]} × {e[1]})',
                'div': lambda: f'({e[0]} ÷ {e[1]})',
                'abs': lambda: f'|{e[0]}|',
                'neg': lambda: f'反向({e[0]})',
                'sign': lambda: f'方向符号({e[0]})',
                'signed_log': lambda: f'对数压缩({e[0]})',
                'tanh': lambda: f'双曲正切压缩({e[0]})',
                'signed_power': lambda: f'({e[0]})的{e[1]}次带符号幂',
            }
            return templates_zh[op]()
        templates_en = {
            'ts_returns': lambda: f'{e[1]} log return of {e[0]}',
            'ts_delta': lambda: f'{e[1]} change of {e[0]}',
            'ts_delay': lambda: f'{e[0]} lagged by {e[1]}',
            'ts_sma': lambda: f'{e[1]} mean of {e[0]}',
            'ts_ema': lambda: f'{e[1]} EMA of {e[0]}',
            'ts_decay_linear': lambda: f'{e[1]} linear-decay mean of {e[0]}',
            'ts_slope': lambda: f'{e[1]} OLS trend slope of {e[0]}',
            'ts_min': lambda: f'{e[1]} rolling min of {e[0]}',
            'ts_max': lambda: f'{e[1]} rolling max of {e[0]}',
            'ts_rank_pct': lambda: f'{e[1]} percentile rank of {e[0]}',
            'ts_argmax': lambda: f'{e[1]} high recency of {e[0]}',
            'ts_argmin': lambda: f'{e[1]} low recency of {e[0]}',
            'ts_std': lambda: f'{e[1]} std of {e[0]}',
            'ts_zscore': lambda: f'{e[1]} time-series z-score of {e[0]}',
            'ts_ir': lambda: f'{e[1]} rolling IR of {e[0]}',
            'ts_skew': lambda: f'{e[1]} skewness of {e[0]}',
            'ts_corr': lambda: f'{e[2]} rolling corr({e[0]}, {e[1]})',
            'ts_cov': lambda: f'{e[2]} rolling cov({e[0]}, {e[1]})',
            'ts_resid': lambda: f'{e[2]} rolling orth-residual({e[0]} | {e[1]})',
            'cs_rank': lambda: f'cross-sectional rank of [{e[0]}]',
            'cs_zscore': lambda: f'cross-sectional z-score of [{e[0]}]',
            'cs_demean': lambda: f'cross-sectional demean of [{e[0]}]',
            'add': lambda: f'({e[0]} + {e[1]})',
            'sub': lambda: f'({e[0]} - {e[1]})',
            'mul': lambda: f'({e[0]} * {e[1]})',
            'div': lambda: f'({e[0]} / {e[1]})',
            'abs': lambda: f'|{e[0]}|',
            'neg': lambda: f'negated({e[0]})',
            'sign': lambda: f'sign({e[0]})',
            'signed_log': lambda: f'signed_log({e[0]})',
            'tanh': lambda: f'tanh({e[0]})',
            'signed_power': lambda: f'signed_power({e[0]}, {e[1]})',
        }
        return templates_en[op]()
    return ''


# ---------------------------------------------------------------------
# Cached DAG Evaluation Context
# ---------------------------------------------------------------------

class ExprEvalContext:
    """Evaluates typed expression trees over a ``FactorContext`` with CSE caching."""

    def __init__(self, ctx: FactorContext, *, max_cache_mb: float = 256.0):
        self.ctx = ctx
        self._tradable = ctx.tradable_mask()
        self._feature_cache: Dict[str, np.ndarray] = {}
        self._subexpr_cache: "OrderedDict[str, np.ndarray]" = OrderedDict()
        panel_bytes = max(1, ctx.n_symbols * ctx.n_bars * 8)
        self._max_entries = max(32, int((max_cache_mb * 1024 * 1024) // panel_bytes))
        self.cache_hits: int = 0
        self.cache_misses: int = 0

    @property
    def cache_hit_rate(self) -> float:
        tot = self.cache_hits + self.cache_misses
        return float(self.cache_hits) / float(tot) if tot > 0 else 0.0

    def feature(self, name: str) -> np.ndarray:
        cached = self._feature_cache.get(name)
        if cached is not None:
            return cached
        mat = self._compute_feature(name)
        mat = np.where(np.isfinite(mat) & self._tradable, mat, np.nan)
        mat.setflags(write=False)
        self._feature_cache[name] = mat
        return mat

    def _compute_feature(self, name: str) -> np.ndarray:
        ctx = self.ctx
        if name in ('open', 'high', 'low', 'close', 'settle'):
            return ctx.panel_adjusted(name).copy()
        if name == 'ret1':
            return ts_returns(ctx.panel_adjusted('close'), 1, log=True)
        if name == 'intraday_ret':
            c = ctx.panel_adjusted('close')
            o = ctx.panel_adjusted('open')
            return op_safe_div(c - o, o, clip=10.0)
        if name == 'overnight_ret':
            c = ctx.panel_adjusted('close')
            o = ctx.panel_adjusted('open')
            r1 = self.feature('ret1')
            ok = np.isfinite(c) & np.isfinite(o) & (c > 0.0) & (o > 0.0)
            with np.errstate(divide='ignore', invalid='ignore'):
                r_in = np.where(ok, np.log(np.where(ok, c / o, 1.0)), np.nan)
            return np.where(np.isfinite(r1) & np.isfinite(r_in), r1 - r_in, np.nan)
        if name == 'vwap_wedge':
            c = ctx.panel_adjusted('close')
            st = ctx.panel_adjusted('settle')
            ok = np.isfinite(c) & np.isfinite(st) & (c > 0.0) & (st > 0.0)
            with np.errstate(divide='ignore', invalid='ignore'):
                return np.where(ok, np.log(np.where(ok, c / st, 1.0)), np.nan)
        if name == 'hl_range':
            h = ctx.panel_adjusted('high')
            lo = ctx.panel_adjusted('low')
            c = ctx.panel_adjusted('close')
            return op_safe_div(h - lo, c, clip=10.0)
        if name == 'close_pos':
            h = ctx.panel_adjusted('high')
            lo = ctx.panel_adjusted('low')
            c = ctx.panel_adjusted('close')
            return op_safe_div(c - lo, h - lo, clip=2.0)
        if name == 'volume':
            v = ctx.panel_weighted('volume')
            return np.where(np.isfinite(v) & (v > 0.0), v, np.nan)
        if name == 'oi':
            oi = ctx.panel_weighted('oi')
            return np.where(np.isfinite(oi) & (oi > 0.0), oi, np.nan)
        if name == 'vol_chg':
            return ts_returns(self.feature('volume'), 1, log=True)
        if name == 'oi_chg':
            return ts_returns(self.feature('oi'), 1, log=True)
        if name == 'vol_oi_ratio':
            return op_safe_div(self.feature('volume'), self.feature('oi'), clip=1e4)
        if name == 'amihud':
            v = self.feature('volume')
            rel_v = op_safe_div(v, ts_sma(v, 20, min_periods=7), clip=1e4)
            return op_safe_div(op_abs(self.feature('ret1')), rel_v, clip=1e3)
        if name == 'carry':
            return ctx.panel_carry().copy()
        if name == 'basis_ret':
            return ctx.panel_basis_returns().copy()
        if name == 'far_ret':
            r1 = self.feature('ret1')
            br = self.feature('basis_ret')
            return np.where(np.isfinite(r1) & np.isfinite(br), r1 - br, np.nan)
        raise ExprError(f'Unknown feature {name!r}', kind='feature')

    def evaluate(self, node: ExprNode) -> np.ndarray:
        """Evaluate ``node`` to a read-only ``float64[n_symbols, n_bars]`` matrix."""
        if isinstance(node, FeatureNode):
            return self.feature(node.name)
        if isinstance(node, (WindowNode, ScalarNode)):
            raise ExprError('Cannot evaluate a bare constant as a panel matrix', kind='type')

        key = canonical_expr(node)
        cached = self._subexpr_cache.get(key)
        if cached is not None:
            self.cache_hits += 1
            self._subexpr_cache.move_to_end(key)
            return cached

        self.cache_misses += 1
        assert isinstance(node, OpNode)
        spec = OPERATORS[node.op]
        eval_args: list[Any] = []
        for arg in node.args:
            if isinstance(arg, WindowNode):
                eval_args.append(int(arg.value))
            elif isinstance(arg, ScalarNode):
                eval_args.append(float(arg.value))
            else:
                eval_args.append(self.evaluate(arg))

        raw = spec.fn(*eval_args)
        mat = np.asarray(raw, dtype='float64')
        mat = np.where(np.isfinite(mat) & self._tradable, mat, np.nan)
        mat.setflags(write=False)

        self._subexpr_cache[key] = mat
        if len(self._subexpr_cache) > self._max_entries:
            self._subexpr_cache.popitem(last=False)
        return mat


def evaluate_expr(
    expr: str | ExprNode,
    ctx: FactorContext | ExprEvalContext,
    *,
    mode: Literal['cs', 'ts', 'both'] = 'both',
    direction: int = 1,
) -> np.ndarray:
    """Convenience entry point returning a writable ``float64[n_syms, n_bars]`` array."""
    node = parse_expr(expr, mode=mode) if isinstance(expr, str) else expr
    eval_ctx = ctx if isinstance(ctx, ExprEvalContext) else ExprEvalContext(ctx)
    mat = eval_ctx.evaluate(node).copy()
    if direction == -1:
        mat = -mat
    return mat


# ---------------------------------------------------------------------
# Safe Factor plugin code generation (factors/<key>.py)
# ---------------------------------------------------------------------

_EXPORT_KEY_RE = re.compile(r'^[a-z][a-z0-9]*(?:_[a-z][a-z0-9]*)*$')


def validate_export_key(key: str) -> str:
    """Validate a candidate factor export key and guarantee snake_name round-trip."""
    clean = (key or '').strip()
    if not clean or len(clean) < 2 or len(clean) > 48:
        raise ValueError('Factor key must be 2-48 characters long (lowercase letters, digits, underscores)')
    if not _EXPORT_KEY_RE.match(clean):
        raise ValueError(
            'Factor key must use lowercase snake_case with every segment starting with a letter '
            '(e.g. "gp_carry_vol")'
        )
    if clean.endswith('_factor'):
        raise ValueError('Omit the trailing "_factor" suffix; it is added automatically to the class name')
    if clean in PROTECTED_FACTOR_KEYS:
        raise ValueError(f'Factor key {clean!r} is a protected built-in module and cannot be overwritten')
    return clean


def key_to_class_name(key: str) -> str:
    """Convert validated ``key`` to a Factor subclass name that round-trips via ``snake_name``."""
    clean = validate_export_key(key)
    pascal = ''.join(part.capitalize() for part in clean.split('_'))
    cls_name = f'{pascal}Factor' if '_' in clean else pascal
    # Sanity invariant: registry discovery must map this class back to the exact key.
    probe = type(cls_name, (), {})
    if snake_name(probe, 'factor') != clean:
        raise ValueError(f'Factor key {clean!r} cannot round-trip cleanly to a Factor class name')
    return cls_name


def _window_bounds(w: int, min_w: int, max_w: int) -> Tuple[int, int]:
    lo = max(min_w, min(w, max(2, w // 3)))
    hi = min(max_w, max(w + 10, int(w * 2.5)))
    if lo >= hi:
        lo = min_w
        hi = max(min_w + 1, min(max_w, w * 2))
    return lo, hi


def generate_factor_code(
    *,
    key: str,
    expr: str | ExprNode,
    label: str = '',
    category: str = 'custom',
    mode: Literal['cs', 'ts', 'both'] = 'both',
    direction: int = 1,
    parameterize_windows: bool = True,
    description: str = '',
) -> dict[str, Any]:
    """Generate a clean, self-contained ``factors/<key>.py`` module for ``expr``.

    Returns ``{'key', 'class_name', 'filename', 'expr', 'params', 'code'}``.
    """
    clean_key = validate_export_key(key)
    cls_name = key_to_class_name(clean_key)
    if category not in ('momentum', 'carry', 'volatility', 'flow', 'mean_reversion', 'custom'):
        raise ValueError(f'Unsupported category {category!r}')
    if mode not in ('cs', 'ts', 'both'):
        raise ValueError(f'Unsupported mode {mode!r}')
    if direction not in (1, -1):
        raise ValueError(f'direction must be 1 or -1, got {direction!r}')

    node = parse_expr(expr, mode='ts' if mode == 'ts' else 'cs') if isinstance(expr, str) else expr
    expr_str = format_expr(node)
    display_label = (label or '').strip() or clean_key.replace('_', ' ').title()
    zh_note = explain_expr(node, lang='zh')
    en_note = explain_expr(node, lang='en')

    used_ops: set[str] = set()
    used_features: list[str] = []
    seen_features: set[str] = set()
    win_params: list[Tuple[str, int, int, int]] = []  # (name, default, lo, hi)
    param_idx = 0

    def _collect_and_emit(n: ExprNode, parent_op: Optional[str] = None) -> str:
        nonlocal param_idx
        if isinstance(n, FeatureNode):
            if n.name not in seen_features:
                seen_features.add(n.name)
                used_features.append(n.name)
            return f'f_{n.name}'
        if isinstance(n, WindowNode):
            if parameterize_windows:
                param_idx += 1
                pname = f'w{param_idx}'
                spec = OPERATORS[parent_op] if parent_op else None
                lo, hi = _window_bounds(
                    n.value,
                    spec.min_window if spec else 2,
                    spec.max_window if spec else WINDOW_MAX,
                )
                win_params.append((pname, n.value, lo, hi))
                return f"int(self.p['{pname}'])"
            return str(n.value)
        if isinstance(n, ScalarNode):
            val = float(n.value)
            if not math.isfinite(val):
                raise ValueError(f'Non-finite scalar literal in factor expression: {val!r}')
            return repr(val)
        assert isinstance(n, OpNode)
        op = n.op
        args_code = [_collect_and_emit(a, parent_op=op) for a in n.args]

        if op == 'add':
            return f'({args_code[0]} + {args_code[1]})'
        if op == 'sub':
            return f'({args_code[0]} - {args_code[1]})'
        if op == 'mul':
            return f'({args_code[0]} * {args_code[1]})'
        if op == 'div':
            used_ops.add('op_safe_div')
            return f'op_safe_div({args_code[0]}, {args_code[1]})'
        if op == 'abs':
            used_ops.add('op_abs')
            return f'op_abs({args_code[0]})'
        if op == 'neg':
            used_ops.add('op_neg')
            return f'op_neg({args_code[0]})'
        if op == 'sign':
            used_ops.add('op_sign')
            return f'op_sign({args_code[0]})'
        if op == 'signed_log':
            used_ops.add('op_signed_log')
            return f'op_signed_log({args_code[0]})'
        if op == 'tanh':
            used_ops.add('op_tanh')
            return f'op_tanh({args_code[0]})'
        if op == 'signed_power':
            used_ops.add('op_signed_power')
            return f'op_signed_power({args_code[0]}, {args_code[1]})'
        if op == 'ts_returns':
            used_ops.add('ts_returns')
            return f'ts_returns({args_code[0]}, {args_code[1]}, log=True)'
        if op in ('ts_sma', 'ts_std', 'ts_min', 'ts_max', 'ts_argmax', 'ts_argmin', 'ts_decay_linear'):
            used_ops.add(op)
            return f'{op}({args_code[0]}, {args_code[1]}, min_periods=max(2, {args_code[1]} // 3))'
        if op == 'ts_ir':
            used_ops.add('ts_ir')
            return f'ts_ir({args_code[0]}, {args_code[1]}, min_periods=max(3, {args_code[1]} // 3))'
        if op == 'ts_resid':
            used_ops.add('ts_resid')
            return f'ts_resid({args_code[0]}, {args_code[1]}, {args_code[2]}, min_periods=max(5, {args_code[2]} // 3))'
        if op == 'cs_rank':
            used_ops.add('cs_rank')
            return f'cs_rank({args_code[0]}, center=True)'
        used_ops.add(op)
        return f'{op}({", ".join(args_code)})'

    result_expr_code = _collect_and_emit(node)

    # Feature preparation lines (strictly causal via FactorContext)
    needs_np = False
    feat_lines: list[str] = []
    for fname in used_features:
        if fname in ('open', 'high', 'low', 'close', 'settle'):
            feat_lines.append(f"        f_{fname} = ctx.panel_adjusted({fname!r})")
        elif fname == 'ret1':
            used_ops.add('ts_returns')
            feat_lines.append("        f_ret1 = ts_returns(ctx.panel_adjusted('close'), 1, log=True)")
        elif fname == 'intraday_ret':
            used_ops.add('op_safe_div')
            feat_lines.append("        _o = ctx.panel_adjusted('open')")
            feat_lines.append("        f_intraday_ret = op_safe_div(ctx.panel_adjusted('close') - _o, _o, clip=10.0)")
        elif fname == 'overnight_ret':
            needs_np = True
            used_ops.add('ts_returns')
            feat_lines.append("        _c_on = ctx.panel_adjusted('close')")
            feat_lines.append("        _o_on = ctx.panel_adjusted('open')")
            feat_lines.append("        _r1_on = ts_returns(_c_on, 1, log=True)")
            feat_lines.append("        _ok_on = np.isfinite(_c_on) & np.isfinite(_o_on) & (_c_on > 0.0) & (_o_on > 0.0)")
            feat_lines.append(
                "        with np.errstate(divide='ignore', invalid='ignore'):\n"
                "            _rin_on = np.where(_ok_on, np.log(np.where(_ok_on, _c_on / _o_on, 1.0)), np.nan)"
            )
            feat_lines.append(
                "        f_overnight_ret = np.where(np.isfinite(_r1_on) & np.isfinite(_rin_on), _r1_on - _rin_on, np.nan)"
            )
        elif fname == 'vwap_wedge':
            needs_np = True
            feat_lines.append("        _c_vw = ctx.panel_adjusted('close')")
            feat_lines.append("        _s_vw = ctx.panel_adjusted('settle')")
            feat_lines.append("        _ok_vw = np.isfinite(_c_vw) & np.isfinite(_s_vw) & (_c_vw > 0.0) & (_s_vw > 0.0)")
            feat_lines.append(
                "        with np.errstate(divide='ignore', invalid='ignore'):\n"
                "            f_vwap_wedge = np.where(_ok_vw, np.log(np.where(_ok_vw, _c_vw / _s_vw, 1.0)), np.nan)"
            )
        elif fname == 'hl_range':
            used_ops.add('op_safe_div')
            feat_lines.append(
                "        f_hl_range = op_safe_div("
                "ctx.panel_adjusted('high') - ctx.panel_adjusted('low'), "
                "ctx.panel_adjusted('close'), clip=10.0)"
            )
        elif fname == 'close_pos':
            used_ops.add('op_safe_div')
            feat_lines.append("        _lo = ctx.panel_adjusted('low')")
            feat_lines.append(
                "        f_close_pos = op_safe_div("
                "ctx.panel_adjusted('close') - _lo, ctx.panel_adjusted('high') - _lo, clip=2.0)"
            )
        elif fname == 'volume':
            needs_np = True
            feat_lines.append("        _vol = ctx.panel_weighted('volume')")
            feat_lines.append("        f_volume = np.where(np.isfinite(_vol) & (_vol > 0.0), _vol, np.nan)")
        elif fname == 'oi':
            needs_np = True
            feat_lines.append("        _oi = ctx.panel_weighted('oi')")
            feat_lines.append("        f_oi = np.where(np.isfinite(_oi) & (_oi > 0.0), _oi, np.nan)")
        elif fname == 'vol_chg':
            needs_np = True
            used_ops.add('ts_returns')
            feat_lines.append("        _vol_c = ctx.panel_weighted('volume')")
            feat_lines.append(
                "        f_vol_chg = ts_returns(np.where(np.isfinite(_vol_c) & (_vol_c > 0.0), _vol_c, np.nan), 1, log=True)"
            )
        elif fname == 'oi_chg':
            needs_np = True
            used_ops.add('ts_returns')
            feat_lines.append("        _oi_c = ctx.panel_weighted('oi')")
            feat_lines.append(
                "        f_oi_chg = ts_returns(np.where(np.isfinite(_oi_c) & (_oi_c > 0.0), _oi_c, np.nan), 1, log=True)"
            )
        elif fname == 'vol_oi_ratio':
            needs_np = True
            used_ops.add('op_safe_div')
            feat_lines.append("        _v_r = ctx.panel_weighted('volume')")
            feat_lines.append("        _o_r = ctx.panel_weighted('oi')")
            feat_lines.append(
                "        f_vol_oi_ratio = op_safe_div("
                "np.where(np.isfinite(_v_r) & (_v_r > 0.0), _v_r, np.nan), "
                "np.where(np.isfinite(_o_r) & (_o_r > 0.0), _o_r, np.nan), clip=1e4)"
            )
        elif fname == 'amihud':
            needs_np = True
            used_ops.update({'op_abs', 'op_safe_div', 'ts_returns', 'ts_sma'})
            feat_lines.append("        _v_am = ctx.panel_weighted('volume')")
            feat_lines.append("        _vp_am = np.where(np.isfinite(_v_am) & (_v_am > 0.0), _v_am, np.nan)")
            feat_lines.append("        _rv_am = op_safe_div(_vp_am, ts_sma(_vp_am, 20, min_periods=7), clip=1e4)")
            feat_lines.append(
                "        f_amihud = op_safe_div(op_abs(ts_returns(ctx.panel_adjusted('close'), 1, log=True)), _rv_am, clip=1e3)"
            )
        elif fname == 'carry':
            feat_lines.append("        f_carry = ctx.panel_carry()")
        elif fname == 'basis_ret':
            feat_lines.append("        f_basis_ret = ctx.panel_basis_returns()")
        elif fname == 'far_ret':
            needs_np = True
            used_ops.add('ts_returns')
            feat_lines.append("        _r1_fr = ts_returns(ctx.panel_adjusted('close'), 1, log=True)")
            feat_lines.append("        _br_fr = ctx.panel_basis_returns()")
            feat_lines.append(
                "        f_far_ret = np.where(np.isfinite(_r1_fr) & np.isfinite(_br_fr), _r1_fr - _br_fr, np.nan)"
            )

    doc_lines = [f'{display_label} (mined formulaic CTA factor).', '', f'Expression: ``{expr_str}``']
    if description.strip():
        doc_lines.append(description.strip())
    doc_lines.append(f'Summary (ZH): {zh_note}')
    doc_lines.append(f'Summary (EN): {en_note}')
    raw_doc = '\n'.join(doc_lines)
    safe_doc = raw_doc.replace('\\', '\\\\').replace('"""', '\\"\\"\\"')
    if safe_doc.endswith('"'):
        safe_doc += ' '

    lines: list[str] = [f'"""{safe_doc}\n"""', '', 'from __future__ import annotations', '']
    if needs_np:
        lines.append('import numpy as np')
        lines.append('')
    if used_ops:
        ops_sorted = sorted(used_ops)
        if len(ops_sorted) <= 3:
            lines.append(f'from core.factor_ops import {", ".join(ops_sorted)}')
        else:
            lines.append('from core.factor_ops import (')
            for op_sym in ops_sorted:
                lines.append(f'    {op_sym},')
            lines.append(')')
    base_imports = 'Factor, Int' if win_params else 'Factor'
    lines.append(f'from .base import {base_imports}')
    lines.append('')
    lines.append('')
    lines.append(f'class {cls_name}(Factor):')
    lines.append(f'    label = {display_label!r}')
    lines.append(f'    category = {category!r}')
    lines.append(f'    mode = {mode!r}')
    lines.append(f'    direction = {int(direction)}')
    if win_params:
        lines.append('    params = {')
        for pname, default_val, _lo, _hi in win_params:
            lines.append(f'        {pname!r}: {default_val},')
        lines.append('    }')
        lines.append('    space = {')
        for pname, _default_val, lo, hi in win_params:
            lines.append(f'        {pname!r}: Int({lo}, {hi}),')
        lines.append('    }')
    else:
        lines.append('    params = {}')
        lines.append('    space = {}')
    lines.append('')
    lines.append('    def compute(self, ctx):')
    lines.extend(feat_lines)
    lines.append(f'        return {result_expr_code}')
    lines.append('')

    filename = f'factors/{clean_key}.py'
    code = '\n'.join(lines)
    compile(code, filename, 'exec')

    return {
        'key': clean_key,
        'class_name': cls_name,
        'filename': filename,
        'expr': expr_str,
        'params': {p[0]: p[1] for p in win_params},
        'code': code,
    }


def mining_metadata() -> dict[str, Any]:
    """Return typed feature/operator/preset metadata for CLI and WebUI forms."""
    return {
        'feature_groups': [
            {
                **grp,
                'features': [
                    {
                        'name': f.name,
                        'label_zh': f.label_zh,
                        'label_en': f.label_en,
                        'desc_zh': f.desc_zh,
                        'desc_en': f.desc_en,
                    }
                    for f in FEATURES.values()
                    if f.group == grp['key']
                ],
            }
            for grp in FEATURE_GROUPS
        ],
        'op_groups': [
            {
                **grp,
                'ops': [
                    {
                        'name': op.name,
                        'label_zh': op.label_zh,
                        'label_en': op.label_en,
                        'signature': op.signature,
                        'arg_types': list(op.arg_types),
                        'min_window': op.min_window,
                        'max_window': op.max_window,
                        'cs_only': op.cs_only,
                        'infix': op.infix,
                    }
                    for op in OPERATORS.values()
                    if op.group == grp['key']
                ],
            }
            for grp in OP_GROUPS
        ],
        'default_windows': list(DEFAULT_WINDOWS),
        'window_presets': {k: list(v) for k, v in WINDOW_PRESETS.items()},
        'protected_keys': sorted(PROTECTED_FACTOR_KEYS),
    }
