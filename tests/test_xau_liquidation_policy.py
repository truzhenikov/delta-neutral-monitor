import pytest

from src.core.risk import RiskEngine
from src.services.alerting import AlertingService
from tests.test_alert_subscriptions import build_status


@pytest.mark.parametrize('symbol', ['XAU', 'XAUUSD', 'xauusdt', 'xyz:XAU', 'XAU-USD.P'])
@pytest.mark.parametrize('side', ['long', 'short'])
@pytest.mark.parametrize(('distance', 'expected'), [
    (-0.1, True), (0, True), (1.99, True), (2, False), (2.01, False), (3.82, False), (12, False),
])
def test_xau_policy_across_backend_normal_urgent_and_cached_warnings(symbol, side, distance, expected):
    status = build_status()
    position = status.accounts[0].positions[0]
    position.symbol = symbol
    position.side = side
    position.mark_price = 100
    position.liquidation_price = 100 - distance if side == 'long' else 100 + distance
    status.risk.net_delta_usd = 0
    status.risk.min_liq_distance_pct = distance
    status.risk.warnings = [
        f'Min liquidation distance {distance:.2f}% <= threshold 12.00% for extended {symbol} ({side})',
    ]
    engine = RiskEngine(max_margin_ratio=1, min_liq_distance_pct=12, max_abs_net_delta_usd=1e12)
    warnings = [w for w in engine.evaluate(status.accounts).warnings if 'Min liquidation distance' in w]
    assert bool(warnings) is expected
    assert all('threshold 2.00%' in w for w in warnings)
    # Both the default ordinary path and a chat override of 12 must obey XAU policy.
    for threshold in (None, 12):
        ordinary = AlertingService(0).collect_pending_alerts_for_liq_threshold(status, threshold)
        liquidation = [a.text for a in ordinary if 'Min liquidation distance' in a.text]
        assert bool(liquidation) is expected
        assert all('threshold 2.00%' in text for text in liquidation)
    for threshold in (4, 12):
        urgent = AlertingService(0).collect_pending_urgent_alerts(
            status, min_liq_distance_pct=threshold, max_abs_net_delta_usd=500,
        )
        assert bool(urgent) is expected
        assert all('below 2.00%' in a.text for a in urgent)
    # Cached old warnings without any positions must not resurrect the 12% rule.
    status.accounts = []
    for threshold in (None, 12):
        fallback = AlertingService(0).collect_pending_alerts_for_liq_threshold(status, threshold)
        liquidation = [a.text for a in fallback if 'Min liquidation distance' in a.text]
        assert bool(liquidation) is expected
        assert all('threshold 2.00%' in text for text in liquidation)


def test_cached_xau_warning_uses_its_own_distance_not_portfolio_minimum():
    status = build_status()
    status.accounts = []
    status.risk.min_liq_distance_pct = 0.1
    status.risk.warnings = [
        'Min liquidation distance 2.01% <= threshold 12.00% for extended XAU (short)',
        'Min liquidation distance 1.99% <= threshold 12.00% for ondo xauusd (long)',
    ]
    alerts = AlertingService(0).collect_pending_alerts_for_liq_threshold(status, 12)
    liquidation = [a.text for a in alerts if 'Min liquidation distance' in a.text]
    assert len(liquidation) == 1
    assert 'ondo xauusd' in liquidation[0]
    assert 'threshold 2.00%' in liquidation[0]
