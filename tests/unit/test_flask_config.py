"""Unit tests for app.flask_config (with_psycopg2 driver pin, database secrets)"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy.engine import make_url

from app import create_app, flask_config
from app.flask_config import (
    DevelopmentConfig,
    ProductionConfig,
    TestConfig,
    get_config,
    with_psycopg2,
)
from models.enums import NoHarmENV

SECRETS = {
    "test/api_user": {
        "username": "fulano",
        "password": "p@ss:w/rd?#%",
        "host": "db.example.com",
        "port": 5433,
    },
    "test/replica": {
        "username": "ciclano",
        "password": "readonly",
        "host": "replica.example.com",
        "port": "5432",
    },
    "test/app": {
        "SECRET_KEY": "jwt-from-secret",
        "ENCRYPTION_KEY": "fernet-from-secret",
        "MAIL_PASSWORD": "mail-from-secret",
        "ODOO_API_KEY": "",
    },
}


@pytest.fixture
def secrets_mock():
    """Replace the Secrets Manager client and pin the secret ids and database names"""
    client = MagicMock()
    client.get_secret_value.side_effect = lambda SecretId: {
        "SecretString": json.dumps(SECRETS[SecretId])
    }
    with (
        patch.object(flask_config.aws, "get_client", return_value=client) as factory,
        patch.object(flask_config.Config, "DB_SECRET_ID", "test/api_user"),
        patch.object(flask_config.Config, "DB_NAME", "noharm"),
        patch.object(flask_config.Config, "REPORT_DB_SECRET_ID", "test/replica"),
        patch.object(flask_config.Config, "REPORT_DB_NAME", "report"),
    ):
        yield factory


def test_bare_postgresql_url_is_pinned_to_psycopg2():
    """SQLAlchemy 2.1 would pick psycopg 3 for a bare URL, so the driver is named."""
    assert (
        with_psycopg2("postgresql://postgres@localhost/noharm")
        == "postgresql+psycopg2://postgres@localhost/noharm"
    )


def test_password_port_and_query_survive_the_rewrite():
    """Only the driver changes: an escaped password, port and query are kept."""
    url = make_url(
        with_psycopg2(
            "postgresql://fulano:p%40ss@db.example.com:5433/noharm?sslmode=require"
        )
    )

    assert url.drivername == "postgresql+psycopg2"
    assert url.username == "fulano"
    assert url.password == "p@ss"
    assert url.host == "db.example.com"
    assert url.port == 5433
    assert url.database == "noharm"
    assert url.query == {"sslmode": "require"}


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+psycopg2://postgres@localhost/noharm",
        "postgresql+psycopg://postgres@localhost/noharm",
    ],
)
def test_url_that_names_a_driver_is_kept(url):
    """An explicit driver is the environment's choice and is not overridden."""
    assert with_psycopg2(url) == url


def test_test_config_connects_with_psycopg2():
    """The test database (and the report bind) go through psycopg2 as well."""
    assert make_url(TestConfig.SQLALCHEMY_DATABASE_URI).get_driver_name() == "psycopg2"
    assert (
        make_url(TestConfig.SQLALCHEMY_BINDS["report"]).get_driver_name() == "psycopg2"
    )


# ---------------------------------------------------------------------------
# database credentials from AWS Secrets Manager
# ---------------------------------------------------------------------------


def test_url_from_secret_escapes_the_password(secrets_mock):
    """A password with URL characters reaches psycopg2 unchanged."""
    url = make_url(flask_config.url_from_secret("test/api_user", "noharm"))

    assert url.drivername == "postgresql+psycopg2"
    assert url.username == "fulano"
    assert url.password == "p@ss:w/rd?#%"
    assert url.host == "db.example.com"
    assert url.port == 5433
    assert url.database == "noharm"
    secrets_mock.assert_called_once_with(
        "secretsmanager", flask_config.Config.DB_SECRET_REGION
    )


def test_database_config_from_secrets_reads_both_secrets(secrets_mock):
    """The main database and the report bind each come from their own secret."""
    config = flask_config.database_config_from_secrets()

    main = make_url(config["SQLALCHEMY_DATABASE_URI"])
    report = make_url(config["SQLALCHEMY_BINDS"]["report"])

    assert (main.username, main.host, main.database) == (
        "fulano",
        "db.example.com",
        "noharm",
    )
    assert (report.username, report.host, report.port, report.database) == (
        "ciclano",
        "replica.example.com",
        5432,
        "report",
    )


