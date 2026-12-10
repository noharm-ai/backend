# Application Secrets (`SECRET_ID_APP`, `load_app_secrets`)

The application's own secrets live in one JSON secret in AWS Secrets Manager, read once when the app is created. The database credentials are not here: they have two secrets of their own (`SECRET_ID_DB_API_USER`, `SECRET_ID_DB_REPORT`, see Database in `CLAUDE.md`).

- **The keys** (`APP_SECRET_KEYS` in `app/flask_config.py`), each one a `Config` attribute of the same name:

  | Key | Used for |
  |---|---|
  | `SECRET_KEY` | Signs the JWTs (login, refresh, password reset, static context). Required |
  | `ENCRYPTION_KEY` | Fernet key of the fields encrypted at rest (`utils/cryptutils.py`). Changing it makes what is stored unreadable |
  | `NAMES_CACHE_SECRET` | Derives the browsers' names cache keys; falls back to `SECRET_KEY` ([`patient-names-cache.md`](patient-names-cache.md)) |
  | `API_KEY` | The API Gateway key (`api_key_required` in `zappa_settings.json`). **Not confidential:** the login response hands it to every browser (`apiKey`), which sends it on every call. In the secret only to keep it out of the Lambda configuration |
  | `MAIL_USERNAME` / `MAIL_PASSWORD` | SES SMTP credentials (Flask-Mail) |
  | `ODOO_API_USER` / `ODOO_API_KEY` | Odoo XML-RPC login (`services/odoo_client.py`) |

  The secret is an object of strings: `{"SECRET_KEY": "...", "ENCRYPTION_KEY": "...", ...}`, any subset of the keys
- **Read once per Lambda container:** `create_app` (built at import by `mobile.py`, which `static.py`'s handlers share through `utils/static_context.py`) calls `app_secrets_config` → `load_app_secrets`, which writes the values onto `Config`. Requests never call Secrets Manager. Region: `DB_SECRET_REGION`
- **Read them from `Config` at call time.** Never copy one into a module-level constant or a config class body: those run on import, before the secret is read. The only copies are `JWT_SECRET_KEY` and `MAIL_USERNAME`/`MAIL_PASSWORD`, which `app_secrets_config` puts in `app.config` before the extensions are initialized
- **Deployed environments (production, staging, homolog: no `ALLOW_ENV_SECRETS`) read them only from the secret.** The app does not start when:
  - `SECRET_ID_APP` is not set
  - the secret has no `SECRET_KEY` (a JWT signed with the placeholder would be forgeable)
  - a key is set as an env var but missing, or empty, in the secret: a half-done migration would otherwise start healthy with that key empty (encrypted fields, names cache, mail, Odoo broken on the first request that needs them)
  - the secret is not JSON, not an object, or one of the keys holds anything but a string

  Otherwise a key the secret lacks is empty, and an env var still set for a key the secret holds is ignored and logged by name (`app secret: env vars ignored`): delete it from the Lambda. The errors and logs name keys, never values
- **Development** (`ALLOW_ENV_SECRETS`) reads the env vars, the placeholder `SECRET_KEY` included; with `SECRET_ID_APP` set, a key the secret holds replaces its env var. **Test** reads nothing: tests never call AWS
- **A key the secret holds that this version does not read** is logged by name, not an error: a key can be added to the secret before the deploy that reads it
- **A new secret** goes in `APP_SECRET_KEYS` (plus its `Config` attribute, read at call time), never in a Lambda env var. Add it to the secret of every environment before the deploy
- **Changing the secret** does not reach the warm containers: they keep what they read. Redeploy after changing it. Copy values byte for byte: a different `ENCRYPTION_KEY` loses the encrypted data, a different `SECRET_KEY` logs everyone out, a different `NAMES_CACHE_SECRET` drops every browser's names cache
- **Rollout order** (an environment moving from env vars to the secret): create the secret with the values of the current env vars (`NAMES_CACHE_SECRET` included when set: left only in the env it stops the app) → grant the Lambda role `secretsmanager:GetSecretValue` on it (and `kms:Decrypt` with a key of its own) → set `SECRET_ID_APP` on the Lambda → deploy → delete the env vars the startup log names
- **Secret name:** `<env>/backend/app` (e.g. `prod/backend/app`), named by environment, not by zappa stage (production is the `homolog` stage). The id has no default in the code, so an environment cannot read another's by omission
