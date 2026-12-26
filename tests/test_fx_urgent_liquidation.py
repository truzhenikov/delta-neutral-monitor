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
