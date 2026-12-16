"""Roll calendar: main-month driven contract selection and roll dates."""

import pandas as pd
import pytest

from datafeed.products import roll_rule
from datafeed.roll_calendar import build_date_contract_map, roll_date, target_expiry


def _hardcoded_target(dt):
    """The calendar this module used before main_months came from the registry."""
    ts = pd.Timestamp(dt)
    year, month = ts.year, ts.month
    if month == 12:
        return year + 1, 5
    if month in (1, 2, 3):
        return year, 5
    if month in (4, 5, 6, 7):
        return year, 9
    return year + 1, 1


def test_default_rule_reproduces_the_old_hardcoded_calendar():
    for dt in pd.date_range('2014-01-01', '2030-12-31', freq='D'):
        assert target_expiry(dt) == _hardcoded_target(dt), dt


@pytest.mark.parametrize('dt, expected', [
    ('2025-03-31', (2025, 5)),    # last day on the 05 contract
    ('2025-04-01', (2025, 9)),    # rolled out of 05 on April 1st
    ('2025-07-31', (2025, 9)),
    ('2025-08-01', (2026, 1)),
    ('2025-11-30', (2026, 1)),
    ('2025-12-01', (2026, 5)),
])
def test_roll_happens_on_the_first_day_of_the_month_before_delivery(dt, expected):
    assert target_expiry(dt) == expected


def test_roll_date_is_the_month_start_one_month_before_delivery():
    assert roll_date((2025, 5)) == pd.Timestamp('2025-04-01')
    assert roll_date((2026, 1)) == pd.Timestamp('2025-12-01')
    assert roll_date((2025, 5), lead_months=2) == pd.Timestamp('2025-03-01')


@pytest.mark.parametrize('dt, expected', [
    ('2025-01-31', (2025, 3)),
    ('2025-02-01', (2025, 7)),    # 03 dropped on Feb 1st
    ('2025-09-30', (2025, 11)),
    ('2025-10-01', (2026, 3)),
])
def test_other_main_months_roll_on_their_own_schedule(dt, expected):
    assert target_expiry(dt, (3, 7, 11)) == expected


def test_single_main_month_product_rolls_once_a_year():
    assert target_expiry('2025-08-31', (10,)) == (2025, 10)
    assert target_expiry('2025-09-01', (10,)) == (2026, 10)


def test_lead_longer_than_a_year_still_finds_the_nearest_contract():
    # 15-month lead: the 05 contract is left in February of the prior year
    assert target_expiry('2025-01-31', (1, 5, 9), 15) == (2026, 5)
    assert target_expiry('2025-02-01', (1, 5, 9), 15) == (2026, 9)


@pytest.mark.parametrize('months', [(), (0, 5), (5, 13)])
def test_invalid_main_months_are_rejected(months):
    with pytest.raises(ValueError):
        target_expiry('2025-04-01', months)


def _contracts(codes, dates):
    return pd.DataFrame(
        [{'date': d, 'contract': c} for d in dates for c in codes]
    )


def test_build_map_follows_the_products_main_months():
    dates = pd.date_range('2025-03-28', '2025-04-03', freq='D')
    raw = _contracts(['SA2505', 'SA2509', 'SA2507'], dates)

    default = build_date_contract_map(dates, raw, **roll_rule('SA'))
    assert default[pd.Timestamp('2025-03-31')] == 'SA2505'
    assert default[pd.Timestamp('2025-04-01')] == 'SA2509'

    # a product registered on 05/07 would hold 05 to the same date but roll to 07
    alt = build_date_contract_map(dates, raw, main_months=(5, 7))
    assert alt[pd.Timestamp('2025-03-31')] == 'SA2505'
    assert alt[pd.Timestamp('2025-04-01')] == 'SA2507'


def test_large_lead_months_beyond_two_years_still_finds_target():
    assert target_expiry('2025-01-15', (1, 5, 9), lead_months=24) == (2027, 5)
    assert target_expiry('2025-01-15', (1, 5, 9), lead_months=36) == (2028, 5)


def test_build_map_falls_back_to_next_nearest_main_contract():
    """When the target main contract has no print on a date, fall back to the
    next nearest available main-month contract, ignoring non-main months and
    earlier already-rolled contracts."""
    dates = pd.to_datetime(['2025-02-10'])
    # target for 2025-02-10 with (1, 5, 9) lead=1 is (2025, 5), which is missing.
    # SA2501 is past its roll date, SA2507 is non-main, SA2509 & SA2601 are later main months.
    raw = _contracts(['SA2501', 'SA2503', 'SA2507', 'SA2601', 'SA2509'], dates)
    mapping = build_date_contract_map(dates, raw, main_months=(1, 5, 9), lead_months=1)
    assert mapping[pd.Timestamp('2025-02-10')] == 'SA2509'


