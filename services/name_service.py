"""Service: name related operations with Strategy pattern for different service types"""

import base64
import hashlib
import hmac
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from urllib.parse import quote as _url_quote

import requests
from jwt import encode
from markupsafe import escape as _escape_html

from config import Config
from decorators.has_permission_decorator import has_permission
from exception.validation_error import ValidationError
from models.appendix import SchemaConfig
from models.enums import FeatureEnum, NoHarmENV
from models.main import User, db
from security.permission import Permission
from utils import aws, logger, status

TIMEOUT = 15
# Total budget for one multiple-names request. API Gateway cuts the Lambda off at
# ~29s, so the loop stops issuing upstream calls well before that and the caller
# gets whatever was resolved in time instead of a gateway timeout.
DEADLINE_SECONDS = 22
# Smallest timeout ever handed to `requests`; also the floor below which a new
# chunk is not attempted.
MIN_UPSTREAM_TIMEOUT = 1
# Defensive cap on the ids list accepted by POST /names.
MAX_MULTIPLE_IDS = 5000
MAX_SEARCH_RESULTS = 150
EXTRA_DATA_ALLOWED_KEYS = {"fone"}
# Labels of the two values derived for the browser's names cache. Changing one
# changes every derived value: the caches written before stop being readable
# and are fetched again (see docs/agents/patient-names-cache.md).
_CACHE_KEY_LABEL = "patient-names-cache-key:v1"
_CACHE_ID_LABEL = "patient-names-cache-id:v1"
# session features of a session that shows no patient name (a training
# recording, a maintainer presenting): it gets no key, so it cannot open the
# cache the same user filled in a session that does
_NO_NAMES_FEATURES = frozenset(
    {FeatureEnum.HIDE_NAMES.value, FeatureEnum.DISABLE_GETNAME.value}
)
# What a name lookup turns into a placeholder instead of raising: the upstream
# failing (network, timeout, OAuth token refused) or answering in an unexpected
# shape (non-JSON body, missing keys).
_LOOKUP_ERRORS = (
    requests.exceptions.RequestException,
    ValidationError,
    KeyError,
    TypeError,
    ValueError,
)


class NameServiceStrategy(ABC):
    """Abstract base class for name service strategies"""

    def __init__(self, config: dict, schema: str):
        self.config = config
        self.schema = schema

    @abstractmethod
    def get_single_name(self, id_patient: int) -> dict:
        """Get single patient name"""
        pass

    @abstractmethod
    def get_multiple_names(self, ids_list: list, deadline: float | None = None) -> list:
        """Get multiple patient names.

        ``deadline`` is a ``time.monotonic()`` timestamp; upstream calls must not
        use a timeout longer than what is left until it (see ``_timeout_until``).
        """
        pass

    @abstractmethod
    def search_by_name(self, search_term: str) -> list:
        """Search patients by name"""
        pass

    def _get_url(self) -> str:
        """Get appropriate URL based on environment"""
        url_dev = self.config["getname"].get("urlDev", None)
        url_prod = self.config["getname"].get("url", None)
        return (
            url_dev
            if Config.ENV == NoHarmENV.DEVELOPMENT.value and url_dev
            else url_prod
        )

    @staticmethod
    def _timeout_until(deadline: float | None) -> float:
        """Timeout for the next upstream call: TIMEOUT capped by the time left.

        ``requests`` applies the timeout per connect/read, not to the whole
        exchange, so a server trickling bytes can still overrun it; that is
        accepted and unchanged from before.
        """
        if deadline is None:
            return TIMEOUT
        return max(MIN_UPSTREAM_TIMEOUT, min(TIMEOUT, deadline - time.monotonic()))

    @staticmethod
    def _escape_str(value) -> str:
        """HTML-escape a string value from an external source."""
        if value is None:
            return ""
        return str(_escape_html(str(value)))

    def _create_error_response(self, id_patient: int) -> dict:
        """Create standard error response"""
        return {
            "status": "error",
            "idPatient": int(id_patient),
            "name": f"Paciente {str(int(id_patient))}",
        }


