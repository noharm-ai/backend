"""Route: segment draft page (public)"""

from flask import Blueprint, request

from decorators.public_endpoint_decorator import link_token, public_endpoint
from models.requests.segment_draft_request import SegmentDraftSaveRequest
from services import segment_draft_service

app_segment_draft = Blueprint("app_segment_draft", __name__)


# The token comes in a header, never in the path: a path is written to access
# logs and browser telemetry, and the token opens the page to whoever reads it.
@app_segment_draft.route("/public/segment-draft", methods=["GET"])
@public_endpoint
def get_draft():
    """Departments, segments and the pending draft of the link's schema"""
    return segment_draft_service.get_draft(token=link_token())


@app_segment_draft.route("/public/segment-draft", methods=["POST"])
@public_endpoint
def save_draft():
    """Save a draft of the link's schema"""
    body = request.get_json(silent=True)

    return segment_draft_service.save_draft(
        token=link_token(),
        # anything that is not a JSON object is an empty one: invalid, not a crash
        request_data=SegmentDraftSaveRequest(
            **(body if isinstance(body, dict) else {})
        ),
    )
