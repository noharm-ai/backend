"""Integration tests for the per-user rate limit, through the real routes.

The counting itself is unit tested (tests/unit/test_rate_limit_service.py): the
limiter is off in the test environment, which has no redis. Here the limiter's
entry point is replaced, to assert what a client of the API sees:

* the 429 answer of a request over the limit: envelope, wait and header;
* which budget each of the routes with a budget of their own counts against;
* the /names routes, outside @api_endpoint, counted by @rate_limited.
"""

from unittest.mock import patch

import pytest

from decorators import api_endpoint_decorator, rate_limit_decorator
from exception.rate_limit_error import RateLimitError
from models.enums import RateLimitBudgetEnum


def test_a_request_over_the_limit_gets_429_with_the_wait(client, analyst_headers):
    """POST /prescriptions over the limit [429 TOO MANY REQUESTS]"""
    refusal = RateLimitError(retry_after=23, limit=200, count=201, budget="default")

    with patch.object(
        api_endpoint_decorator.rate_limit_service, "check", side_effect=refusal
    ):
        response = client.post("/prescriptions", json={}, headers=analyst_headers)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "23"
    assert response.get_json() == {
        "status": "error",
        "message": "Muitas requisições em pouco tempo. "
        "Aguarde alguns segundos e tente novamente.",
        "code": "errors.tooManyRequests",
        "retryAfter": 23,
    }


def test_a_request_within_the_limit_is_counted_by_user(client, analyst_headers):
    """POST /prescriptions counts against the default budget of the logged user"""
    with patch.object(api_endpoint_decorator.rate_limit_service, "check") as check:
        response = client.post("/prescriptions", json={}, headers=analyst_headers)

    assert response.status_code == 200
    check.assert_called_once()
    assert check.call_args.kwargs["budget"] == RateLimitBudgetEnum.DEFAULT
    assert isinstance(check.call_args.kwargs["user_id"], int)


@pytest.mark.parametrize(
    "method, path, budget",
    [
        ("post", "/prescriptions/status", RateLimitBudgetEnum.BULK),
        ("get", "/intervention/outcome-data", RateLimitBudgetEnum.BULK),
        ("post", "/intervention/set-outcome", RateLimitBudgetEnum.BULK),
        ("post", "/static/prescriptions/status", RateLimitBudgetEnum.INTEGRATION),
    ],
)
def test_routes_with_a_budget_of_their_own(
    client, analyst_headers, method, path, budget
):
    """The bulk actions of the frontend and the integration route are counted
    apart from the default budget, whatever the request ends up answering"""
    refusal = RateLimitError(retry_after=1, limit=1, count=2, budget=budget.value)

    with patch.object(
        api_endpoint_decorator.rate_limit_service, "check", side_effect=refusal
    ) as check:
        kwargs = {"json": {}} if method == "post" else {}
        response = getattr(client, method)(path, headers=analyst_headers, **kwargs)

    assert response.status_code == 429
    assert check.call_args.kwargs["budget"] == budget


NAMES_ROUTES = [
    ("get", "/names/1"),
    ("post", "/names"),
    ("get", "/names/auth-token"),
    ("get", "/names/search/fulano"),
]


@pytest.mark.parametrize("method, path", NAMES_ROUTES)
def test_names_routes_over_the_limit_get_429(client, analyst_headers, method, path):
    """The /names routes count against the names budget and, over its limit,
    answer the same 429 as every other route, without resolving any name"""
    refusal = RateLimitError(retry_after=11, limit=800, count=801, budget="names")

    with (
        patch.object(
            rate_limit_decorator.rate_limit_service, "check", side_effect=refusal
        ) as check,
        patch("routes.names.name_service") as name_service,
    ):
        kwargs = {"json": {"patients": [1]}} if method == "post" else {}
        response = getattr(client, method)(path, headers=analyst_headers, **kwargs)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "11"
    assert response.get_json() == {
        "status": "error",
        "message": "Muitas requisições em pouco tempo. "
        "Aguarde alguns segundos e tente novamente.",
        "code": "errors.tooManyRequests",
        "retryAfter": 11,
    }
    check.assert_called_once()
    assert check.call_args.kwargs["budget"] == RateLimitBudgetEnum.NAMES
    assert isinstance(check.call_args.kwargs["user_id"], int)
    assert name_service.mock_calls == []


def test_names_routes_still_require_a_login(client):
    """The JWT is verified before the request is counted: no login, 401"""
    with patch.object(rate_limit_decorator.rate_limit_service, "check") as check:
        response = client.get("/names/1")

    assert response.status_code == 401
    check.assert_not_called()
