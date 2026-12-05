"""Route: training certificate confirmation (public)"""

from flask import Blueprint

from decorators.public_endpoint_decorator import public_endpoint
from services import training_service

app_certificate = Blueprint("app_certificate", __name__)


# The code in the path is the one printed on the certificate: whoever holds the
# paper already has it, and the answer only confirms it (training_service
# .validate_certificate), so it is not a secret a log could leak.
@app_certificate.route("/public/certificate/<string:code>", methods=["GET"])
@public_endpoint
def validate_certificate(code: str):
    """Confirm that a printed certificate is genuine"""
    return training_service.validate_certificate(validation_code=code)