def test_secret_connections_verify_the_server_certificate(secrets_mock):
    """Both connections require SSL and check the server against the RDS CA bundle."""
    config = flask_config.database_config_from_secrets()

    for uri in (
        config["SQLALCHEMY_DATABASE_URI"],
        config["SQLALCHEMY_BINDS"]["report"],
    ):
        assert make_url(uri).query == {
            "sslmode": "verify-ca",
            "sslrootcert": flask_config.DB_SSL_ROOT_CERT,
        }


def test_ssl_root_cert_is_an_absolute_path_to_the_bundle():
    """The bundle is found whatever the working directory, and holds only certificates."""
    assert os.path.isabs(flask_config.DB_SSL_ROOT_CERT)
    with open(flask_config.DB_SSL_ROOT_CERT, encoding="utf-8") as bundle:
        content = bundle.read()

    assert "BEGIN CERTIFICATE" in content
    assert "PRIVATE KEY" not in content


DEV_URL = "postgresql://postgres@localhost/noharm_dev"
DEV_REPORT_URL = "postgresql://postgres@localhost/noharm_report"


@pytest.mark.parametrize(
    "env",
    [
        NoHarmENV.PRODUCTION.value,
        NoHarmENV.STAGING.value,
        "homolog",
        NoHarmENV.DEVELOPMENT.value,
    ],
)
def test_environments_read_the_secrets_by_default(secrets_mock, env):
    """Without a connection string, every environment but test reads the secrets."""
    with patch.object(flask_config.Config, "POTGRESQL_CONNECTION_STRING", None):
        config = flask_config.database_config(get_config(env))

    assert make_url(config["SQLALCHEMY_DATABASE_URI"]).host == "db.example.com"
    assert make_url(config["SQLALCHEMY_BINDS"]["report"]).host == "replica.example.com"


@pytest.mark.parametrize(
    "env", [NoHarmENV.PRODUCTION.value, NoHarmENV.STAGING.value, "homolog"]
)
def test_deployed_environments_ignore_the_connection_string(secrets_mock, env):
    """Outside development the connection string env is never used, even when set."""
    with (
        patch.object(flask_config.Config, "POTGRESQL_CONNECTION_STRING", DEV_URL),
        patch.object(flask_config.Config, "REPORT_CONNECTION_STRING", DEV_REPORT_URL),
    ):
        config_class = get_config(env)
        config = flask_config.database_config(config_class)

    assert config_class is ProductionConfig
    assert not hasattr(config_class, "SQLALCHEMY_DATABASE_URI")
    assert make_url(config["SQLALCHEMY_DATABASE_URI"]).host == "db.example.com"


def test_development_may_opt_into_the_connection_string(secrets_mock):
    """Development with POTGRESQL_CONNECTION_STRING set connects with it, without AWS."""
    with (
        patch.object(flask_config.Config, "POTGRESQL_CONNECTION_STRING", DEV_URL),
        patch.object(flask_config.Config, "REPORT_CONNECTION_STRING", DEV_REPORT_URL),
    ):
        config = flask_config.database_config(DevelopmentConfig)

    secrets_mock.assert_not_called()
    assert config["SQLALCHEMY_DATABASE_URI"] == with_psycopg2(DEV_URL)
    assert config["SQLALCHEMY_BINDS"]["report"] == with_psycopg2(DEV_REPORT_URL)


def test_test_config_keeps_its_own_database(secrets_mock):
    """Test never reads the secrets nor the connection string env."""
    with patch.object(flask_config.Config, "POTGRESQL_CONNECTION_STRING", None):
        assert flask_config.database_config(TestConfig) == {}

    secrets_mock.assert_not_called()


def test_create_app_uses_the_secrets_in_production(app_secret):
    """The production app connects with the credentials from the secret."""
    app = create_app(NoHarmENV.PRODUCTION.value)

    assert make_url(app.config["SQLALCHEMY_DATABASE_URI"]).host == "db.example.com"
    assert (
        make_url(app.config["SQLALCHEMY_BINDS"]["report"]).host == "replica.example.com"
    )


def test_create_app_does_not_call_aws_in_test(secrets_mock):
    """The test app never reaches Secrets Manager."""
    app = create_app(NoHarmENV.TEST.value)

    secrets_mock.assert_not_called()
    assert app.config["SQLALCHEMY_DATABASE_URI"] == TestConfig.SQLALCHEMY_DATABASE_URI


# ---------------------------------------------------------------------------
# the application's secret (SECRET_ID_APP)
# ---------------------------------------------------------------------------

