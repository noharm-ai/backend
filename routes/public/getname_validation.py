"""Route: getname validation page (public)"""

from flask import Blueprint, request

from decorators.public_endpoint_decorator import link_request, public_endpoint
from models.requests.getname_validation_request import GetnameValidationResultRequest
from services import getname_validation_service

app_getname_validation = Blueprint("app_getname_validation", __name__)


# The token comes in the body of a POST ({"token": ...}), never in the path: a
# path is written to access logs and browser telemetry, and the token opens the
# page to whoever reads it.
@app_getname_validation.route("/public/getname-validation/plan", methods=["POST"])
@public_endpoint
def get_validation():
    """What the validation link tests"""
    token, _ = link_request()

    return getname_validation_service.get_validation(token=token)


@app_getname_validation.route("/public/getname-validation/auth-token", methods=["POST"])
@public_endpoint
def get_auth_token():
    """Getname token for the lookup step of the test"""
    token, _ = link_request()

    return getname_validation_service.get_auth_token(token=token)


@app_getname_validation.route("/public/getname-validation/result", methods=["POST"])
@public_endpoint
def save_result():
    """Save the receipt of a run (the body: the token and the receipt) and
    register it on the support ticket"""
    token, body = link_request()

    return _save_result(token=token, body=body)


def _save_result(token: str, body: dict):
    """Save the receipt of a run under a link token"""
    return getname_validation_service.save_result(
        token=token,
        request_data=GetnameValidationResultRequest(**body),
        # the address Zappa derives for the request (as the login audit uses),
        # not the leftmost X-Forwarded-For entry, which the caller writes
        client_ip=request.remote_addr,
    )


# DEPRECATED - the token in the path. Served only while the frontend that
# calls them is still deployed (links already handed out keep working: the new
# page reads /validar-getname/<token> too, and calls the routes above). Remove
# once the frontend that posts the token is in production.
@app_getname_validation.route(
    "/public/getname-validation/<string:token>", methods=["GET"]
)
@public_endpoint
def get_validation_legacy(token: str):
    """What the validation link tests (deprecated: token in the path)"""
    return getname_validation_service.get_validation(token=token)


@app_getname_validation.route(
    "/public/getname-validation/<string:token>/auth-token", methods=["POST"]
)
@public_endpoint
def get_auth_token_legacy(token: str):
    """Getname token for the lookup step (deprecated: token in the path)"""
    return getname_validation_service.get_auth_token(token=token)


@app_getname_validation.route(
    "/public/getname-validation/<string:token>/result", methods=["POST"]
)
@public_endpoint
def save_result_legacy(token: str):
    """Save the receipt of a run (deprecated: token in the path)"""
    body = request.get_json(silent=True)

    # anything that is not a JSON object is an empty one: invalid, not a crash
    return _save_result(token=token, body=body if isinstance(body, dict) else {})
