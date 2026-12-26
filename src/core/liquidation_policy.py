"""Shared liquidation policy; symbol overrides take precedence over chat settings."""


def is_fx_symbol(symbol: str) -> bool:
    return any(ccy in symbol.upper() for ccy in ('EUR', 'JPY', 'GBP'))


def fixed_liquidation_threshold(symbol: str) -> float | None:
    """Return a strict symbol-specific boundary, or None for the generic policy."""
    if is_fx_symbol(symbol):
        return 1.0
    if 'XAU' in symbol.upper():
        return 2.0
    return None


def liquidation_threshold(symbol: str, default: float) -> float:
    fixed = fixed_liquidation_threshold(symbol)
    return fixed if fixed is not None else default


def liquidation_breached(symbol: str, distance: float, default: float) -> bool:
    fixed = fixed_liquidation_threshold(symbol)
    if fixed is not None:
        return distance < fixed
    return distance <= default