def test_build_map_falls_back_across_multiple_missing_months_after_listing():
    """New products often list their first contract several months ahead
    (e.g. BZ listed 2025-07-08 with BZ2603 as its earliest contract)."""
    dates = pd.to_datetime(['2025-07-08', '2025-12-31'])
    raw = _contracts(['BZ2603', 'BZ2604', 'BZ2605'], dates)
    mapping = build_date_contract_map(
        dates, raw, main_months=tuple(range(1, 13)), lead_months=1,
    )
    assert mapping[pd.Timestamp('2025-07-08')] == 'BZ2603'
    assert mapping[pd.Timestamp('2025-12-31')] == 'BZ2603'


def test_build_map_never_falls_back_to_expired_or_past_roll_contract():
    """If neither the target nor any later main contract prints, stay unmapped
    rather than rolling backward into a contract past its roll date."""
    dates = pd.to_datetime(['2025-04-02'])
    # target for 2025-04-02 with (1, 5, 9) is (2025, 9); SA2505 already passed its roll date.
    raw = _contracts(['SA2505', 'SA2507'], dates)
    mapping = build_date_contract_map(dates, raw, main_months=(1, 5, 9), lead_months=1)
    assert pd.Timestamp('2025-04-02') not in mapping


def test_build_oi_contract_map_is_causal_monotonic_and_honors_calendar_deadline():
    from datafeed.roll_calendar import build_oi_contract_map

    # 6 sessions in March 2025 (before April 1 calendar deadline for SA2505).
    dates = pd.to_datetime([
        '2025-03-10', '2025-03-11', '2025-03-12', '2025-03-13', '2025-03-14', '2025-03-17',
    ])
    rows = []
    # SA2505 starts dominant; SA2509 overtakes OI on Mar 11 and Mar 12 (2 confirm days),
    # so the causal switch takes effect on Mar 13 (NOT Mar 11 or Mar 12!).
    # On Mar 14 SA2505 temporarily regains higher OI, but monotonic forward-only must NOT roll back.
    oi_table = [
        (5000, 1000, 100),   # Mar 10: SA2505 leads
        (3000, 4000, 100),   # Mar 11: SA2509 overtakes (confirm 1/2)
        (2500, 4500, 100),   # Mar 12: SA2509 overtakes (confirm 2/2 -> schedules next session)
        (2000, 5000, 100),   # Mar 13: switches to SA2509
        (6000, 5000, 100),   # Mar 14: SA2505 rebounds -> must stay on SA2509
        (1000, 5500, 100),   # Mar 17: still SA2509
    ]
    for dt, (oi05, oi09, vol) in zip(dates, oi_table):
        rows.append({'date': dt, 'contract': 'SA2505', 'oi': oi05, 'volume': vol})
        rows.append({'date': dt, 'contract': 'SA2509', 'oi': oi09, 'volume': vol})
    raw = pd.DataFrame(rows)

    mapping, pending = build_oi_contract_map(
        dates, raw, main_months=(1, 5, 9), lead_months=1, confirm_days=2, return_pending=True,
    )
    assert mapping[pd.Timestamp('2025-03-10')] == 'SA2505'
    assert mapping[pd.Timestamp('2025-03-11')] == 'SA2505'
    assert mapping[pd.Timestamp('2025-03-12')] == 'SA2505'  # strictly causal: still SA2505 on day 2
    assert mapping[pd.Timestamp('2025-03-13')] == 'SA2509'  # switches on next open
    assert mapping[pd.Timestamp('2025-03-14')] == 'SA2509'  # monotonic: never rolls back
    assert pending is None

    # Truncated right after confirm day 2 (Mar 12): returns pending_roll for alert notices!
    trunc_dates = dates[:3]
    _, pending_trunc = build_oi_contract_map(
        trunc_dates, raw[raw['date'] <= pd.Timestamp('2025-03-12')],
        main_months=(1, 5, 9), lead_months=1, confirm_days=2, return_pending=True,
    )
    assert pending_trunc == {'from_contract': 'SA2505', 'to_contract': 'SA2509'}

    # Hard calendar deadline: even if SA2505 still has higher OI on April 1, rolls to SA2509.
    deadline_dates = pd.to_datetime(['2025-03-31', '2025-04-01'])
    dl_raw = pd.DataFrame([
        {'date': deadline_dates[0], 'contract': 'SA2505', 'oi': 9000, 'volume': 500},
        {'date': deadline_dates[0], 'contract': 'SA2509', 'oi': 1000, 'volume': 500},
        {'date': deadline_dates[1], 'contract': 'SA2505', 'oi': 9000, 'volume': 500},
        {'date': deadline_dates[1], 'contract': 'SA2509', 'oi': 1000, 'volume': 500},
    ])
    dl_map = build_oi_contract_map(deadline_dates, dl_raw, main_months=(1, 5, 9), lead_months=1)
    assert dl_map[pd.Timestamp('2025-03-31')] == 'SA2505'
    assert dl_map[pd.Timestamp('2025-04-01')] == 'SA2509'



