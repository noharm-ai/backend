"""Route: getname validation page (public)"""

from flask import Blueprint, request

from decorators.public_endpoint_decorator import public_endpoint
from models.requests.getname_validation_request import GetnameValidationResultRequest
from services import getname_validation_service

app_getname_validation = Blueprint("app_getname_validation", __name__)


@app_getname_validation.route(
    "/public/getname-validation/<string:token>", methods=["GET"]
)
@public_endpoint
def get_validation(token: str):
    """What the validation link tests"""
    return getname_validation_service.get_validation(token=token)


@app_getname_validation.route(
    "/public/getname-validation/<string:token>/auth-token", methods=["POST"]
)
@public_endpoint
def get_auth_token(token: str):
    """Getname token for the lookup step of the test"""
    return getname_validation_service.get_auth_token(token=token)


@app_getname_validation.route(
    "/public/getname-validation/<string:token>/result", methods=["POST"]
)
@public_endpoint
def save_result(token: str):
    """Save the receipt of a run and register it on the support ticket"""
    body = request.get_json(silent=True)

    return getname_validation_service.save_result(
        token=token,
        # anything that is not a JSON object is an empty one: invalid, not a crash
        request_data=GetnameValidationResultRequest(
            **(body if isinstance(body, dict) else {})
        ),
        # the address Zappa derives for the request (as the login audit uses),
        # not the leftmost X-Forwarded-For entry, which the caller writes
        client_ip=request.remote_addr,
    )
