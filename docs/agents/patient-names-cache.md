# Patient names cache key (`GET /names/cache-key`)

Patient names are never stored by NoHarm: the browser asks the hospital's getname and keeps what it resolved in a local cache (frontend `utils/patientCache.ts`), so a list of patients is not one getname request per row at every page load. That cache used to sit in `localStorage` in plain text. It is now encrypted (AES-GCM) in the browser's IndexedDB, and the key comes from here: `name_service.get_cache_key`.

## Contract with the frontend (⚠ change together with `noharm-ai/frontend`)

The key is `{"key": <base64 of 32 bytes>, "keyId": <32 hex chars>}` (`name_service.derive_cache_key`):

- **`key`**: the AES-256 key. The frontend keeps it in memory only: never in `localStorage`, `sessionStorage` or IndexedDB
- **`keyId`**: the id the frontend stores the encrypted cache under. One cache per user and schema, since patient ids repeat across schemas

It reaches the browser in two ways:

- **`namesCacheKey` of the login** (`auth_service._auth_user`: `/authenticate`, `/auth-provider`, `/switch-schema`), the key of the schema the session is for. A tab opened later asks the tabs that already have it, so the usual session never calls the endpoint below
- **`GET /names/cache-key`**, for a browser that has a session but no tab holding the key any more (the browser was reopened, the only tab was reloaded)

## Rules

- **Derived, not stored.** Both values are an HMAC-SHA256 of the app secret (`Config.SECRET_KEY`) over a label, the user id and the session's schema (the one in the token: a switched session gets the key of the schema it switched to). No table, no state
- **The same at every login.** The cache is meant to survive logout and a new login: don't add anything that changes between sessions (a salt, a timestamp, the token) to the derivation
- **Changing the derivation drops every cache.** A new label or a rotated `SECRET_KEY` gives new keys: the browsers cannot read what they stored, start empty and fetch the names again. Nothing breaks, but every hospital's getname takes the load at once
- **Never cacheable.** Every response that carries the key has `Cache-Control: no-store`, the logins (`_no_store` in `routes/authentication.py`) as much as the endpoint: a key in an HTTP cache on disk is the plain-text cache again
- **Any logged-in user of the app gets their own key** (the endpoint asks for `READ_BASIC_FEATURES` or `READ_DISPENSATION`; the login hands it to whoever it authenticated). The key opens nothing on the server: it only reads what that user's browser already resolved
- **What it protects**: the names on disk once there is no valid session (logout, expired or revoked refresh token, a copied browser profile). It does not protect a session that is open: whoever holds a valid token can ask for the key, as they can ask for the names
- Tests: `tests/integration/test_names.py` (section `cache-key`), `tests/integration/test_auth_switch_schema.py` (the switch); the cache: `tests/mocked/patientCache/` in the frontend
