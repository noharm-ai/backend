"""Repository: segment draft links and drafts (public.schema_config_audit), and
the segments and departments of a schema, for the public segment draft page"""

from sqlalchemy import func, text

from models.appendix import Department, SchemaConfigAudit, SegmentDepartment
from models.enums import SchemaConfigAuditTypeEnum
from models.main import db
from models.segment import Hospital, Segment
from utils import dateutils

ACTION_LINK = "create_segment_draft_link"
ACTION_DRAFT = "segment_draft"
# written by the admin project: cancels the schema's link (a new link does too)
ACTION_REVOKE = "revoke_segment_draft_link"
# written by the admin project: they close the pending draft of a schema
ACTION_APPLY = "apply_segment_draft"
ACTION_DISCARD = "discard_segment_draft"

_TYPE = SchemaConfigAuditTypeEnum.SEGMENT_DRAFT.value

# This table is written with INSERT only: the application's database user has
# no UPDATE on it (it is an audit table). So nothing here updates a row, and
# nothing locks one - SELECT ... FOR UPDATE asks for the UPDATE privilege too.


def lock_link(id_link: int) -> None:
    """Make the saves of one link queue until this transaction ends, so two of
    them never count the saved drafts at the same time. A transaction-scoped
    advisory lock: no privilege on the table, released at commit/rollback."""
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"segment-draft:{int(id_link)}"},
    )


def lock_schema(schema: str) -> None:
    """Make the saves of every link of a schema queue, so the check of which
    draft is pending and the insert of a new one are never interleaved"""
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"segment-draft-schema:{schema}"},
    )


def get_link(id_link: int) -> SchemaConfigAudit | None:
    """The link row with this id, or None"""
    link = (
        db.session.query(SchemaConfigAudit)
        .filter(
            SchemaConfigAudit.id == id_link,
            SchemaConfigAudit.auditType == _TYPE,
        )
        .first()
    )

    if link is None or (link.extra or {}).get("action") != ACTION_LINK:
        return None

    return link


def is_superseded(link: SchemaConfigAudit) -> bool:
    """Whether a newer link or a revocation of the link's schema was written
    after it: a schema has at most one live link, the newest one"""
    return (
        db.session.query(SchemaConfigAudit.id)
        .filter(
            SchemaConfigAudit.schemaName == link.schemaName,
            SchemaConfigAudit.auditType == _TYPE,
            SchemaConfigAudit.id > link.id,
            SchemaConfigAudit.extra["action"]
            .as_string()
            .in_([ACTION_LINK, ACTION_REVOKE]),
        )
        .first()
        is not None
    )


def count_drafts(link: SchemaConfigAudit) -> int:
    """How many drafts a link already saved"""
    return (
        db.session.query(func.count(SchemaConfigAudit.id))
        .filter(
            SchemaConfigAudit.schemaName == link.schemaName,
            SchemaConfigAudit.auditType == _TYPE,
            SchemaConfigAudit.id > link.id,
            SchemaConfigAudit.extra["action"].as_string() == ACTION_DRAFT,
            SchemaConfigAudit.extra["link_id"].as_string() == str(link.id),
        )
        .scalar()
    )


def _newest(schema: str, actions: list[str]) -> SchemaConfigAudit | None:
    """The newest row of a schema with one of these actions"""
    return (
        db.session.query(SchemaConfigAudit)
        .filter(
            SchemaConfigAudit.schemaName == schema,
            SchemaConfigAudit.auditType == _TYPE,
            SchemaConfigAudit.extra["action"].as_string().in_(actions),
        )
        .order_by(SchemaConfigAudit.id.desc())
        .first()
    )


def get_pending_draft(schema: str) -> SchemaConfigAudit | None:
    """The schema's newest draft saved after its last apply or discard, or None.
    Admin resolves the pending draft the same way."""
    draft = _newest(schema=schema, actions=[ACTION_DRAFT])
    if draft is None:
        return None

    closed = _newest(schema=schema, actions=[ACTION_APPLY, ACTION_DISCARD])
    if closed is not None and closed.id > draft.id:
        return None

    return draft


def add_draft(link: SchemaConfigAudit, extra: dict) -> SchemaConfigAudit:
    """Save one draft of a link. The row belongs to who generated the link: the
    page is anonymous and created_by is not nullable."""
    draft = SchemaConfigAudit()
    draft.schemaName = link.schemaName
    draft.auditType = _TYPE
    draft.extra = dict(extra, action=ACTION_DRAFT, link_id=link.id)
    # the column has no time zone: local wall time, as the rest of the table
    draft.createdAt = dateutils.now_local().replace(tzinfo=None)
    draft.createdBy = link.createdBy

    db.session.add(draft)
    db.session.flush()

    return draft


def _in_schema(query, schema: str):
    """A query of the schema's tables: the schema is only known after the link
    (a public table) was read, and a session's schema is set before its first
    query, so each query is translated"""
    return query.execution_options(schema_translate_map={None: schema})


def list_hospitals(schema: str) -> list[Hospital]:
    """The hospitals of a schema"""
    return _in_schema(db.session.query(Hospital).order_by(Hospital.name), schema).all()


def list_departments(schema: str) -> list[Department]:
    """The departments of a schema"""
    return _in_schema(
        db.session.query(Department).order_by(Department.name), schema
    ).all()


def list_segments(schema: str) -> list[Segment]:
    """The active segments of a schema: the page never offers an inactive one,
    and a draft that names one is refused or, when served, loses it"""
    return _in_schema(
        db.session.query(Segment)
        .filter(Segment.is_active())
        .order_by(Segment.description),
        schema,
    ).all()


def list_segment_departments(schema: str) -> list[SegmentDepartment]:
    """The department of each segment of a schema"""
    return _in_schema(db.session.query(SegmentDepartment), schema).all()
