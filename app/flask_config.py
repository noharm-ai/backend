"""Application configuration classes.

This module defines configuration classes for different environments
(development, production, testing).
"""

import hmac
import json
import os

from sqlalchemy.engine import URL, make_url

from config import Config
from models.enums import NoHarmENV
from utils import aws, logger

# Amazon RDS root CAs; the server certificate must chain to one of them
DB_SSL_ROOT_CERT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "certs.pem"
)


def url_from_secret(secret_id: str, database: str) -> str:
    """Build a psycopg2 connection URL from a database secret in AWS Secrets Manager.

    The secret holds username, password, host and port; the database name is
    not in it and comes from the environment. The connection requires SSL and
    verifies the server certificate against DB_SSL_ROOT_CERT (verify-ca).
    """
    client = aws.get_client("secretsmanager", Config.DB_SECRET_REGION)
    secret = json.loads(client.get_secret_value(SecretId=secret_id)["SecretString"])

    return URL.create(
        "postgresql+psycopg2",
        username=secret["username"],
        password=secret["password"],
        host=secret["host"],
        port=int(secret.get("port") or 5432),
        database=database,
        query={"sslmode": "verify-ca", "sslrootcert": DB_SSL_ROOT_CERT},
    ).render_as_string(hide_password=False)


def database_config_from_secrets() -> dict:
    """Database settings for an environment that reads its credentials from secrets."""
    return {
        "SQLALCHEMY_DATABASE_URI": url_from_secret(Config.DB_SECRET_ID, Config.DB_NAME),
        "SQLALCHEMY_BINDS": {
            "report": url_from_secret(Config.REPORT_DB_SECRET_ID, Config.REPORT_DB_NAME)
        },
    }


def database_config(config_class) -> dict:
    """Database settings resolved when the app is created.

    A config with its own URIs (test) keeps them. Where the connection string
    is allowed (development only), setting POTGRESQL_CONNECTION_STRING opts out
    of the secrets. Everything else reads the secrets.
    """
    if not config_class.DATABASE_FROM_SECRETS:
        return {}

    if config_class.ALLOW_CONNECTION_STRING and Config.POTGRESQL_CONNECTION_STRING:
        return {
            "SQLALCHEMY_DATABASE_URI": with_psycopg2(
                Config.POTGRESQL_CONNECTION_STRING
            ),
            "SQLALCHEMY_BINDS": {
                "report": with_psycopg2(Config.REPORT_CONNECTION_STRING)
            },
        }

    return database_config_from_secrets()


# placeholders a SECRET_KEY must never be outside development: config.py's
# default and .env.example's sample; a JWT signed with one is forgeable
PLACEHOLDER_SECRET_KEYS = frozenset({"secret_key", "change-me"})

# the keys the application's secret (SECRET_ID_APP) may hold, each one a
# Config attribute of the same name
APP_SECRET_KEYS = (
    "SECRET_KEY",
    "ENCRYPTION_KEY",
    "NAMES_CACHE_SECRET",
    "API_KEY",
    "MAIL_USERNAME",
    "MAIL_PASSWORD",
    "ODOO_API_USER",
    "ODOO_API_KEY",
)


def read_app_secret() -> dict:
    """Read the application's secret (SECRET_ID_APP): one JSON object.

    No SecretString, not a JSON object, or a key of APP_SECRET_KEYS holding
    anything but a string, stops the app at startup instead of on the first
    request that uses it; the error names the key, never the value. A key this version does not
    read is logged by name and is not an error: a key can be added to the
    secret before the code that reads it is deployed.
    """
    client = aws.get_client("secretsmanager", Config.DB_SECRET_REGION)
    text = client.get_secret_value(SecretId=Config.APP_SECRET_ID).get("SecretString")
    if text is None:
        raise RuntimeError(
            "the app secret (SECRET_ID_APP) has no SecretString (binary secret?)"
        )

    # raised after the except block, never inside it: the decode error holds
    # the secret's text (.doc), and would stay on the new error's __context__
    try:
        secret = json.loads(text)
        valid_json = True
    except json.JSONDecodeError:
        valid_json = False
    if not valid_json:
        raise RuntimeError("the app secret (SECRET_ID_APP) is not valid JSON")

    if not isinstance(secret, dict):
        raise RuntimeError("the app secret (SECRET_ID_APP) is not a JSON object")

    not_strings = [
        key
        for key in APP_SECRET_KEYS
        if key in secret and not isinstance(secret[key], str)
    ]
    if not_strings:
        raise RuntimeError(
            "the app secret (SECRET_ID_APP) must hold strings: "
            + ", ".join(not_strings)
        )

    unknown = sorted(set(secret) - set(APP_SECRET_KEYS))
    if unknown:
        logger.backend_logger.warning(
            "app secret: keys not read by this version: %s", ", ".join(unknown)
        )

    return secret