class DynamoDBNameService(NameServiceStrategy):
    """DynamoDB-based name service"""

    def _get_dynamo_resources(self):
        """Return (dynamodb resource, table_name) for reuse across methods."""
        dynamodb = aws.get_resource("dynamodb", region_name="sa-east-1")
        table_name = self.config["getname"]["token"]["url"].split(":")[1]
        return dynamodb, table_name

    def get_single_name(self, id_patient: int) -> dict:
        try:
            dynamodb, table_name = self._get_dynamo_resources()
            table = dynamodb.Table(table_name)  # type: ignore

            response = table.get_item(
                Key={
                    "schema_fkpessoa": str(id_patient),
                }
            )

            item = response.get("Item")

            if item:
                data = {
                    k: self._escape_str(v) if isinstance(v, str) else v
                    for k, v in item.items()
                    if k not in ("nome", "schema_fkpessoa")
                }
                return {
                    "status": "success",
                    "idPatient": int(id_patient),
                    "name": self._escape_str(item["nome"]),
                    "data": data if data else None,
                }

            return self._create_error_response(id_patient)

        except Exception as e:
            logger.backend_logger.error(
                f"DynamoDB error for patient {id_patient} in schema {self.schema}: {str(e)}",
                exc_info=True,
            )
            return self._create_error_response(id_patient)

    def get_multiple_names(self, ids_list: list, deadline: float | None = None) -> list:
        """Get multiple names from DynamoDB using batch_get_item (max 100 keys per request).

        ``deadline`` is accepted for interface parity but not applied: the boto3
        client is shared (``aws.get_resource`` is cached) and batch reads are fast.
        """
        if not ids_list:
            return []

        dynamodb, table_name = self._get_dynamo_resources()
        found_items: dict = {}

        try:
            unique_ids = list(dict.fromkeys(str(id_patient) for id_patient in ids_list))
            for i in range(0, len(unique_ids), 100):
                chunk = unique_ids[i : i + 100]
                request_items = {
                    table_name: {
                        "Keys": [{"schema_fkpessoa": id_str} for id_str in chunk]
                    }
                }

                while request_items:
                    response = dynamodb.batch_get_item(RequestItems=request_items)
                    for item in response["Responses"].get(table_name, []):
                        found_items[item["schema_fkpessoa"]] = item
                    request_items = response.get("UnprocessedKeys", {})

        except Exception as e:
            logger.backend_logger.error(
                f"DynamoDB batch_get_item error for schema {self.schema}: {str(e)}",
                exc_info=True,
            )

        names = []
        for id_patient in ids_list:
            item = found_items.get(str(id_patient))
            if item:
                data = {
                    k: self._escape_str(v) if isinstance(v, str) else v
                    for k, v in item.items()
                    if k not in ("nome", "schema_fkpessoa")
                }
                names.append(
                    {
                        "status": "success",
                        "idPatient": int(id_patient),
                        "name": self._escape_str(item["nome"]),
                        "data": data if data else None,
                    }
                )
            else:
                names.append(self._create_error_response(id_patient))

        return names

    def search_by_name(self, search_term: str) -> list:
        """Search not supported for DynamoDB"""
        logger.backend_logger.warning(
            f"Search not supported for DynamoDB service in schema {self.schema}"
        )
        return []

    def update_name(
        self, id_patient: int, name: str = None, extra_data: dict = None
    ) -> dict:
        """Update patient name and/or extra data fields in DynamoDB"""
        try:
            if extra_data:
                invalid_keys = set(extra_data.keys()) - EXTRA_DATA_ALLOWED_KEYS
                if invalid_keys:
                    raise ValidationError(
                        f"Invalid extra_data keys: {', '.join(sorted(invalid_keys))}",
                        "errors.invalidParam",
                        status.HTTP_400_BAD_REQUEST,
                    )

            dynamodb, table_name = self._get_dynamo_resources()
            table = dynamodb.Table(table_name)  # type: ignore

            update_parts = []
            expr_names = {}
            expr_values = {}

            if name is not None:
                update_parts.append("#nome = :nome")
                expr_names["#nome"] = "nome"
                expr_values[":nome"] = name

            if extra_data:
                for idx, (key, value) in enumerate(extra_data.items()):
                    name_placeholder = f"#k{idx}"
                    val_placeholder = f":v{idx}"
                    update_parts.append(f"{name_placeholder} = {val_placeholder}")
                    expr_names[name_placeholder] = key
                    expr_values[val_placeholder] = value

            if not update_parts:
                raise ValueError("No fields to update")

            table.update_item(
                Key={"schema_fkpessoa": str(id_patient)},
                UpdateExpression="SET " + ", ".join(update_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
            )

            return {"status": "success", "idPatient": int(id_patient)}

        except Exception as e:
            logger.backend_logger.error(
                f"DynamoDB update error for patient {id_patient} in schema {self.schema}: {str(e)}",
                exc_info=True,
            )
            return self._create_error_response(id_patient)


class NHInternalNameService(NameServiceStrategy):
    """NoHarm internal name service (with JWT token)"""

    def _get_token(self) -> str:
        """Generate internal JWT token"""
        params = self.config["getname"]["token"]["params"]
        token = encode(
            payload={
                "exp": datetime.now(tz=timezone.utc) + timedelta(minutes=2),
                "iss": "noharm",
            },
            key=params["client_secret"],
        )
        return token

    def get_single_name(self, id_patient: int) -> dict:
        url = self._get_url()
        url += f"patient-name/{int(id_patient)}"
        params = dict(self.config["getname"]["params"])
        token = self._get_token()

        try:
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                verify=False,
                timeout=TIMEOUT,
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                return {
                    "status": "success",
                    "idPatient": data["idPatient"],
                    "name": self._escape_str(data["name"]),
                    "data": data.get("data"),
                }

            logger.backend_logger.warning(
                f"NH Internal service warning: {response.status_code} for schema {self.schema}"
            )
            logger.backend_logger.warning(f"URL: {url}, Params: {params}")

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"NH Internal service request error for schema {self.schema}: {str(e)}"
            )

        return self._create_error_response(id_patient)

    def get_multiple_names(self, ids_list: list, deadline: float | None = None) -> list:
        url = self._get_url()
        url += "patient-name/multiple"
        token = self._get_token()
        params = dict(
            self.config["getname"]["params"],
            **{"patients": [str(id) for id in ids_list]},
        )

        names = []
        found = []

        try:
            response = requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json=params,
                verify=False,
                timeout=self._timeout_until(deadline),
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                for p in data:
                    found.append(str(p["idPatient"]))
                    names.append(
                        {
                            "status": "success",
                            "idPatient": p["idPatient"],
                            "name": self._escape_str(p["name"]),
                        }
                    )
            else:
                logger.backend_logger.warning(
                    f"NH Internal multiple service warning: {response.status_code} for schema {self.schema}"
                )

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"NH Internal multiple service request warning for schema {self.schema}: {str(e)}"
            )

        # Add error responses for not found patients
        for id_patient in ids_list:
            if str(id_patient) not in found:
                names.append(self._create_error_response(id_patient))

        return names

    def search_by_name(self, search_term: str) -> list:
        url = self._get_url()
        url += f"search-name/{_url_quote(search_term, safe='')}"
        params = dict(self.config["getname"]["params"])
        token = self._get_token()

        try:
            response = requests.get(
                url,
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=20,
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                results = []
                for p in data["results"][:MAX_SEARCH_RESULTS]:
                    results.append(
                        {
                            "name": self._escape_str(p["name"]),
                            "idPatient": p["idPatient"],
                            "birthdate": self._escape_str(p["dtnascimento"]),
                            "number": self._escape_str(p["cpf"]),
                        }
                    )
                return sorted(results, key=lambda d: d["name"])

            if response.status_code != status.HTTP_404_NOT_FOUND:
                logger.backend_logger.warning(
                    f"NH Internal search warning: {response.status_code} for schema {self.schema}"
                )

        except requests.exceptions.RequestException as e:
            logger.backend_logger.warning(
                f"NH Internal search request warning for schema {self.schema}: {str(e)}"
            )

        return []


class ExternalNameService(NameServiceStrategy):
    """External name service (with OAuth token)"""

    _token: str | None = None

    def _get_token(self, deadline: float | None = None) -> str:
        """Get OAuth token from external service.

        The token is memoised on the instance so a multiple-names request that
        spans several chunks pays for one token round-trip, not one per chunk.
        A new instance is created per HTTP request, so it is never reused past
        its short lifetime.
        """
        if self._token:
            return self._token

        token_url = self.config["getname"]["token"]["url"]
        params = self.config["getname"]["token"]["params"]

        response = requests.post(
            url=token_url,
            data=params,
            verify=False,
            timeout=self._timeout_until(deadline),
        )

        if response.status_code != status.HTTP_200_OK:
            raise ValidationError(
                "Token inválido",
                "errors.unauthorizedUser",
                response.status_code,
            )

        token_data = response.json()
        self._token = token_data["access_token"]
        return self._token

    def get_single_name(self, id_patient: int) -> dict:
        url = self._get_url()
        auth_prefix = self.config["getname"].get("authPrefix", "")
        params = dict(self.config["getname"]["params"], **{"cd_paciente": id_patient})

        try:
            token = self._get_token()
            response = requests.get(
                url,
                headers={"Authorization": f"{auth_prefix}{token}"},
                params=params,
                verify=False,
                timeout=TIMEOUT,
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                if len(data["data"]) > 0:
                    patient = data["data"][0]
                    return {
                        "status": "success",
                        "idPatient": patient["idPatient"],
                        "name": self._escape_str(patient["name"]),
                    }

            logger.backend_logger.warning(
                f"External service warning: {response.status_code} for schema {self.schema}"
            )
            logger.backend_logger.warning(f"URL: {url}, Params: {params}")

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"External service request warning for schema {self.schema}: {str(e)}"
            )

        return self._create_error_response(id_patient)

    def get_multiple_names(self, ids_list: list, deadline: float | None = None) -> list:
        url = self._get_url()
        auth_prefix = self.config["getname"].get("authPrefix", "")
        params = dict(
            self.config["getname"]["params"],
            **{"cd_paciente": " ".join(str(id) for id in ids_list)},
        )

        names = []
        found = []

        try:
            # the token call fails like the data call: placeholders, not an exception
            token = self._get_token(deadline=deadline)
            response = requests.get(
                url,
                headers={"Authorization": f"{auth_prefix}{token}"},
                params=params,
                verify=False,
                timeout=self._timeout_until(deadline),
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                for p in data["data"]:
                    found.append(str(p["idPatient"]))
                    names.append(
                        {
                            "status": "success",
                            "idPatient": p["idPatient"],
                            "name": self._escape_str(p["name"]),
                        }
                    )
            else:
                logger.backend_logger.warning(
                    f"External multiple service warning: {response.status_code} for schema {self.schema}"
                )

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"External multiple service request warning for schema {self.schema}: {str(e)}"
            )

        # Add error responses for not found patients
        for id_patient in ids_list:
            if str(id_patient) not in found:
                names.append(self._create_error_response(id_patient))

        return names

    def search_by_name(self, search_term: str) -> list:
        """Search not typically supported for external services"""
        logger.backend_logger.warning(
            f"Search not supported for external service in schema {self.schema}"
        )
        return []


class GetNameProxyService(ExternalNameService):
    """Name service for proxy-based access (no token generation required)"""

    def get_single_name(self, id_patient: int) -> dict:
        url = self._get_url()
        params = dict(self.config["getname"]["params"], **{"cd_paciente": id_patient})
        api_key = self.config["getname"].get("xapikey", "")

        try:
            response = requests.get(
                url,
                headers={"X-API-Key": api_key},
                params=params,
                verify=False,
                timeout=TIMEOUT,
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                if len(data["data"]) > 0:
                    patient = data["data"][0]
                    return {
                        "status": "success",
                        "idPatient": patient["idPatient"],
                        "name": self._escape_str(patient["name"]),
                    }

            logger.backend_logger.warning(
                f"Proxy service warning: {response.status_code} for schema {self.schema}"
            )
            logger.backend_logger.warning(f"URL: {url}, Params: {params}")

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"Proxy service request warning for schema {self.schema}: {str(e)}"
            )

        return self._create_error_response(id_patient)

    def get_multiple_names(self, ids_list: list, deadline: float | None = None) -> list:
        url = self._get_url()
        params = dict(
            self.config["getname"]["params"],
            **{"cd_paciente": " ".join(str(id) for id in ids_list)},
        )
        api_key = self.config["getname"].get("xapikey", "")
        names = []
        found = []

        try:
            response = requests.get(
                url,
                headers={"X-API-Key": api_key},
                params=params,
                verify=False,
                timeout=self._timeout_until(deadline),
            )

            if response.status_code == status.HTTP_200_OK:
                data = response.json()
                for p in data["data"]:
                    found.append(str(p["idPatient"]))
                    names.append(
                        {
                            "status": "success",
                            "idPatient": p["idPatient"],
                            "name": self._escape_str(p["name"]),
                        }
                    )
            else:
                logger.backend_logger.warning(
                    f"Proxy multiple service warning: {response.status_code} for schema {self.schema}"
                )

        except _LOOKUP_ERRORS as e:
            logger.backend_logger.warning(
                f"Proxy multiple service request warning for schema {self.schema}: {str(e)}"
            )

        for id_patient in ids_list:
            if str(id_patient) not in found:
                names.append(self._create_error_response(id_patient))

        return names


class NameServiceFactory:
    """Factory to create appropriate name service strategy"""

    @staticmethod
    def create_service(config: dict, schema: str) -> NameServiceStrategy:
        """Create appropriate service based on config"""

        # Determine service type
        token_url = config["getname"].get("token", {}).get("url", "")
        is_internal = config["getname"].get("internal", False)
        getname_type = config["getname"].get("type", "default")

        if token_url.startswith("dy"):
            return DynamoDBNameService(config, schema)
        elif is_internal:
            return NHInternalNameService(config, schema)
        elif getname_type == "getname-proxy":
            return GetNameProxyService(config, schema)
        else:
            return ExternalNameService(config, schema)


# Public API functions


def _get_config(user: User) -> dict:
    """Get name service configuration for user's schema"""
    schema_config = (
        db.session.query(SchemaConfig)
        .filter(SchemaConfig.schemaName == user.schema)
        .first()
    )

    if (
        not schema_config
        or schema_config.config is None
        or "getname" not in schema_config.config
    ):
        raise ValidationError(
            "Getname sem configuração",
            "errors.invalid",
            status.HTTP_400_BAD_REQUEST,
        )

    return schema_config.config


def get_patient_name(id_patient: int, user: User) -> dict:
    """Get single patient name using appropriate service"""
    config = _get_config(user)
    service = NameServiceFactory.create_service(config, user.schema)
    return service.get_single_name(id_patient)


def get_multiple_patient_names(ids_list: list, user: User) -> list:
    """Get multiple patient names using appropriate service"""
    config = _get_config(user)
    service = NameServiceFactory.create_service(config, user.schema)

    chunk_size = config["getname"].get("chunk_size", 200)
    deadline = time.monotonic() + DEADLINE_SECONDS

    # Process in chunks, sequentially, until the time budget is spent. Ids whose
    # chunk was never attempted are omitted from the result (a placeholder would
    # mean "not found"); the frontend shows a reload control for them.
    names = []
    processed = 0

    for i in range(0, len(ids_list), chunk_size):
        if deadline - time.monotonic() <= MIN_UPSTREAM_TIMEOUT:
            break

        chunk = ids_list[i : i + chunk_size]
        names += service.get_multiple_names(chunk, deadline=deadline)
        processed += len(chunk)

    if processed < len(ids_list):
        logger.backend_logger.warning(
            f"names deadline reached for schema {user.schema}: "
            f"{len(ids_list) - processed} of {len(ids_list)} ids not processed"
        )

    return names


def search_patient_by_name(search_term: str, user: User) -> list:
    """Search patients by name using appropriate service"""
    config = _get_config(user)
    service = NameServiceFactory.create_service(config, user.schema)
    return service.search_by_name(search_term)


@has_permission(Permission.WRITE_NAME)
def update_patient_name(
    id_patient: int, name: str, extra_data: dict, user: User
) -> dict:
    """Update patient name record in DynamoDB (DynamoDB clients only)"""
    config = _get_config(user)

    token_url = config["getname"].get("token", {}).get("url", "")
    if not token_url.startswith("dy"):
        raise ValidationError(
            "Update not supported for this service type",
            "errors.invalid",
            status.HTTP_400_BAD_REQUEST,
        )

    service = DynamoDBNameService(config, user.schema)
    return service.update_name(id_patient=id_patient, name=name, extra_data=extra_data)


def generate_internal_token(user: User) -> str:
    """Generate internal JWT token for authentication"""
    return generate_schema_token(schema=user.schema)


def generate_schema_token(schema: str, seconds: int = 120) -> str:
    """Short-lived JWT accepted by the getname of a schema (type "auth"),
    signed with the secret of the schema's getname config"""
    schema_config = (
        db.session.query(SchemaConfig).filter(SchemaConfig.schemaName == schema).first()
    )

    if not schema_config or not schema_config.config:
        raise ValidationError(
            "Invalid configuration",
            "errors.unauthorizedUser",
            status.HTTP_400_BAD_REQUEST,
        )

    getname_config = schema_config.config.get("getname", {})
    key = getname_config.get("secret", "")

    if not key:
        raise ValidationError(
            "Invalid key",
            "errors.unauthorizedUser",
            status.HTTP_400_BAD_REQUEST,
        )

    token = encode(
        payload={
            "exp": datetime.now(tz=timezone.utc) + timedelta(seconds=seconds),
            "iss": "noharm",
        },
        key=key,
    )

    return token


def _derive_cache_value(label: str, user_id: int, schema: str) -> bytes:
    """HMAC-SHA256 of the names cache secret over a label, the user and the
    schema"""
    message = f"{label}:{user_id}:{schema}".encode("utf-8")
    secret = Config.NAMES_CACHE_SECRET.encode("utf-8")

    return hmac.new(secret, message, hashlib.sha256).digest()


def derive_cache_key(user_id: int, schema: str) -> dict:
    """Key the browser encrypts its patient names cache with, and the id it
    stores that cache under, for one user in one schema.

    Both are derived from a secret (``Config.NAMES_CACHE_SECRET``): nothing is
    stored, and the same user gets the same key at every login, so a cache
    written in one session is read in the next. Without a session the key
    cannot be had, and what the browser keeps on disk is unreadable.

    Not a permission check, and not the rule of who gets a key: that is
    ``session_cache_key``, which the login and ``get_cache_key`` go through.
    """
    key = _derive_cache_value(_CACHE_KEY_LABEL, user_id, schema)
    key_id = _derive_cache_value(_CACHE_ID_LABEL, user_id, schema)

    return {
        "key": base64.b64encode(key).decode("ascii"),
        "keyId": key_id.hex()[:32],
    }


def session_cache_key(user_id: int, schema: str, features: list[str]) -> dict | None:
    """The names cache key of a session, given its user, its schema and its
    session features (the ``features`` of the token's config), or None for a
    session that shows no patient name.

    The one rule of who gets a key, for the login and for ``get_cache_key``:
    a session they disagreed about would get a key in one and not in the other.
    """
    if _NO_NAMES_FEATURES.intersection(features or []):
        return None

    return derive_cache_key(user_id=user_id, schema=schema)


# any permission: whoever the login handed a key to gets it here too
@has_permission(*Permission)
def get_cache_key(user_context: User) -> dict | None:
    """The names cache key of the logged-in user, in the session's schema, or
    None when the session shows no patient name.

    The login already answers with it; this is for a browser that has a
    session but no longer the key (it is only ever kept in memory).
    """
    features = (user_context.config or {}).get("features", [])

    return session_cache_key(
        user_id=user_context.id, schema=user_context.schema, features=features
    )
