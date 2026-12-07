"""Unit tests for @rate_limited, the per-user rate limit of the authenticated
routes outside @api_endpoint (the /names routes).

The limiter's entry point (``rate_limit_service.check``) is replaced: the
counting itself is covered in tests/unit/test_rate_limit_service.py. Here:

* the request is counted against the budget the route names, by the user id
  of the JWT;
* a request over the limit gets the same 429 as an @api_endpoint route and
  never reaches the route;
* a request within the limit gets the route's own answer, untouched.
"""

import json
from unittest.mock import MagicMock, patch

from decorators import rate_limit_decorator
from decorators.rate_limit_decorator import rate_limited
from exception.rate_limit_error import RateLimitError
from mobile import app
from models.enums import RateLimitBudgetEnum
from utils import status


def _user(id=42, schema="demo"):
    """Build the user the decorator resolves from the JWT identity."""
    user = MagicMock()
    user.id = id
    user.schema = schema
    return user


def _run(handler, *, check=None, path="/names/1", method="GET"):
    """Call a decorated handler with the JWT user and the limiter mocked.

    Returns ``(result, check, logger)``.
    """
    check = check if check is not None else MagicMock()

    with (
        app.test_request_context(path=path, method=method),
        patch.object(rate_limit_decorator, "get_jwt_identity", return_value="42"),
        patch.object(rate_limit_decorator, "User") as mock_user_cls,
        patch.object(rate_limit_decorator.rate_limit_service, "check", check),
        patch.object(rate_limit_decorator.logger, "backend_logger") as mock_logger,
    ):
        mock_user_cls.find.return_value = _user()
        result = handler()

    return result, check, mock_logger


def _over_the_limit():
    """The error the limiter raises for a user over the budget's limit."""
    return RateLimitError(retry_after=9, limit=800, count=801, budget="names")


def test_the_request_counts_against_the_budget_of_the_route():
    """Counted by the user id of the JWT, in the budget the route names."""

    @rate_limited(RateLimitBudgetEnum.NAMES)
    def handler():
        return {"status": "success"}, status.HTTP_200_OK

    _, check, _ = _run(handler)

    check.assert_called_once_with(user_id=42, budget=RateLimitBudgetEnum.NAMES)


def test_a_request_within_the_limit_gets_the_route_answer():
    """The route's own body and status pass through untouched."""

    @rate_limited(RateLimitBudgetEnum.NAMES)
    def handler():
        return [{"idPatient": 1}], status.HTTP_200_OK

    result, _, _ = _run(handler)

    assert result == ([{"idPatient": 1}], status.HTTP_200_OK)


def test_a_request_over_the_limit_is_answered_with_429_and_the_wait():
    """The same answer as an @api_endpoint route: the frontend's contract."""
    calls = []

    @rate_limited(RateLimitBudgetEnum.NAMES)
    def handler():
        calls.append("handler")

    (body, http_status, headers), _, _ = _run(
        handler, check=MagicMock(side_effect=_over_the_limit())
    )

    assert calls == []
    assert http_status == status.HTTP_429_TOO_MANY_REQUESTS
    assert headers == {"Retry-After": "9"}
    assert body == {
        "status": "error",
        "message": "Muitas requisições em pouco tempo. "
        "Aguarde alguns segundos e tente novamente.",
        "code": "errors.tooManyRequests",
        "retryAfter": 9,
    }


def test_a_request_over_the_limit_is_logged_with_its_budget():
    """The ``rate_limited`` event is what the CloudWatch alarm counts."""

    @rate_limited(RateLimitBudgetEnum.NAMES)
    def handler():
        return None

    _, _, logger = _run(
        handler,
        check=MagicMock(side_effect=_over_the_limit()),
        path="/names",
        method="POST",
    )

    events = [json.loads(call.args[0]) for call in logger.warning.call_args_list]

    assert events == [
        {
            "event": "rate_limited",
            "path": "/names",
            "method": "POST",
            "schema": "demo",
            "user": 42,
            "budget": "names",
            "limit": 800,
            "count": 801,
        }
    ]