def load_app_secrets(config_class) -> None:
    """Set the Config secrets (APP_SECRET_KEYS) from the application's secret.

    Written onto Config because its readers (cryptutils, name_service,
    odoo_client, auth_service) read it at call time.

    - Deployed environments (no ALLOW_ENV_SECRETS) read them only from the
      secret: SECRET_ID_APP and a SECRET_KEY in it are required, or the app
      does not start, nor with a known placeholder as SECRET_KEY; the env
      vars of those keys are ignored and a key the secret lacks is empty.
      An env var still set (the migration) must match the secret: one the
      secret lacks, leaves empty, or holds with another value stops the app,
      which would otherwise start healthy with that key empty or wrong
      (encrypted fields unreadable, everyone logged out, the names caches
      dropped, mail and ODOO broken). One that matches is logged by name, to
      be removed from the Lambda.
    - Development reads the env vars, and the secret on top of them when
      SECRET_ID_APP is set.
    - Test reads nothing: tests never call AWS.

    NAMES_CACHE_SECRET falls back to SECRET_KEY: when it comes from neither
    place, it follows the SECRET_KEY read here, or every browser's names cache
    key would change (docs/agents/patient-names-cache.md).
    """
    if not config_class.APP_SECRETS_FROM_AWS:
        return

    if config_class.ALLOW_ENV_SECRETS:
        if not Config.APP_SECRET_ID:
            return

        secret = read_app_secret()
        for key in APP_SECRET_KEYS:
            if secret.get(key):
                setattr(Config, key, secret[key])

        if not secret.get("NAMES_CACHE_SECRET") and not os.getenv("NAMES_CACHE_SECRET"):
            Config.NAMES_CACHE_SECRET = Config.SECRET_KEY
        return

    if not Config.APP_SECRET_ID:
        raise RuntimeError(
            "SECRET_ID_APP is not set: deployed environments read their secrets "
            "only from AWS Secrets Manager"
        )

    secret = read_app_secret()
    # without one every JWT would be signed with a placeholder anyone knows
    if not secret.get("SECRET_KEY"):
        raise RuntimeError("SECRET_KEY is missing from the app secret (SECRET_ID_APP)")
    if secret["SECRET_KEY"] in PLACEHOLDER_SECRET_KEYS:
        raise RuntimeError(
            "SECRET_KEY in the app secret (SECRET_ID_APP) is a known placeholder"
        )

    in_env = [key for key in APP_SECRET_KEYS if os.getenv(key)]
    not_migrated = [key for key in in_env if not secret.get(key)]
    if not_migrated:
        raise RuntimeError(
            "set in the environment but missing from the app secret "
            "(SECRET_ID_APP), copy them to the secret: " + ", ".join(not_migrated)
        )

    # the one moment the copy can be checked: a trailing newline or a value
    # of another environment would start the app with the wrong key
    mismatched = [
        key
        for key in in_env
        if not hmac.compare_digest(
            os.getenv(key).encode("utf-8"), secret[key].encode("utf-8")
        )
    ]
    if mismatched:
        raise RuntimeError(
            "the app secret (SECRET_ID_APP) differs from the environment, fix the "
            "copy (or remove the env var once the secret is right): "
            + ", ".join(mismatched)
        )

    if in_env:
        logger.backend_logger.warning(
            "app secret: env vars ignored, remove them from the environment: %s",
            ", ".join(in_env),
        )

    for key in APP_SECRET_KEYS:
        setattr(Config, key, secret.get(key) or "")

    if not secret.get("NAMES_CACHE_SECRET"):
        Config.NAMES_CACHE_SECRET = Config.SECRET_KEY