DEPLOYED_ENVS = [NoHarmENV.PRODUCTION.value, NoHarmENV.STAGING.value, "homolog"]


@pytest.fixture
def app_secret(secrets_mock, monkeypatch):
    """Point SECRET_ID_APP at the mocked secret, with the values development
    would read from the env already on Config; every Config secret is restored
    afterwards (load_app_secrets writes onto the shared Config), and no secret
    env var of the machine running the tests leaks in"""
    for key in flask_config.APP_SECRET_KEYS:
        monkeypatch.setattr(flask_config.Config, key, getattr(flask_config.Config, key))
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(flask_config.Config, "SECRET_KEY", "jwt-from-env")
    monkeypatch.setattr(flask_config.Config, "NAMES_CACHE_SECRET", "jwt-from-env")
    monkeypatch.setattr(flask_config.Config, "ENCRYPTION_KEY", "fernet-from-env")
    monkeypatch.setattr(flask_config.Config, "ODOO_API_KEY", "odoo-from-env")
    monkeypatch.setattr(flask_config.Config, "MAIL_USERNAME", "fulano@example.com")
    monkeypatch.setattr(flask_config.Config, "APP_SECRET_ID", "test/app")
    yield secrets_mock


def _app_secret_reads(factory) -> list:
    """The SecretIds read through the mocked Secrets Manager client"""
    client = factory.return_value
    return [c.kwargs["SecretId"] for c in client.get_secret_value.call_args_list]


# deployed environments: the secret only


@pytest.mark.parametrize("env", DEPLOYED_ENVS)
def test_deployed_environments_read_the_secrets_only_from_the_secret(app_secret, env):
    """Every key comes from the secret; a key it lacks, or leaves empty, is
    empty, whatever the env held."""
    config = flask_config.app_secrets_config(get_config(env))

    assert flask_config.Config.SECRET_KEY == "jwt-from-secret"
    assert flask_config.Config.ENCRYPTION_KEY == "fernet-from-secret"
    assert flask_config.Config.MAIL_PASSWORD == "mail-from-secret"
    assert flask_config.Config.ODOO_API_KEY == ""
    assert flask_config.Config.MAIL_USERNAME == ""
    assert config == {
        "JWT_SECRET_KEY": "jwt-from-secret",
        "MAIL_USERNAME": "",
        "MAIL_PASSWORD": "mail-from-secret",
    }
    assert _app_secret_reads(app_secret) == ["test/app"]


def test_deployed_environments_ignore_and_name_the_leftover_env_vars(
    app_secret, monkeypatch, caplog
):
    """A secret still set in the env, with the value the secret holds, is
    logged by name (never by value) so it gets removed from the Lambda."""
    monkeypatch.setenv("ENCRYPTION_KEY", "fernet-from-secret")
    monkeypatch.setenv("MAIL_PASSWORD", "mail-from-secret")

    flask_config.load_app_secrets(ProductionConfig)

    assert flask_config.Config.ENCRYPTION_KEY == "fernet-from-secret"
    assert flask_config.Config.MAIL_PASSWORD == "mail-from-secret"
    assert "env vars ignored" in caplog.text
    assert "ENCRYPTION_KEY, MAIL_PASSWORD" in caplog.text
    assert "from-secret" not in caplog.text


@pytest.mark.parametrize(
    "key, env_value",
    [
        ("ENCRYPTION_KEY", "fernet-from-secret\n"),  # copied with a newline
        ("SECRET_KEY", "jwt-of-another-environment"),
    ],
)
def test_deployed_environments_refuse_a_secret_that_differs_from_the_env(
    app_secret, monkeypatch, key, env_value
):
    """While the env still holds a key, the secret must hold the same value: a
    bad copy would start the app with the wrong key (encrypted data lost,
    everyone logged out). The error names the key, never a value."""
    monkeypatch.setenv(key, env_value)

    with pytest.raises(
        RuntimeError, match=f"differs from the environment.*{key}"
    ) as error:
        flask_config.load_app_secrets(ProductionConfig)

    assert "from-secret" not in str(error.value)
    assert env_value.strip() not in str(error.value)


@pytest.mark.parametrize("placeholder", ["secret_key", "change-me"])
def test_deployed_environments_refuse_a_placeholder_secret_key(
    app_secret, monkeypatch, placeholder
):
    """config.py's default and .env.example's sample are public: a JWT signed
    with one is forgeable."""
    monkeypatch.setitem(SECRETS["test/app"], "SECRET_KEY", placeholder)

    with pytest.raises(RuntimeError, match="known placeholder"):
        flask_config.load_app_secrets(ProductionConfig)


