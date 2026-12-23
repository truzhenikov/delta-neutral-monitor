"""Optional official-SDK auth for GET-only history; never register/rotate keys.

The API key is trading-capable; this adapter is not a venue-enforced read-only
credential. Prefer a saved ro token. Auth tokens live only in memory for 5 min.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import threading
from datetime import datetime
from typing import Any

CHAINS = {'https://mainnet.zklighter.elliot.ai': 304, 'https://api.rh.lighter.xyz': 466324}
_FILE_FIELDS = {'base_url', 'account_index', 'api_key_index', 'private_key', 'public_key', 'purpose'}
# Native signer clients are process-global, indexed by account/key. Serialize
# creation/check/sign as one operation so concurrent profiles cannot replace one.
_SIGNER_LOCK = threading.Lock()


class LighterCredentialError(ValueError):
    """Safe diagnostic: never includes credentials or native/HTTP error text."""


def load_signer_credentials(credentials: dict[str, Any], base: str) -> dict[str, Any]:
    """Reload an owner-only file and bind it to the explicit deployment/key/account."""
    try:
        if base not in CHAINS or credentials.get('history_auth_mode') != 'sdk_signer':
            raise ValueError
        account, key = credentials.get('account_index'), credentials.get('history_api_key_index')
        if (not isinstance(account, str) or not re.fullmatch(r'[0-9]{1,19}', account)
                or int(account) > 2**63 - 1 or not isinstance(key, str)
                or not re.fullmatch(r'[0-9]{1,3}', key) or not 4 <= int(key) <= 254
                or (CHAINS[base] == 466324 and int(key) == 157)):
            raise ValueError
        path = credentials.get('history_signer_file')
        if not isinstance(path, str) or not os.path.isabs(path):
            raise ValueError
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='utf-8') as handle:
            info = os.fstat(handle.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) & 0o177 or info.st_size > 16384):
                raise ValueError
            data = json.loads(handle.read(16385))
        if (not isinstance(data, dict) or set(data) - _FILE_FIELDS
                or data.get('base_url') != base or type(data.get('account_index')) is not int
                or data['account_index'] != int(account) or type(data.get('api_key_index')) is not int
                or data['api_key_index'] != int(key)):
            raise ValueError
        private = data.get('private_key')
        if not isinstance(private, str) or not re.fullmatch(r'(?:0x)?(?:[0-9a-fA-F]{64}|[0-9a-fA-F]{80})', private):
            raise ValueError
        if CHAINS[base] == 466324 and len(private.removeprefix('0x')) != 80:
            raise ValueError
        return data
    except Exception:
        raise LighterCredentialError('invalid protected Lighter signer configuration or binding') from None


async def create_history_auth_token(credentials: dict[str, Any], base: str, *, now: datetime) -> str:
    data = load_signer_credentials(credentials, base)
    if now.utcoffset() is None:
        raise LighterCredentialError('invalid Lighter signer clock')
    timestamp = int(now.timestamp())

    async def sign() -> str:
        # Lazy import: public snapshots and ro tokens do not require the SDK.
        from lighter import SignerClient

        client = SignerClient(url=base, account_index=data['account_index'],
                              api_private_keys={data['api_key_index']: data['private_key']}, chain_id=CHAINS[base])
        try:
            if client.check_client() is not None:
                raise LighterCredentialError('Lighter SDK registered-key check failed; key unchanged')
            token, error = client.create_auth_token_with_expiry(
                deadline=300, timestamp=timestamp, api_key_index=data['api_key_index'],
            )
            prefix = f"{timestamp + 300}:{data['account_index']}:{data['api_key_index']}:"
            if (error is not None or not isinstance(token, str) or not token.startswith(prefix)
                    or not re.fullmatch(r'[0-9a-fA-F]{128}(?:[0-9a-fA-F]{32})?', token[len(prefix):])):
                raise LighterCredentialError('Lighter SDK auth generation failed')
            return token
        finally:
            await client.close()

    def isolated() -> str:
        with _SIGNER_LOCK:
            return asyncio.run(sign())

    try:
        return await asyncio.to_thread(isolated)
    except LighterCredentialError:
        raise
    except Exception:
        raise LighterCredentialError('Lighter SDK signer unavailable or failed; no key changes made') from None
