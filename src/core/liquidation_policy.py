"""Shared liquidation notification policy; FX overrides venue/chat thresholds."""


def is_fx_symbol(symbol: str) -> bool:
    return any(ccy in symbol.upper() for ccy in ('EUR', 'JPY', 'GBP'))


def liquidation_threshold(symbol: str, default: float) -> float:
    return 1.0 if is_fx_symbol(symbol) else default


def liquidation_breached(symbol: str, distance: float, default: float) -> bool:
    if is_fx_symbol(symbol):
        return distance < 1.0
    return distance <= default