@pytest.mark.parametrize(
    "key",
    [
        "NAMES_CACHE_SECRET",  # missing from the secret
        "ODOO_API_KEY",  # empty in the secret
    ],
)
def test_deployed_environments_refuse_a_secret_left_only_in_the_env(
    app_secret, monkeypatch, key
):
    """A half-done migration does not start: the key would be empty (or, for
    the names cache, fall back to SECRET_KEY) behind a healthy startup."""
    monkeypatch.setenv(key, "value-only-in-env")

    with pytest.raises(
        RuntimeError, match=f"missing from the app secret.*{key}"
    ) as error:
        flask_config.load_app_secrets(ProductionConfig)

    assert "value-only-in-env" not in str(error.value)


def test_development_takes_a_secret_left_only_in_the_env(app_secret, monkeypatch):
    """Development reads the env: a key the secret lacks is no error there."""
    monkeypatch.setenv("ODOO_API_KEY", "odoo-from-env")

    flask_config.load_app_secrets(DevelopmentConfig)

    assert flask_config.Config.ODOO_API_KEY == "odoo-from-env"


@pytest.mark.parametrize("value", [12345, True, None, {"nested": "x"}])
@pytest.mark.parametrize("config_class", [ProductionConfig, DevelopmentConfig])
def test_a_secret_value_that_is_not_a_string_stops_the_app(
    app_secret, monkeypatch, value, config_class
):
    """A number or an object typed into the secret fails at startup, naming
    the key, not on the first login."""
    monkeypatch.setitem(SECRETS["test/app"], "NAMES_CACHE_SECRET", value)

    with pytest.raises(RuntimeError, match="must hold strings: NAMES_CACHE_SECRET"):
        flask_config.load_app_secrets(config_class)


def test_a_secret_that_is_not_an_object_stops_the_app(app_secret, monkeypatch):
    """A JSON list (or any non-object) is refused with a clear message."""
    monkeypatch.setitem(SECRETS, "test/app", ["SECRET_KEY", "jwt-from-secret"])

    with pytest.raises(RuntimeError, match="is not a JSON object"):
        flask_config.load_app_secrets(ProductionConfig)


def test_a_secret_that_is_not_json_stops_the_app_without_its_text(app_secret):
    """A SecretString that does not parse is refused, and its text (a
    secret, maybe half typed) is not in the error nor in its cause."""
    app_secret.return_value.get_secret_value.side_effect = lambda SecretId: {
        "SecretString": "SECRET_KEY=plain-text-value"
    }

    with pytest.raises(RuntimeError, match="is not valid JSON") as error:
        flask_config.load_app_secrets(ProductionConfig)

    assert "plain-text-value" not in str(error.value)
    # neither as the cause nor as the context, which keeps the decode error
    # (and its .doc, the secret's text) even under "from None"
    assert error.value.__cause__ is None
    assert error.value.__context__ is None


def test_a_secret_without_a_string_stops_the_app(app_secret):
    """A binary secret has no SecretString: a clear error, not a KeyError."""
    app_secret.return_value.get_secret_value.side_effect = lambda SecretId: {
        "SecretBinary": b"\x00\x01"
    }

    with pytest.raises(RuntimeError, match="has no SecretString"):
        flask_config.load_app_secrets(ProductionConfig)


@pytest.mark.parametrize("env", DEPLOYED_ENVS)
def test_deployed_environments_require_the_secret_id(app_secret, monkeypatch, env):
    """Without SECRET_ID_APP a deployed app does not start, env vars or not."""
    monkeypatch.setattr(flask_config.Config, "APP_SECRET_ID", None)
    monkeypatch.setenv("SECRET_KEY", "jwt-from-env")

    with pytest.raises(RuntimeError, match="SECRET_ID_APP is not set"):
        flask_config.load_app_secrets(get_config(env))

    assert _app_secret_reads(app_secret) == []


def test_deployed_environments_require_a_secret_key_in_the_secret(
    app_secret, monkeypatch
):
    """A secret without SECRET_KEY stops the app, even with one in the env:
    the JWTs would otherwise be signed with a placeholder anyone knows."""
    monkeypatch.delitem(SECRETS["test/app"], "SECRET_KEY")
    monkeypatch.setenv("SECRET_KEY", "jwt-from-env")

    with pytest.raises(RuntimeError, match="SECRET_KEY is missing"):
        flask_config.load_app_secrets(ProductionConfig)


