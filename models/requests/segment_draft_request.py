"""Request models: segment draft page (public, see docs/agents/segment-draft.md)"""

from typing import Optional

from pydantic import BaseModel, Field

# everything here is typed by an anonymous browser: bounded sizes and formats.
# What only the schema can tell (does this segment / department exist, is a
# key used twice) is checked by the service.
MAX_SEGMENTS = 100
MAX_ASSIGNMENTS = 10000
_KEY = r"^[a-z0-9_-]{1,24}$"
# a bigint id, as the database holds it
_MAX_ID = 2**63 - 1


class SegmentDraftSegment(BaseModel):
    """A segment the draft keeps (``id``) or creates (``id`` None)"""

    key: str = Field(pattern=_KEY)
    id: Optional[int] = Field(default=None, ge=1, le=_MAX_ID)
    # segmento.nome is varchar(250)
    name: str = Field(min_length=1, max_length=250)


class SegmentDraftAssignment(BaseModel):
    """The segment (a key of the draft, or None) of one department"""

    idHospital: int = Field(ge=0, le=_MAX_ID)
    idDepartment: int = Field(ge=0, le=_MAX_ID)
    segment: Optional[str] = Field(default=None, pattern=_KEY)


class SegmentDraftSaveRequest(BaseModel):
    """A draft, as the page saves it"""

    # the pending draft the page started from (None: the current configuration)
    baseDraftId: Optional[int] = Field(default=None, ge=1, le=_MAX_ID)
    segments: list[SegmentDraftSegment] = Field(max_length=MAX_SEGMENTS)
    assignments: list[SegmentDraftAssignment] = Field(max_length=MAX_ASSIGNMENTS)
    note: Optional[str] = Field(default=None, max_length=2000)
