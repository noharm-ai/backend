"""Decorator for the few endpoints reachable without authentication"""

from functools import wraps

from flask import request
from pydantic import ValidationError as PydanticValidationError

from exception.validation_error import ValidationError
from models.main import db
from utils import logger, sessionutils, status


def link_request() -> tuple[str, dict]:
    """The link token of a public page's request and the rest of its JSON body.

    The page reads the token from the fragment of its address (``#<token>``),
    which the browser never sends anywhere, and posts it in the body
    (``{"token": ...}``): never in the path, which ends up in access logs and in
    browser telemetry (CloudWatch RUM), and not in a custom header, which the
    API gateway does not let through. A body that is not a JSON object is an
    empty one: no token, an invalid link, never a crash."""
    body = request.get_json(silent=True)
    body = dict(body) if isinstance(body, dict) else {}
    token = body.pop("token", "")

    return (token if isinstance(token, str) else ""), body


def public_endpoint(f):
    """PUBLIC - no authentication: what the route receives (a link token
    posted in the JSON body, read by ``link_request``; a printed code) is its
    only credential. Never a token in the path: see ``link_request``.

    @api_endpoint has no public mode: it always verifies a JWT, sets the
    schema of the logged user and demands that a permission check ran. A route
    for someone who has no login uses this instead, in routes/public/ and
    under the /public/ prefix, so "what is reachable anonymously" is one folder
    (tests/unit/test_public_routes.py holds the three together). The services
    it calls carry no @has_permission (there is no user to check): they answer
    for what the credential opens, and for nothing else.
    """

    @wraps(f)
    def decorated(*args, **kwargs):
        """Answer with the endpoint's result, or with the error it raised"""
        try:
            result = f(*args, **kwargs)
        except ValidationError as e:
            _discard_session()
            return {"status": "error", "message": str(e), "code": e.code}, e.httpStatus
        except PydanticValidationError:
            _discard_session()
            return {
                "status": "error",
                "message": "Parâmetros inválidos",
            }, status.HTTP_400_BAD_REQUEST
        except Exception as e:  # pylint: disable=broad-exception-caught
            _discard_session()
            logger.backend_logger.exception(str(e))
            return {
                "status": "error",
                "message": "Ocorreu um erro inesperado",
            }, status.HTTP_500_INTERNAL_SERVER_ERROR

        # commits and, on an endpoint anyone can hit, closes and removes the session
        return sessionutils.tryCommit(db, result)

    # read by tests/unit/test_public_routes.py: public routes live in
    # routes/public/, and only there
    decorated.is_public_endpoint = True

    return decorated


def _discard_session():
    """Roll back and release the session of a request that failed"""
    db.session.rollback()
    db.session.close()
    db.session.remove()
