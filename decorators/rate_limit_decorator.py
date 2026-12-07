"""Per-user rate limit for authenticated routes outside @api_endpoint, and the
429 answer both of them give (docs/agents/rate-limit.md)"""

import json
from functools import wraps

from flask import request
from flask_jwt_extended import get_jwt_identity

from exception.rate_limit_error import RateLimitError
from models.enums import RateLimitBudgetEnum
from models.main import User
from services import rate_limit_service
from utils import logger, status


def too_many_requests(error: RateLimitError, user: User):
    """Log a refused request and build its 429 answer.

    ⚠ The body (``errors.tooManyRequests``, ``retryAfter``) and the
    ``Retry-After`` header are a contract with the frontend: every route over
    its limit answers exactly this.
    """
    logger.backend_logger.warning(
        json.dumps(
            {
                "event": "rate_limited",
                "path": request.path,
                "method": request.method,
                "schema": user.schema,
                "user": user.id,
                "budget": error.budget,
                "limit": error.limit,
                "count": error.count,
            }
        )
    )

    return (
        {
            "status": "error",
            "message": "Muitas requisições em pouco tempo. "
            "Aguarde alguns segundos e tente novamente.",
            "code": "errors.tooManyRequests",
            "retryAfter": error.retry_after,
        },
        status.HTTP_429_TOO_MANY_REQUESTS,
        {"Retry-After": str(error.retry_after)},
    )


def rate_limited(budget: RateLimitBudgetEnum):
    """Count the request of the logged user against ``budget`` and answer 429
    above its limit, before the route runs.

    For the authenticated routes that do not go through @api_endpoint (which
    counts by itself). It reads the user from the verified JWT, so it goes
    below ``@jwt_required()``:

        @app.route(...)
        @jwt_required()
        @rate_limited(RateLimitBudgetEnum.NAMES)
        def route(): ...

    It makes no query, and a failure of the limiter never blocks the request.
    """

    def wrapper(f):
        """Wrap the route ``f`` with the count of its budget."""

        @wraps(f)
        def decorator_f(*args, **kwargs):
            """Count the request, then run the route or answer 429."""
            user = User.find(get_jwt_identity())

            try:
                rate_limit_service.check(user_id=user.id, budget=budget)
            except RateLimitError as error:
                return too_many_requests(error=error, user=user)

            return f(*args, **kwargs)

        return decorator_f

    return wrapper
