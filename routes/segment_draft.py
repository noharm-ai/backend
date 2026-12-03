"""Route: segment draft page (public)"""

from flask import Blueprint, request

from decorators.public_endpoint_decorator import public_endpoint
from models.requests.segment_draft_request import SegmentDraftSaveRequest
from services import segment_draft_service

app_segment_draft = Blueprint("app_segment_draft", __name__)


@app_segment_draft.route("/public/segment-draft/<string:token>", methods=["GET"])
@public_endpoint
def get_draft(token: str):
    """Departments, segments and the pending draft of the link's schema"""
    return segment_draft_service.get_draft(token=token)


@app_segment_draft.route("/public/segment-draft/<string:token>", methods=["POST"])
@public_endpoint
def save_draft(token: str):
    """Save a draft of the link's schema"""
    body = request.get_json(silent=True)

    return segment_draft_service.save_draft(
        token=token,
        # anything that is not a JSON object is an empty one: invalid, not a crash
        request_data=SegmentDraftSaveRequest(**(body if isinstance(body, dict) else {})),
    )
