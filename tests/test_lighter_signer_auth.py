"""Read-auth capability tests: fake SDK exposes no transaction methods."""
import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.services.credential_store import CredentialStore
from src.services import lighter_funding

BASE = 'https://mainnet.zklighter.elliot.ai'
NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)
SECRET = '12' * 32
TOKEN = f'{int(NOW.timestamp()) + 300}:123:6:' + 'ab' * 64


def config(tmp_path, **changes):
    path = tmp_path / 'signer.json'
    data = dict(base_url=BASE, account_index=123, api_key_index=6, private_key=SECRET)
    data.update(changes)
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return dict(account_index='123', history_auth_mode='sdk_signer',
                history_signer_file=str(path), history_api_key_index='6')


def provider():
    from src.services.lighter_history_auth import create_history_auth_token
    return create_history_auth_token


@pytest.mark.parametrize('size', [32, 40])
def test_sdk_checks_native_binding_and_signs_short_lived_auth_only(tmp_path, monkeypatch, size):
    creds = config(tmp_path, private_key='12' * size)
    calls = []

    class SDK:
        def __init__(self, **kwargs):
            calls.append(('init', kwargs))

        def check_client(self):
            calls.append(('check',))

        def create_auth_token_with_expiry(self, **kwargs):
            calls.append(('auth', kwargs))
            return TOKEN, None

        async def close(self):
            calls.append(('close',))

    import sys
    monkeypatch.setitem(sys.modules, 'lighter', SimpleNamespace(SignerClient=SDK))
    assert asyncio.run(provider()(creds, BASE, now=NOW)) == TOKEN
    assert [c[0] for c in calls] == ['init', 'check', 'auth', 'close']
    assert calls[0][1] == dict(url=BASE, account_index=123, api_private_keys={6: '12' * size}, chain_id=304)
    assert calls[2][1] == dict(deadline=300, timestamp=int(NOW.timestamp()), api_key_index=6)


@pytest.mark.parametrize('changes', [dict(account_index=124), dict(base_url=BASE+'/evil'),
    dict(api_key_index=7), dict(api_key_index=True), dict(private_key='bad'),
    dict(extra='not allowed')])
def test_file_binding_and_allowlist_fail_before_sdk(tmp_path, changes):
    creds = config(tmp_path, **changes)
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(provider()(creds, BASE, now=NOW))


def test_file_permissions_fail_closed(tmp_path):
    creds = config(tmp_path)
    from pathlib import Path
    Path(creds['history_signer_file']).chmod(0o644)
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(provider()(creds, BASE, now=NOW))


@pytest.mark.parametrize('phase', ['init', 'check', 'auth', 'close'])
def test_sdk_errors_never_expose_private_key_or_token(tmp_path, monkeypatch, phase):
    creds = config(tmp_path)
    calls = []

    class SDK:
        def __init__(self, **kwargs):
            calls.append('init')
            if phase == 'init':
                raise RuntimeError(SECRET)

        def check_client(self):
            calls.append('check')
            return SECRET if phase == 'check' else None

        def create_auth_token_with_expiry(self, **kwargs):
            calls.append('auth')
            return TOKEN, SECRET if phase == 'auth' else None

        async def close(self):
            calls.append('close')
            if phase == 'close':
                raise RuntimeError(TOKEN)

    import sys
    monkeypatch.setitem(sys.modules, 'lighter', SimpleNamespace(SignerClient=SDK))
    with pytest.raises(lighter_funding.LighterCredentialError) as error:
        asyncio.run(provider()(creds, BASE, now=NOW))
    assert SECRET not in str(error.value) and TOKEN not in str(error.value)
    if phase == 'check':
        assert 'auth' not in calls


def test_optional_fields_reload_mask_and_unrelated_mutation(tmp_path):
    creds = config(tmp_path)
    store = CredentialStore(tmp_path/'store.json')
    store.set_exchange_credentials('lighter:main', creds)
    reloaded = CredentialStore(store.storage_path)
    assert reloaded.get_exchange_credentials('lighter:main') == creds
    assert creds['history_signer_file'] not in str(reloaded.list_exchange_statuses())
    reloaded.set_exchange_enabled('lighter-rh:other', False)
    assert CredentialStore(store.storage_path).get_exchange_credentials('lighter:main') == creds


def test_signer_integration_only_get_and_readonly_token_takes_priority(tmp_path, monkeypatch):
    creds = config(tmp_path)
    signer = AsyncMock(return_value=TOKEN)
    monkeypatch.setattr(lighter_funding, 'create_history_auth_token', signer, raising=False)
    store = SimpleNamespace(get_exchange_credentials=lambda _: creds)
    request = AsyncMock(return_value=dict(code=200, position_fundings=[]))
    start = datetime(2026, 12, 22, tzinfo=timezone.utc)
    assert asyncio.run(lighter_funding.fetch_lighter_funding(store, ['lighter:main'], start, NOW, request, BASE, now=NOW)) == {}
    assert request.call_args.args[0] == 'GET'
    assert request.call_args.kwargs['headers'] == {'Authorization': TOKEN}
    creds['read_only_token'] = 'ro:123:single:2100000000:abcd'
    signer.reset_mock()
    asyncio.run(lighter_funding.fetch_lighter_funding(store, ['lighter:main'], start, NOW, request, BASE, now=NOW))
    signer.assert_not_called()
    assert request.call_args.kwargs['headers']['Authorization'] == creds['read_only_token']


