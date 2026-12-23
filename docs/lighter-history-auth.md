# Lighter historical GET authentication

Public account snapshots are unchanged and require no signer. Historical funding
keeps the existing `read_only_token` path as its first choice. An invalid or expired
saved read-only token fails closed; it never silently falls back to signing.

## Optional official SDK provider

Install the pinned official SDK into the service environment:

```sh
uv pip install --python .venv/bin/python '.[lighter-history]'
```

Only after successful isolated SDK checks and authenticated GETs, add these
optional fields to the intended Lighter profile's protected credential store:

```json
{
  "history_auth_mode": "sdk_signer",
  "history_api_key_index": "6",
  "history_signer_file": "/absolute/protected/history.json"
}
```

The separately protected file must be a regular, non-symlink file owned by the
service user, without group/other access or owner execute permission (normally
`0600`). Its required fields are `base_url` (exact trusted origin),
`account_index` (JSON integer), `api_key_index` (JSON integer), `private_key`
(32-byte ECDSA or 40-byte legacy Schnorr hex, optional `0x`). Only the additional
`public_key` and `purpose` metadata fields are allowed. The public key is not
manually converted to an Ethereum address: SDK `check_client()` is the
registration authority. Secrets and file paths must not be sent through chat.

The profile's account and explicitly selected API-key slot must match the file.
Lighter Core uses chain ID 304. RH uses 466324, accepts only legacy Schnorr, and
reserves slot 157 in addition to slots 0–3. No testnet/custom origins are allowed.
Files are reloaded and revalidated for each request batch; no private key or auth
token is persisted in the credential store. File paths are masked in operator
views. Every configured profile is preflighted before SDK network access.

SDK import is lazy: ro tokens/public monitoring do not require its installation.
The SDK client is confined to construction, registered-key check, 300-second auth
token generation, and close. Native clients are process-global, so these steps
are serialized in an off-event-loop worker. Generated auth is checked against
its expected deadline/account/key slot before use. Native and HTTP exception
text is not surfaced to reports. The ledger transport sends only GET requests,
with the token in `Authorization`, disables redirects, and sends no private
authentication to public market metadata. It calls no order, transaction, key
registration, token creation, transfer, withdrawal or restriction mutation.

**The API key is trading-capable; this adapter is GET-only, not a venue-enforced
read-only credential.** A pre-existing read-only token remains preferable.
Do not persist an SDK auth token as a `read_only_token`.

Before persisting the new fields, reload every process that writes the credential
store onto the new schema (backend, bot, any credential-renewal workers).
Otherwise an old schema can discard them on an unrelated write. Preserve profile
enablement and all unrelated credentials. No automatic report/subscription
changes are necessary.

## Official sources and precise semantics

- [Official SDK list](https://docs.lighter.xyz/developers/getting-started/sdks.md)
  identifies `elliottech/lighter-python` as the official Python SDK.
- [ECDSA API keys](https://docs.lighter.xyz/developers/integration-guides/ecdsa-api-keys.md)
  requires **1.3.2+** for corrected ECDSA `check_client()`. Earlier checks can
  fail even though ECDSA signing works. The REST ECDSA `public_key` is a
  Lighter-domain-derived address, **not an ordinary Ethereum address**. Both
  32-byte ECDSA and 40-byte legacy private keys are automatically supported by
  `SignerClient`. RH is Schnorr-only.
- [API keys / Authentication](https://docs.lighter.xyz/developers/integration-guides/api-keys.md)
  documents auth as `{expiry}:{account_index}:{api_key_index}:{signature}` in
  the REST `Authorization` header, with an 8-hour maximum lifetime. Auth signing
  is local and does not create/register keys or consume transaction nonces.
- Pinned source: [SDK commit fe9b47d](https://github.com/elliottech/lighter-python/tree/fe9b47da07dd8d67c596fa6fe45b2a6eb51d480f).
  `check_client()` returns `None` on success or an error string; it verifies the
  native key against the registered account/key slot. `create_auth_token_with_expiry`
  takes a **relative duration** plus optional timestamp and returns `(token,
  error)`. Passing an absolute Unix deadline as its `deadline` would be wrong.
- [positionFunding](https://docs.lighter.xyz/api/account/positionfunding.md)
  currently says "No auth is required", although production history has been
  observed to require authentication. Do not equate public snapshot access or
  generated OpenAPI boilerplate with proven historical access. Cursor/ledger
  parsing remains unchanged: traverse to explicit terminal cursor, preserve
  seconds-based record timestamps, signed `change`, and local half-open window
  filtering. The endpoint now documents optional query filters in milliseconds;
  the existing collector deliberately does not rely on those filters.
