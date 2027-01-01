from scripts import delta_portfolio_to_funding_sheet as exporter


def test_rh_7094_has_unique_destination() -> None:
    assert exporter.EXCHANGE_TO_HEADER['lighter-rh:lighter-rh-7094'] == 'Lighter-RH-7094'
    assert len(set(exporter.EXCHANGE_TO_HEADER.values())) == len(exporter.EXCHANGE_TO_HEADER)


def test_extended_422007_has_dedicated_destination() -> None:
    assert exporter.EXCHANGE_TO_HEADER['extended:extended-422007'] == 'Extended-422007'
    assert exporter.EXCHANGE_TO_HEADER['extended:extended-44c3'] == 'Extended'
    assert len(set(exporter.EXCHANGE_TO_HEADER.values())) == len(exporter.EXCHANGE_TO_HEADER)


def test_3b32_public_accounts_have_separate_destinations() -> None:
    assert exporter.EXCHANGE_TO_HEADER['hyperliquid:hl-3b32'] == 'HL-3b32'
    assert exporter.EXCHANGE_TO_HEADER['lighter:lighter-3b32'] == 'Lighter-3b32'
    assert exporter.EXCHANGE_TO_HEADER['lighter-rh:lighter-rh-3b32'] == 'Lighter-RH-3b32'
    assert len(set(exporter.EXCHANGE_TO_HEADER.values())) == len(exporter.EXCHANGE_TO_HEADER)


def test_new_perps_accounts_map_to_existing_dedicated_columns() -> None:
    assert exporter.EXCHANGE_TO_HEADER['qfex:main'] == 'QFEX'
    assert 'qfex:main' not in exporter.IGNORED_EXCHANGES
    assert exporter.EXCHANGE_TO_HEADER['backpack:monitor'] == 'Backpack'
    assert exporter.EXCHANGE_TO_HEADER['polymarket:main'] == 'Polymarket'
    assert len(set(exporter.EXCHANGE_TO_HEADER.values())) == len(exporter.EXCHANGE_TO_HEADER)
    assert 'backpack:monitor' not in exporter.IGNORED_EXCHANGES
    assert 'polymarket:main' not in exporter.IGNORED_EXCHANGES


def test_var_3c3b_reuses_the_former_kucoin_sheet_column() -> None:
    assert exporter.EXCHANGE_TO_HEADER["variational:var-3c3b"] == "Var-3c3b"
    assert "kucoin:kucoin-1" not in exporter.EXCHANGE_TO_HEADER


def test_new_ondo_profile_has_its_own_destination_without_replacing_existing_accounts() -> None:
    assert exporter.EXCHANGE_TO_HEADER['ondo:ondo-3b32'] == 'Ondo-3b32'
    assert 'ondo:ondo-3b32' not in exporter.IGNORED_EXCHANGES
    assert exporter.EXCHANGE_TO_HEADER['ondo:ondo-72e6'] == 'Ondo-72e6'
    assert 'ondo:ondo-4119' not in exporter.EXCHANGE_TO_HEADER
    assert 'Ondo-4119' not in exporter.EXCHANGE_TO_HEADER.values()
    assert exporter.EXCHANGE_TO_HEADER['ondo:ondo-3c3b'] == 'Ondo'
    assert exporter.EXCHANGE_TO_HEADER['ondo:ondo-44c3'] == 'Ondo-44c3'
    assert 'ondo:ondo-72e6' not in exporter.IGNORED_EXCHANGES
    destinations = list(exporter.EXCHANGE_TO_HEADER.values())
    assert len(destinations) == len(set(destinations))