def test_transport_error_cannot_echo_token(tmp_path, monkeypatch):
    creds = config(tmp_path)
    monkeypatch.setattr(lighter_funding, 'create_history_auth_token', AsyncMock(return_value=TOKEN), raising=False)
    store = SimpleNamespace(get_exchange_credentials=lambda _: creds)
    request = AsyncMock(side_effect=RuntimeError(TOKEN))
    with pytest.raises(ValueError) as error:
        asyncio.run(lighter_funding.fetch_lighter_funding(store, ['lighter:main'], datetime(2026, 12, 22, tzinfo=timezone.utc), NOW, request, BASE, now=NOW))
    assert TOKEN not in str(error.value)
    assert request.await_count == 1


@pytest.mark.parametrize('bad_token', ['not-a-token', '999:123:6:' + 'ab'*64,
    f'{int(NOW.timestamp())+300}:124:6:' + 'ab'*64,
    f'{int(NOW.timestamp())+300}:123:7:' + 'ab'*64, TOKEN+'\n'])
def test_generated_token_binding_is_checked(tmp_path, monkeypatch, bad_token):
    creds = config(tmp_path)

    class SDK:
        def __init__(self, **kwargs):
            pass

        def check_client(self):
            return None

        def create_auth_token_with_expiry(self, **kwargs):
            return bad_token, None

        async def close(self):
            pass

    import sys
    monkeypatch.setitem(sys.modules, 'lighter', SimpleNamespace(SignerClient=SDK))
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(provider()(creds, BASE, now=NOW))


def test_file_reload_and_symlink_rejected(tmp_path):
    from pathlib import Path
    from src.services.lighter_history_auth import load_signer_credentials
    creds = config(tmp_path)
    assert load_signer_credentials(creds, BASE)['api_key_index'] == 6
    path = Path(creds['history_signer_file'])
    data = json.loads(path.read_text())
    data['api_key_index'] = 7
    path.write_text(json.dumps(data))
    with pytest.raises(lighter_funding.LighterCredentialError):
        load_signer_credentials(creds, BASE)
    link = tmp_path / 'link.json'
    link.symlink_to(path)
    creds['history_signer_file'] = str(link)
    with pytest.raises(lighter_funding.LighterCredentialError):
        load_signer_credentials(creds, BASE)


@pytest.mark.parametrize('key', [0, 3, 157, 255])
def test_rh_reserved_slots_rejected(tmp_path, key):
    creds = config(tmp_path, base_url='https://api.rh.lighter.xyz', api_key_index=key, private_key='12'*40)
    creds['history_api_key_index'] = str(key)
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(provider()(creds, 'https://api.rh.lighter.xyz', now=NOW))


def test_rh_rejects_ecdsa_before_sdk(tmp_path):
    creds = config(tmp_path, base_url='https://api.rh.lighter.xyz')
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(provider()(creds, 'https://api.rh.lighter.xyz', now=NOW))


def test_all_profiles_preflight_before_any_sdk_or_get(tmp_path, monkeypatch):
    creds = config(tmp_path)
    bad = dict(creds, history_api_key_index='7')
    signer = AsyncMock()
    monkeypatch.setattr(lighter_funding, 'create_history_auth_token', signer)
    store = SimpleNamespace(get_exchange_credentials=lambda ref: creds if ref == 'lighter:one' else bad)
    request = AsyncMock()
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(lighter_funding.fetch_lighter_funding(store, ['lighter:one', 'lighter:two'],
            datetime(2026, 12, 22, tzinfo=timezone.utc), NOW, request, BASE, now=NOW))
    signer.assert_not_called()
    request.assert_not_called()


def test_invalid_saved_ro_token_does_not_fall_back_to_signer(tmp_path, monkeypatch):
    creds = dict(config(tmp_path), read_only_token='expired-or-malformed')
    signer = AsyncMock()
    monkeypatch.setattr(lighter_funding, 'create_history_auth_token', signer)
    store = SimpleNamespace(get_exchange_credentials=lambda _: creds)
    request = AsyncMock()
    with pytest.raises(lighter_funding.LighterCredentialError):
        asyncio.run(lighter_funding.fetch_lighter_funding(store, ['lighter:one'],
            datetime(2026, 12, 22, tzinfo=timezone.utc), NOW, request, BASE, now=NOW))
    signer.assert_not_called()
    request.assert_not_called()

