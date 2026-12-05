"""Route: segment draft page (public)"""

from flask import Blueprint

from decorators.public_endpoint_decorator import link_request, public_endpoint
from models.requests.segment_draft_request import SegmentDraftSaveRequest
from services import segment_draft_service

app_segment_draft = Blueprint("app_segment_draft", __name__)


# The token comes in the body of a POST ({"token": ...}), never in the path: a
# path is written to access logs and browser telemetry, and the token opens the
# page to whoever reads it.
@app_segment_draft.route("/public/segment-draft/load", methods=["POST"])
@public_endpoint
def get_draft():
    """Departments, segments and the pending draft of the link's schema"""
    token, _ = link_request()

    return segment_draft_service.get_draft(token=token)


@app_segment_draft.route("/public/segment-draft/save", methods=["POST"])
@public_endpoint
def save_draft():
    """Save a draft of the link's schema (the body: the token and the draft)"""
    token, body = link_request()

    return segment_draft_service.save_draft(
        token=token, request_data=SegmentDraftSaveRequest(**body)
    )
