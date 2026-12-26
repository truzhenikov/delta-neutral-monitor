import pytest

from src.services.alerting import AlertingService
from tests.test_alert_subscriptions import build_status


@pytest.mark.parametrize('symbol', ['USDJPY-USD.P', 'EURUSD', 'GBP/USD', 'EURJPY', 'gbpusdt', 'xyz:EURUSD'])
@pytest.mark.parametrize(('distance', 'expected'), [(3.82, False), (1.01, False), (1.0, False), (0.99, True), (-0.1, True)])
@pytest.mark.parametrize('side', ['long', 'short'])
def test_fx_critical_threshold(symbol, distance, expected, side):
    status = build_status()
    status.risk.net_delta_usd = 0
    pos = status.accounts[0].positions[0]
    pos.symbol = symbol
    pos.side = side
    pos.mark_price = 100
    pos.liquidation_price = 100 - distance if side == 'long' else 100 + distance
    alerts = AlertingService(0).collect_pending_urgent_alerts(
        status, min_liq_distance_pct=4, max_abs_net_delta_usd=500,
    )
    assert bool(alerts) is expected
    if expected:
        assert 'below 1.00%' in alerts[0].text


@pytest.mark.parametrize('symbol', ['XAU', 'XAG', 'BTCUSD', 'VAR'])
def test_non_fx_critical_threshold_unchanged(symbol):
    status = build_status()
    status.risk.net_delta_usd = 0
    pos = status.accounts[0].positions[0]
    pos.symbol = symbol
    pos.mark_price = 100
    pos.side = 'long'
    pos.liquidation_price = 96.18
    alerts = AlertingService(0).collect_pending_urgent_alerts(
        status, min_liq_distance_pct=4, max_abs_net_delta_usd=500,
    )
    assert len(alerts) == 1
    assert 'below 4.00%' in alerts[0].text


@pytest.mark.parametrize('symbol', ['USDJPY-USD.P', 'EURUSD', 'GBP/USD', 'gbpjpy'])
@pytest.mark.parametrize(('distance', 'expected'), [(3.83, False), (1.0, False), (0.99, True), (-0.1, True)])
@pytest.mark.parametrize('side', ['long', 'short'])
def test_normal_fx_alerts_and_backend_risk(symbol, distance, expected, side):
    from src.core.risk import RiskEngine

    status = build_status()
    position = status.accounts[0].positions[0]
    position.symbol = symbol
    position.side = side
    position.mark_price = 100
    position.liquidation_price = 100 - distance if side == 'long' else 100 + distance
    # Keep an obsolete backend warning to exercise the cached-warning fallback.
    status.risk.warnings = [f'Min liquidation distance {distance:.2f}% <= threshold 12.00% for ondo:ondo-3b32 {symbol} ({side})']
    status.risk.min_liq_distance_pct = distance
    alerts = AlertingService(0).collect_pending_alerts(status)
    liq_alerts = [x for x in alerts if 'Min liquidation distance' in x.text]
    assert bool(liq_alerts) is expected
    if expected:
        assert 'threshold 1.00%' in liq_alerts[0].text
    engine = RiskEngine(max_margin_ratio=1, min_liq_distance_pct=12, max_abs_net_delta_usd=1e12)
    risk = engine.evaluate(status.accounts)
    warnings = [x for x in risk.warnings if 'Min liquidation distance' in x]
    assert bool(warnings) is expected
    if expected:
        assert 'threshold 1.00%' in warnings[0]
    # An absent position must not re-enable an obsolete FX warning either.
    status.accounts = []
    fallback = [x for x in AlertingService(0).collect_pending_alerts(status)
                if 'Min liquidation distance' in x.text]
    assert bool(fallback) is expected
    if expected:
        assert 'threshold 1.00%' in fallback[0].text


def test_normal_non_fx_threshold_stays_twelve_percent():
    status = build_status()
    pos = status.accounts[0].positions[0]
    pos.symbol = 'XAU'
    pos.side = 'long'
    pos.mark_price = 100
    pos.liquidation_price = 96.17
    alerts = AlertingService(0).collect_pending_alerts(status)
    assert any('threshold 12.00%' in x.text and 'XAU' in x.text for x in alerts)
