# Patient names cache key (`GET /names/cache-key`)

Patient names are never stored by NoHarm: the browser asks the hospital's getname and keeps what it resolved in a local cache (frontend `utils/patientCache.ts`), so a list of patients is not one getname request per row at every page load. That cache used to sit in `localStorage` in plain text. It is now encrypted (AES-GCM) in the browser's IndexedDB, and the key comes from here: `name_service.get_cache_key`.

## Contract with the frontend (⚠ change together with `noharm-ai/frontend`)

The key is `{"key": <base64 of 32 bytes>, "keyId": <32 hex chars>}` (`name_service.derive_cache_key`):

- **`key`**: the AES-256 key. The frontend keeps it in memory only: never in `localStorage`, `sessionStorage` or IndexedDB
- **`keyId`**: the id the frontend stores the encrypted cache under. One cache per user and schema, since patient ids repeat across schemas

It reaches the browser in two ways:

- **`namesCacheKey` of the login** (`auth_service._auth_user`: `/authenticate`, `/auth-provider`, `/switch-schema`), the key of the schema the session is for. A tab opened later asks the tabs that already have it, so the usual session never calls the endpoint below
- **`GET /names/cache-key`**, for a browser that has a session but no tab holding the key any more (the browser was reopened, the only tab was reloaded)

Both answer `null` instead of the key for a session that shows no patient name (see the rules): the frontend then drops the names it holds in memory, in every tab, and stores none.

## Rules

- **Derived, not stored.** Both values are an HMAC-SHA256 of a secret (`Config.NAMES_CACHE_SECRET`) over a label, the user id and the session's schema (the one in the token: a switched session gets the key of the schema it switched to). No table, no state
- **A secret of its own.** `NAMES_CACHE_SECRET` falls back to `SECRET_KEY` (the JWT signing secret) when the app secret (`SECRET_ID_APP`, `load_app_secrets`) does not hold it, the secret's own `SECRET_KEY` then; deployed environments ignore the env var, only development reads it. Moving it from the Lambda env to the app secret must keep the value byte for byte and happen before the deploy that reads the secret: a deployed app with the value still in the env but not in the secret refuses to start ([`app-secrets.md`](app-secrets.md)) rather than fall back to `SECRET_KEY` and change every key. Set it: with the two apart, rotating the JWT secret after an incident does not drop every browser's cache (every hospital's getname taking the full load at once), and a leaked cache key can be answered by rotating this one alone, without logging everyone out. Setting it later, on an environment already in use, changes every key once
- **The same at every login.** The cache is meant to survive logout and a new login: don't add anything that changes between sessions (a salt, a timestamp, the token) to the derivation
- **Changing the derivation drops every cache.** A new label or a rotated `NAMES_CACHE_SECRET` gives new keys: the browsers cannot read what they stored, start empty and fetch the names again. Nothing breaks, but every hospital's getname takes the load at once
- **Never cacheable.** Every response that carries the key has `Cache-Control: no-store`, the logins (`_no_store` in `routes/authentication.py`) as much as the endpoint: a key in an HTTP cache on disk is the plain-text cache again
- **One rule of who gets a key: `name_service.session_cache_key`.** The login and the endpoint both go through it, so they never disagree. Any logged-in user gets their own key (the endpoint is open to every permission, as `/names/<id>` is to every token: a narrower gate there answers 401 to someone the login gave a key to). The key opens nothing on the server: it only reads what that user's browser already resolved
- **No key for a session that shows no patient name.** A session whose token carries `HIDE_NAMES` or `DISABLE_GETNAME` in its features (a `runAsRole=TRAINING` recording, a maintainer switching with them) gets `null`, at the login and at the endpoint. The same user and schema would otherwise get the key of their normal session, and with it the real names its cache holds, in a session meant to show none. Only the session features count (the token's `config.features`), not the schema's: a schema without getname opens no cache anyway, and the test environment adds `DISABLE_GETNAME` to every schema
- **What it protects**: the names on disk once there is no valid session (logout, expired or revoked refresh token, a copied browser profile). It does not protect a session that is open: whoever holds a valid token can ask for the key, as they can ask for the names
- Tests: `tests/integration/test_names.py` (section `cache-key`), `tests/integration/test_auth_switch_schema.py` (the switch), `tests/integration/test_role_training.py` (a training session gets no key); the cache: `tests/mocked/patientCache/` in the frontend
