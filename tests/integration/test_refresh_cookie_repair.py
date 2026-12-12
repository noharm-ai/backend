"""Tests: repair of a corrupted refresh token cookie (app/handlers.py)

Some browsers ended up sending the refresh token cookie with more than one
value joined by a comma (``refresh_token_cookie=<token>,<other>``), which no
JWT decoder accepts, so the user was logged out at every refresh. A
``before_request`` hook (``fix_corrupted_cookies``) keeps only the value before
the first comma and logs a warning, so the refresh succeeds with the token the
browser stored first.

The token is set as a cookie on the test client, on the path the login scopes
it to, and sent to the only route that reads it from a cookie
(``POST /refresh-token``).
"""

import json
from unittest import mock

import pytest
from flask_jwt_extended import create_refresh_token
from sqlalchemy import text

from mobile import app
from security.role import Role
from tests.conftest import session, session_commit
from utils import logger, status

_USER_ID = 99012
_USER_EMAIL = "testrefreshcookie@example.com"
_CONFIG = {"roles": [Role.PRESCRIPTION_ANALYST.value], "features": []}

_REPAIR_WARNING = "fix corrupted refresh token cookie"


@pytest.fixture(scope="module", autouse=True)
def cookie_user(clean_test_artifacts):  # noqa: ARG001
    """An active user of the demo schema the refresh tokens are minted for"""
    session.execute(
        text(
            "INSERT INTO public.usuario"
            "  (idusuario, nome, email, senha, schema, fkusuario, config, ativo)"
            " VALUES"
            "  (:id, 'Fulano Beltrano', :email,"
            "   public.crypt('IrrelevantPass1', public.gen_salt('bf', 8)),"
            "   'demo', :external, CAST(:config AS json), true)"
            " ON CONFLICT (idusuario) DO UPDATE SET"
            "   email = EXCLUDED.email, schema = EXCLUDED.schema,"
            "   fkusuario = EXCLUDED.fkusuario, config = EXCLUDED.config, ativo = true"
        ),
        {
            "id": _USER_ID,
            "email": _USER_EMAIL,
            "external": str(_USER_ID),
            "config": json.dumps(_CONFIG),
        },
    )
    session_commit()

    yield

    session.execute(
        text("DELETE FROM public.usuario WHERE idusuario = :id"), {"id": _USER_ID}
    )
    session_commit()


def _refresh_token() -> str:
    """A valid refresh token, with the claims a login sets"""
    with app.app_context():
        return create_refresh_token(
            identity=str(_USER_ID),
            additional_claims={"schema": "demo", "config": _CONFIG},
        )


_COOKIE = "refresh_token_cookie"
_COOKIE_PATH = "/refresh-token"


@pytest.fixture(autouse=True)
def clear_cookie(client):
    """The test client keeps its cookies: none leaks into the next test"""
    yield
    client.delete_cookie(_COOKIE, path=_COOKIE_PATH)


def _post_with_cookie(client, cookie_value: str):
    """POST /refresh-token sending the refresh token only as a cookie"""
    client.set_cookie(_COOKIE, cookie_value, path=_COOKIE_PATH)

    return client.post("/refresh-token")


def _repair_warnings(warning: mock.Mock) -> list:
    """The calls of the logger that reported a repaired cookie"""
    return [c for c in warning.call_args_list if c.args == (_REPAIR_WARNING,)]


def test_a_clean_cookie_refreshes_without_repair(client):
    """A cookie holding one token works and is left as it came"""
    with mock.patch.object(logger.backend_logger, "warning") as warning:
        response = _post_with_cookie(client, _refresh_token())

    assert response.status_code == status.HTTP_200_OK
    assert json.loads(response.data)["access_token"]
    assert _repair_warnings(warning) == []


def test_a_corrupted_cookie_is_repaired_with_its_first_value(client):
    """``<token>,<garbage>`` refreshes with the token, and the repair is logged"""
    with mock.patch.object(logger.backend_logger, "warning") as warning:
        response = _post_with_cookie(client, f"{_refresh_token()},stale-value")

    assert response.status_code == status.HTTP_200_OK
    assert json.loads(response.data)["access_token"]
    assert len(_repair_warnings(warning)) == 1


def test_two_tokens_in_the_cookie_use_the_first(client):
    """Two valid tokens joined by a comma refresh with the first one"""
    token = _refresh_token()

    with mock.patch.object(logger.backend_logger, "warning") as warning:
        response = _post_with_cookie(client, f"{token},{token}")

    assert response.status_code == status.HTTP_200_OK
    assert len(_repair_warnings(warning)) == 1


def test_spaces_around_the_first_value_are_dropped(client):
    """The kept value is stripped, so ``<token> , x`` still decodes"""
    response = _post_with_cookie(client, f"{_refresh_token()} ,stale-value")

    assert response.status_code == status.HTTP_200_OK


def test_only_the_first_value_is_kept(client):
    """``<garbage>,<token>`` is not searched for a valid token: refused [401]"""
    with mock.patch.object(logger.backend_logger, "warning") as warning:
        response = _post_with_cookie(client, f"stale-value,{_refresh_token()}")

    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    assert json.loads(response.data)["code"] == "INVALID_TOKEN"
    # repaired first, then refused by the token check
    assert len(_repair_warnings(warning)) == 1


def test_requests_without_the_cookie_are_not_touched(client):
    """Other cookies, even with commas, are not repaired"""
    with mock.patch.object(logger.backend_logger, "warning") as warning:
        client.set_cookie("other_cookie", "a,b")
        response = client.get("/version")
        client.delete_cookie("other_cookie")

    assert response.status_code == status.HTTP_200_OK
    assert _repair_warnings(warning) == []
