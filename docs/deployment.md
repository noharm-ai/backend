# Deployment guide

The backend is an ordinary WSGI application, so it can be deployed in two ways:
as a serverless function (what the NoHarm project runs in production) or as a
long-running process behind any WSGI server (the simplest option for a
self-hosted instance).

## 1. Choosing a deployment model

| | Serverless (AWS Lambda + Zappa) | Self-hosted (WSGI server) |
|---|---|---|
| Entrypoint | `mobile.app` | `mobile.py` / `mobile:app` |
| Scaling | Automatic, per request | Managed by you |
| Cold starts | Yes (mitigated by keep-warm) | No |
| Infrastructure required | AWS account | A server or container runtime |
| Used by | The hosted NoHarm platform | Independent deployments |

Nothing in the application code depends on Lambda. If you are standing up your
own instance, the self-hosted path is the shorter one.

## 2. Prerequisites for any deployment

1. A PostgreSQL database with the schema from
   [`noharm-ai/database`](https://github.com/noharm-ai/database) loaded, and at
   least one tenant schema created.
2. A Redis instance (caching, rate limiting).
3. Environment variables set as described in
   [installation.md, section 4](installation.md#4-configuration). With
   `ENV=production` the secrets are **not** env vars: the app reads them from
   AWS Secrets Manager when it starts, and refuses to start without them.
   - `ENV=production`
   - `SECRET_ID_DB_API_USER` + `DB_NAME` (and `SECRET_ID_DB_REPORT`): the
     database secrets (`username`, `password`, `host`, `port`)
   - `SECRET_ID_APP`: one JSON secret with a long, random,
     environment-specific `SECRET_KEY`, plus `ENCRYPTION_KEY` if you store
     encrypted fields, a `NAMES_CACHE_SECRET` of its own (it falls back to
     `SECRET_KEY`; set it before the first users log in, as changing it later
     drops every browser's patient names cache once), and the mail and Odoo
     credentials. Keys and rules in [agents/app-secrets.md](agents/app-secrets.md)
   - AWS credentials (an IAM role) allowed `secretsmanager:GetSecretValue` on
     those secrets, in `DB_SECRET_REGION`
4. HTTPS in front of the application. Tokens travel in the `Authorization`
   header and must never cross the network in clear text.

## 3. Self-hosted deployment

Install the production dependency set and run the app under a WSGI server:

```bash
python3 -m venv env
source env/bin/activate
pip3 install -r requirements-prod.txt
pip3 install gunicorn

export ENV=production
export SECRET_ID_APP=prod/backend/app          # SECRET_KEY, ENCRYPTION_KEY, ...
export SECRET_ID_DB_API_USER=... DB_NAME=noharm SECRET_ID_DB_REPORT=...
export REDIS_HOST=... REDIS_PORT=6379

gunicorn 'mobile:app' --bind 0.0.0.0:5000 --workers 4 --timeout 120
```

Then put a reverse proxy (nginx, Caddy, an ingress controller) in front of it to
terminate TLS and forward to port 5000.

Sizing notes:

- The SQLAlchemy pool is 20 connections with 30 overflow **per process**.
  Multiply by your worker count and check it against the database's
  `max_connections`.
- Requests are short by design; a 120 s timeout is generous. Report generation
  is the main exception.

A container image is easy to build on the same basis — install
`requirements-prod.txt`, copy the source, and run the `gunicorn` command as the
entrypoint.

## 4. Serverless deployment (AWS Lambda + Zappa)

`zappa_settings.json` defines three stages — `dev`, `test` and `homolog` — all
running `mobile.app` on `python3.12` in `sa-east-1`, with 1024 MB of memory,
CORS enabled, an API Gateway API key required, and keep-warm scheduled.

```bash
python3 -m venv venv
source venv/bin/activate
pip3 install -r requirements-prod.txt

zappa deploy <stage>     # first deployment of a stage
zappa update <stage>     # every subsequent deployment
zappa tail <stage>       # stream CloudWatch logs
zappa rollback <stage> -n 1
zappa undeploy <stage>   # tear the stage down
```

Environment variables for Lambda are supplied through the deployment
environment (AWS console or `aws_environment_variables` in the Zappa settings),
never through a committed `.env` file, and hold no secret: the secrets are in
AWS Secrets Manager (`SECRET_ID_APP` and the database secrets). Create the
secret, and let the function's role read it, **before** deploying a stage: a
stage without it does not start. A changed secret reaches the function only on
the next deploy (warm containers keep what they read).

Around the function you also need:

- **VPC access** if the database is not publicly reachable, plus a NAT route for
  any outbound calls (S3, LLM providers, Odoo).
- **IAM permissions** for the S3 buckets, the SQS queue, CloudWatch Logs,
  `lambda:InvokeFunction` for the asynchronous jobs, and
  `secretsmanager:GetSecretValue` on the app and database secrets (plus
  `kms:Decrypt` if they use a key of their own).
- **API Gateway**, with the API key the application expects.

## 5. Continuous delivery

The GitHub Actions workflows in `.github/workflows/` implement the pipeline.

| Workflow | Trigger | What it does |
|---|---|---|
| `build.yml` | Pull requests to `develop` and `master` | Ruff lint, then the pytest suite against a PostgreSQL service container seeded from `noharm-ai/database` |
| `deploy-dev.yml` | Push to the development branch | `zappa update dev` |
| `deploy-test.yml` | Push to `develop` | Tests, then `zappa update test` |
| `deploy-prod.yml` | Push to `master` | Tests, then `zappa update homolog` |
| `deploy-dev-manual.yml`, `deploy-test-manual.yml` | Manual dispatch | Redeploy a stage without a new commit |

Every AWS credential and integration secret is injected from GitHub Actions
secrets. None of them are stored in the repository.

## 6. Post-deployment checklist

- [ ] `ENV=production` — this disables the admin-only endpoints that exist for
      local debugging.
- [ ] `SECRET_ID_APP` is set, its secret holds a `SECRET_KEY` unique to this
      environment, and the startup log names no ignored env var
      (`app secret: env vars ignored`): delete any it names.
- [ ] TLS terminates in front of the application.
- [ ] CORS origins in `app/flask_config.py` match the frontend's real origin.
- [ ] Database backups and point-in-time recovery are configured.
- [ ] Logs reach CloudWatch (or your log aggregator) and are retained for as
      long as your regulator requires.
- [ ] Redis is reachable within the 2 s client timeout.
- [ ] A smoke test passes: authenticate, list prescriptions, read one.

## 7. Upgrading

1. Read the release notes for the versions you are skipping — see
   [the releases page](https://github.com/noharm-ai/backend/releases) and
   [CHANGELOG.md](../CHANGELOG.md).
2. Apply any database changes from
   [`noharm-ai/database`](https://github.com/noharm-ai/database) **before**
   deploying the new code.
3. Deploy the backend.
4. Deploy a compatible [frontend](https://github.com/noharm-ai/frontend)
   version.

The frontend and backend are released together; keeping their minor versions
aligned is the supported configuration.