def app_secrets_config(config_class) -> dict:
    """Flask settings copied from the Config secrets, after load_app_secrets.

    BaseConfig copies them on import, before the secret is read; create_app
    applies these before the extensions (JWT, Mail) are initialized.
    """
    load_app_secrets(config_class)

    return {
        "JWT_SECRET_KEY": Config.SECRET_KEY,
        "MAIL_USERNAME": Config.MAIL_USERNAME,
        "MAIL_PASSWORD": Config.MAIL_PASSWORD,
    }


def with_psycopg2(url: str) -> str:
    """Pin a bare postgresql:// URL to the psycopg2 driver.

    SQLAlchemy 2.1 maps a URL without a driver to psycopg (version 3), which
    this application is not ready for (see "Driver" under Database in
    CLAUDE.md). A URL that already names a driver is kept as is.
    """
    parsed = make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg2")
    return parsed.render_as_string(hide_password=False)


class BaseConfig:
    """Base configuration with settings common to all environments."""

    # SQLAlchemy
    # the database URIs are set by create_app (see database_config)
    DATABASE_FROM_SECRETS = True
    ALLOW_CONNECTION_STRING = False
    # the application's secret (see load_app_secrets)
    APP_SECRETS_FROM_AWS = True
    ALLOW_ENV_SECRETS = False
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_recycle": 250,
        "pool_pre_ping": True,
        "pool_size": 20,
        "max_overflow": 30,
    }

    # JWT
    JWT_SECRET_KEY = Config.SECRET_KEY
    JWT_ACCESS_TOKEN_EXPIRES = Config.JWT_ACCESS_TOKEN_EXPIRES
    JWT_REFRESH_TOKEN_EXPIRES = Config.JWT_REFRESH_TOKEN_EXPIRES
    JWT_COOKIE_SAMESITE = "Lax"
    JWT_COOKIE_SECURE = True
    JWT_REFRESH_COOKIE_PATH = "/refresh-token"
    JWT_REFRESH_CSRF_COOKIE_PATH = "/refresh-token"
    JWT_COOKIE_CSRF_PROTECT = False

    # Mail
    MAIL_SERVER = "email-smtp.sa-east-1.amazonaws.com"
    MAIL_PORT = 465
    MAIL_USE_SSL = True
    MAIL_USERNAME = Config.MAIL_USERNAME
    MAIL_PASSWORD = Config.MAIL_PASSWORD

    # CORS
    CORS_ORIGINS = [Config.MAIL_HOST]
    CORS_SUPPORTS_CREDENTIALS = True


class DevelopmentConfig(BaseConfig):
    """Development environment configuration."""

    DEBUG = True
    ALLOW_CONNECTION_STRING = True
    ALLOW_ENV_SECRETS = True


class ProductionConfig(BaseConfig):
    """Production (and staging) environment configuration."""

    DEBUG = False


class TestConfig(BaseConfig):
    """Test environment configuration."""

    TESTING = True
    DEBUG = True
    DATABASE_FROM_SECRETS = False
    APP_SECRETS_FROM_AWS = False
    ALLOW_ENV_SECRETS = True
    SQLALCHEMY_DATABASE_URI = with_psycopg2(
        os.getenv("TEST_DATABASE_URL", "postgresql://postgres@localhost/noharm")
    )
    SQLALCHEMY_BINDS = {"report": SQLALCHEMY_DATABASE_URI}


def get_config(config_name=None):
    """Get configuration class based on environment.

    Args:
        config_name: Optional config name override ('development', 'production', 'test')

    Returns:
        Configuration class for the specified environment
    """
    if config_name is None:
        config_name = Config.ENV

    config_map = {
        NoHarmENV.DEVELOPMENT.value: DevelopmentConfig,
        NoHarmENV.PRODUCTION.value: ProductionConfig,
        NoHarmENV.TEST.value: TestConfig,
    }

    return config_map.get(config_name, ProductionConfig)
