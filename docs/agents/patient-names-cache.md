# Patient names cache key (`GET /names/cache-key`)

Patient names are never stored by NoHarm: the browser asks the hospital's getname and keeps what it resolved in a local cache (frontend `utils/patientCache.ts`), so a list of patients is not one getname request per row at every page load. That cache used to sit in `localStorage` in plain text. It is now encrypted (AES-GCM) in the browser's IndexedDB, and the key comes from here: `name_service.get_cache_key`.

## Contract with the frontend (⚠ change together with `noharm-ai/frontend`)

`GET /names/cache-key` answers `{"key": <base64 of 32 bytes>, "keyId": <32 hex chars>}`:

- **`key`**: the AES-256 key. The frontend imports it as a non-extractable key and keeps it in memory only: never in `localStorage`, `sessionStorage` or IndexedDB
- **`keyId`**: the id the frontend stores the encrypted cache under. One cache per user and schema, since patient ids repeat across schemas

## Rules

- **Derived, not stored.** Both values are an HMAC-SHA256 of the app secret (`Config.SECRET_KEY`) over a label, the user id and the session's schema (the one in the token: a switched session gets the key of the schema it switched to). No table, no state
- **The same at every login.** The cache is meant to survive logout and a new login: don't add anything that changes between sessions (a salt, a timestamp, the token) to the derivation
- **Changing the derivation drops every cache.** A new label or a rotated `SECRET_KEY` gives new keys: the browsers cannot read what they stored, start empty and fetch the names again. Nothing breaks, but every hospital's getname takes the load at once
- **Never cacheable.** The response carries `Cache-Control: no-store`: a key in an HTTP cache on disk is the plain-text cache again
- **Any logged-in user of the app gets their own key** (`READ_BASIC_FEATURES` or `READ_DISPENSATION`). The key opens nothing on the server: it only reads what that user's browser already resolved
- **What it protects**: the names on disk once there is no valid session (logout, expired or revoked refresh token, a copied browser profile). It does not protect a session that is open: whoever holds a valid token can ask for the key, as they can ask for the names
- Tests: `tests/integration/test_names.py` (section `cache-key`); the cache: `tests/mocked/patientCache/` in the frontend