def test_deployed_names_cache_secret_falls_back_to_the_secret_key(app_secret):
    """Without NAMES_CACHE_SECRET in the secret, it is the secret's SECRET_KEY."""
    flask_config.load_app_secrets(ProductionConfig)

    assert flask_config.Config.NAMES_CACHE_SECRET == "jwt-from-secret"


def test_deployed_names_cache_secret_from_the_secret(app_secret, monkeypatch):
    """A NAMES_CACHE_SECRET in the secret is used apart from SECRET_KEY."""
    monkeypatch.setitem(SECRETS["test/app"], "NAMES_CACHE_SECRET", "names-from-secret")

    flask_config.load_app_secrets(ProductionConfig)

    assert flask_config.Config.NAMES_CACHE_SECRET == "names-from-secret"


def test_create_app_reads_the_app_secret_once(app_secret):
    """The production app signs its JWTs and sends mail with the secret's
    values; the app secret is read once, beside the two database secrets."""
    app = create_app(NoHarmENV.PRODUCTION.value)

    assert app.config["JWT_SECRET_KEY"] == "jwt-from-secret"
    assert app.config["MAIL_PASSWORD"] == "mail-from-secret"
    assert _app_secret_reads(app_secret).count("test/app") == 1


def test_create_app_does_not_start_without_the_app_secret(app_secret, monkeypatch):
    """A production app with no SECRET_ID_APP fails at startup, not on the
    first request that needs a secret."""
    monkeypatch.setattr(flask_config.Config, "APP_SECRET_ID", None)

    with pytest.raises(RuntimeError, match="SECRET_ID_APP is not set"):
        create_app(NoHarmENV.PRODUCTION.value)


def test_unknown_keys_are_logged_by_name_only(app_secret, monkeypatch, caplog):
    """A key this version does not read is a warning (it may be read by the
    next deploy), and its value never reaches the log."""
    monkeypatch.setitem(SECRETS["test/app"], "FUTURE_API_KEY", "not-logged-value")

    flask_config.load_app_secrets(ProductionConfig)

    assert "FUTURE_API_KEY" in caplog.text
    assert "not-logged-value" not in caplog.text


# development: the env, and the secret on top when set


def test_development_without_a_secret_id_reads_the_env(app_secret, monkeypatch):
    """No SECRET_ID_APP: nothing is read, the env values stay, the placeholder
    SECRET_KEY included."""
    monkeypatch.setattr(flask_config.Config, "APP_SECRET_ID", None)
    monkeypatch.setattr(flask_config.Config, "SECRET_KEY", "secret_key")

    config = flask_config.app_secrets_config(DevelopmentConfig)

    assert _app_secret_reads(app_secret) == []
    assert config["JWT_SECRET_KEY"] == "secret_key"
    assert flask_config.Config.ENCRYPTION_KEY == "fernet-from-env"


def test_development_secret_replaces_the_env_values(app_secret):
    """With SECRET_ID_APP, a key in the secret replaces the env value; a key it
    lacks, or leaves empty, keeps it."""
    flask_config.load_app_secrets(DevelopmentConfig)

    assert flask_config.Config.SECRET_KEY == "jwt-from-secret"
    assert flask_config.Config.ENCRYPTION_KEY == "fernet-from-secret"
    assert flask_config.Config.ODOO_API_KEY == "odoo-from-env"
    assert flask_config.Config.MAIL_USERNAME == "fulano@example.com"


def test_development_names_cache_secret_follows_the_secret_key(app_secret):
    """Without NAMES_CACHE_SECRET anywhere, it follows the secret's SECRET_KEY,
    not the one resolved from the env on import."""
    flask_config.load_app_secrets(DevelopmentConfig)

    assert flask_config.Config.NAMES_CACHE_SECRET == "jwt-from-secret"


def test_development_names_cache_secret_from_the_env_is_kept(app_secret, monkeypatch):
    """A NAMES_CACHE_SECRET the env sets is not replaced by the fallback."""
    monkeypatch.setenv("NAMES_CACHE_SECRET", "names-from-env")
    monkeypatch.setattr(flask_config.Config, "NAMES_CACHE_SECRET", "names-from-env")

    flask_config.load_app_secrets(DevelopmentConfig)

    assert flask_config.Config.NAMES_CACHE_SECRET == "names-from-env"


# test: nothing


def test_test_config_never_reads_the_app_secret(app_secret):
    """Tests never call AWS, even with SECRET_ID_APP set."""
    flask_config.load_app_secrets(TestConfig)

    assert _app_secret_reads(app_secret) == []
    assert flask_config.Config.SECRET_KEY == "jwt-from-env"
