"""Configuration module for the application."""

from datetime import timedelta
from os import getenv

from models.enums import NoHarmENV


class Config:
    """Configuration class for the application."""

    VERSION = "v6.95-beta"
    FRONTEND_VERSION = "5.1.6"
    ENV = getenv("ENV") or NoHarmENV.DEVELOPMENT.value
    SECRET_KEY = getenv("SECRET_KEY") or "secret_key"
    ENCRYPTION_KEY = getenv("ENCRYPTION_KEY") or None
    # derives the key of each browser's patient names cache; apart from
    # SECRET_KEY so one can be rotated without the other
    # (docs/agents/patient-names-cache.md)
    NAMES_CACHE_SECRET = getenv("NAMES_CACHE_SECRET") or SECRET_KEY
    API_KEY = getenv("API_KEY") or ""
    SELF_API_URL = getenv("SELF_API_URL") or ""
    APP_URL = getenv("APP_URL")
    APP_DOMAIN = getenv("APP_DOMAIN") or "localhost"
    # connection strings: a development opt-out of the secrets below, ignored elsewhere
    POTGRESQL_CONNECTION_STRING = getenv("POTGRESQL_CONNECTION_STRING") or None
    REPORT_CONNECTION_STRING = (
        getenv("REPORT_CONNECTION_STRING") or POTGRESQL_CONNECTION_STRING
    )
    # database credentials in AWS Secrets Manager (username, password, host, port)
    DB_SECRET_REGION = getenv("DB_SECRET_REGION") or "sa-east-1"
    DB_SECRET_ID = getenv("SECRET_ID_DB_API_USER") or "prod/homolog/api_user"
    DB_NAME = getenv("DB_NAME") or "postgres"
    REPORT_DB_SECRET_ID = (
        getenv("SECRET_ID_DB_REPORT") or "prod/replica/postgres-readonly"
    )
    REPORT_DB_NAME = getenv("REPORT_DB_NAME") or DB_NAME
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(
        minutes=int(getenv("JWT_ACCESS_TOKEN_EXPIRES", "20"))
    )
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(
        days=int(getenv("JWT_REFRESH_TOKEN_EXPIRES", "30"))
    )
    MAIL_USERNAME = getenv("MAIL_USERNAME") or "user@gmail.com"
    MAIL_PASSWORD = getenv("MAIL_PASSWORD") or "password"
    MAIL_SENDER = getenv("MAIL_SENDER") or "user@gmail.com"
    MAIL_HOST = getenv("MAIL_HOST") or "localhost"
    # base url used to build the links rendered inside email templates
    MAIL_TEMPLATE_HOST = (
        getenv("MAIL_TEMPLATE_HOST") or getenv("MAIL_HOST") or "localhost"
    )

    NIFI_BUCKET_NAME = getenv("NIFI_BUCKET_NAME") or ""
    NIFI_SQS_QUEUE_REGION = getenv("NIFI_SQS_QUEUE_REGION") or ""
    NIFI_LOG_GROUP_NAME = getenv("NIFI_LOG_GROUP_NAME") or ""

    CACHE_BUCKET_NAME = getenv("CACHE_BUCKET_NAME") or ""
    CACHE_BUCKET_ID = getenv("CACHE_BUCKET_ID") or ""
    CACHE_BUCKET_KEY = getenv("CACHE_BUCKET_KEY") or ""

    PRESCRIPTION_PRESENCE_TABLE_NAME = (
        getenv("PRESCRIPTION_PRESENCE_TABLE_NAME") or "noharm_prescription_presence"
    )

    ODOO_API_DB = getenv("ODOO_API_DB") or ""
    ODOO_API_KEY = getenv("ODOO_API_KEY") or ""
    ODOO_API_URL = getenv("ODOO_API_URL") or ""
    ODOO_API_USER = getenv("ODOO_API_USER") or ""

    OPEN_AI_API_ENDPOINT = getenv("OPEN_AI_API_ENDPOINT") or ""
    OPEN_AI_API_KEY = getenv("OPEN_AI_API_KEY") or ""
    OPEN_AI_API_VERSION = getenv("OPEN_AI_API_VERSION") or ""
    OPEN_AI_API_MODEL = getenv("OPEN_AI_API_MODEL") or ""

    MARITACA_API_KEY = getenv("MARITACA_API_KEY") or ""

    REDIS_HOST = getenv("REDIS_HOST") or ""
    REDIS_PORT = getenv("REDIS_PORT") or ""

    # per-user request rate limit (rate_limit_service): requests per user per
    # minute in each budget, 0 turns a budget off
    RATE_LIMIT_ENABLED = getenv("RATE_LIMIT_ENABLED", "true").lower() == "true"
    RATE_LIMIT_DEFAULT = int(getenv("RATE_LIMIT_DEFAULT", "200"))
    RATE_LIMIT_BULK = int(getenv("RATE_LIMIT_BULK", "600"))
    RATE_LIMIT_INTEGRATION = int(getenv("RATE_LIMIT_INTEGRATION", "300"))
    RATE_LIMIT_NAMES = int(getenv("RATE_LIMIT_NAMES", "800"))
    # the names budget only counts until this is true: above its limit it logs
    # rate_limit_exceeded_dry_run instead of refusing (no data yet to size it)
    RATE_LIMIT_NAMES_ENFORCE = (
        getenv("RATE_LIMIT_NAMES_ENFORCE", "false").lower() == "true"
    )
    # the limiter counts in a redis of its own, never in the cache one:
    # without a host the limiter is off. Development reads none of these: it
    # cannot reach that redis and counts in memory
    RATE_LIMIT_REDIS_HOST = getenv("RATE_LIMIT_REDIS_HOST") or ""
    RATE_LIMIT_REDIS_PORT = getenv("RATE_LIMIT_REDIS_PORT") or "6379"
    RATE_LIMIT_REDIS_SSL = getenv("RATE_LIMIT_REDIS_SSL", "true").lower() == "true"
    # true when the limiter's redis speaks the cluster protocol: ElastiCache
    # Serverless (production) supports no other client
    RATE_LIMIT_REDIS_CLUSTER = (
        getenv("RATE_LIMIT_REDIS_CLUSTER", "false").lower() == "true"
    )
    # seconds the limiter waits for redis before letting the request through
    RATE_LIMIT_REDIS_TIMEOUT = float(getenv("RATE_LIMIT_REDIS_TIMEOUT", "0.25"))

    SCORES_FUNCTION_NAME = getenv("SCORES_FUNCTION_NAME", "")
    BACKEND_FUNCTION_NAME = getenv("BACKEND_FUNCTION_NAME", "")

    PROTOCOL_AGENT_MODEL_ID = getenv(
        "PROTOCOL_AGENT_MODEL_ID", "us.anthropic.claude-sonnet-5-5"
    )
    PROTOCOL_AGENT_REGION = getenv("PROTOCOL_AGENT_REGION", "us-east-1")
    PROTOCOL_AGENT_MAX_TURNS = int(getenv("PROTOCOL_AGENT_MAX_TURNS", "8"))

    # the schema of the NoHarm team: a change made by one of its users is shown
    # as made by NoHarm, not by the person
    NOHARM_SCHEMA = getenv("NOHARM_SCHEMA") or "hsc_test"

    FEATURE_CONCILIATION_ALGORITHM = getenv("FEATURE_CONCILIATION_ALGORITHM", "FUZZY")
    # enable only after the onboarding/training app version is released
    FEATURE_USER_ONBOARDING = (
        getenv("FEATURE_USER_ONBOARDING", "false").lower() == "true"
    )
