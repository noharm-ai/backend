"""Route: names proxy"""

import re

from flask import Blueprint, after_this_request, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from decorators.api_endpoint_decorator import api_endpoint
from decorators.rate_limit_decorator import rate_limited
from models.enums import RateLimitBudgetEnum
from models.main import User, dbSession
from services import name_service
from utils import logger, status

_SEARCH_TERM_RE = re.compile(r"^[A-Za-zÀ-ÿ0-9 '\-]{1,100}$")

app_names = Blueprint("app_names", __name__)


@app_names.route("/names/<int:idPatient>", methods=["GET"])
@jwt_required()
@rate_limited(RateLimitBudgetEnum.NAMES)
def proxy_name(idPatient):
    """Proxy get single name"""
    user = User.find(get_jwt_identity())
    dbSession.setSchema(user.schema)

    try:
        response = name_service.get_patient_name(id_patient=idPatient, user=user)

        return response, status.HTTP_200_OK if response.get(
            "status"
        ) == "success" else status.HTTP_400_BAD_REQUEST
    except Exception as e:
        logger.backend_logger.warning(
            f"Warning getting patient name: {str(e)}", exc_info=True
        )
        return {
            "status": "error",
            "idPatient": int(idPatient),
            "name": f"Paciente {str(int(idPatient))}",
        }, status.HTTP_400_BAD_REQUEST


@app_names.route("/names", methods=["POST"])
@jwt_required()
@rate_limited(RateLimitBudgetEnum.NAMES)
def proxy_multiple():
    """Proxy get multiple names"""
    user = User.find(get_jwt_identity())
    dbSession.setSchema(user.schema)

    # a body that is not a JSON object, or patients that is not a list, is a
    # 400: it used to raise outside the try below and answer a 500
    data = request.get_json(silent=True)
    ids_list = data.get("patients", []) if isinstance(data, dict) else None

    if not isinstance(ids_list, list):
        return {
            "status": "error",
            "message": "Lista de pacientes inválida",
        }, status.HTTP_400_BAD_REQUEST

    if len(ids_list) > name_service.MAX_MULTIPLE_IDS:
        return {
            "status": "error",
            "message": "Lista de pacientes excede o limite",
        }, status.HTTP_400_BAD_REQUEST

    try:
        names = name_service.get_multiple_patient_names(ids_list=ids_list, user=user)
        return names, status.HTTP_200_OK
    except Exception as e:
        logger.backend_logger.warning(
            f"Warning getting multiple patient names: {str(e)}", exc_info=True
        )
        # ids are omitted, not answered with placeholders: a placeholder means
        # "not found", an omitted id is retried by the frontend
        return [], status.HTTP_200_OK


@app_names.route("/names/auth-token", methods=["GET"])
@jwt_required()
@rate_limited(RateLimitBudgetEnum.NAMES)
def auth_token():
    """Get internal token"""
    user = User.find(get_jwt_identity())
    dbSession.setSchema(user.schema)

    @after_this_request
    def no_store(response):
        """Keeps the getname token out of every HTTP cache"""
        response.headers["Cache-Control"] = "no-store"
        return response

    try:
        token = name_service.generate_internal_token(user=user)
        return {"status": "success", "data": token}, status.HTTP_200_OK
    except Exception as e:
        logger.backend_logger.warning(
            f"Warning generating auth token: {str(e)}", exc_info=True
        )
        return {
            "status": "error",
            "message": "Erro ao gerar token de autenticação",
        }, status.HTTP_400_BAD_REQUEST


@app_names.route("/names/cache-key", methods=["GET"])
@api_endpoint()
def cache_key():
    """Key of the browser's patient names cache (data is null for a session
    that shows no patient name)"""

    @after_this_request
    def no_store(response):
        """Keeps the key out of every HTTP cache, on disk or in between"""
        response.headers["Cache-Control"] = "no-store"
        return response

    return name_service.get_cache_key()


@app_names.route("/names/search/<string:term>", methods=["GET"])
@jwt_required()
@rate_limited(RateLimitBudgetEnum.NAMES)
def search_name(term):
    """Inverted name search"""
    if not _SEARCH_TERM_RE.fullmatch(term):
        return {"status": "error", "data": []}, status.HTTP_400_BAD_REQUEST

    user = User.find(get_jwt_identity())
    dbSession.setSchema(user.schema)

    try:
        results = name_service.search_patient_by_name(search_term=term, user=user)
        return {
            "status": "success",
            "data": results,
        }, status.HTTP_200_OK
    except Exception as e:
        logger.backend_logger.warning(
            f"Warning searching patient name: {str(e)}", exc_info=True
        )
        return {"status": "error", "data": []}, status.HTTP_200_OK
