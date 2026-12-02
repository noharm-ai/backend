"""Repository: getname validation links and results (public.schema_config_audit)"""

from datetime import datetime

from sqlalchemy import text

from models.appendix import SchemaConfigAudit
from models.enums import SchemaConfigAuditTypeEnum
from models.main import db

ACTION_LINK = "create_validation_link"
ACTION_RESULT = "validation_result"
ACTION_TICKET = "validation_ticket"

# This table is written with INSERT only: the application's database user has
# no UPDATE on it (it is an audit table). So nothing here updates a row, and
# nothing locks one - SELECT ... FOR UPDATE asks for the UPDATE privilege too.


def lock_link(id_link: int) -> None:
    """Make the runs of one link queue until this transaction ends, so two of
    them never count the saved runs at the same time. A transaction-scoped
    advisory lock: it needs no privilege on the table and is released at
    commit/rollback."""
    db.session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"getname-validation:{int(id_link)}"},
    )


def get_link(id_link: int) -> SchemaConfigAudit | None:
    """The link row with this id, or None"""
    link = (
        db.session.query(SchemaConfigAudit)
        .filter(
            SchemaConfigAudit.id == id_link,
            SchemaConfigAudit.auditType
            == SchemaConfigAuditTypeEnum.GETNAME_VALIDATION.value,
        )
        .first()
    )

    if link is None or (link.extra or {}).get("action") != ACTION_LINK:
        return None

    return link


def _rows_of_link(link: SchemaConfigAudit, action: str):
    """Query for the rows of one kind written for a link, oldest first"""
    return (
        db.session.query(SchemaConfigAudit)
        .filter(
            SchemaConfigAudit.schemaName == link.schemaName,
            SchemaConfigAudit.auditType
            == SchemaConfigAuditTypeEnum.GETNAME_VALIDATION.value,
            SchemaConfigAudit.id > link.id,
            SchemaConfigAudit.extra["action"].as_string() == action,
            SchemaConfigAudit.extra["link_id"].as_string() == str(link.id),
        )
        .order_by(SchemaConfigAudit.id)
    )


def list_results(link: SchemaConfigAudit) -> list[SchemaConfigAudit]:
    """The runs saved for a link, oldest first"""
    return _rows_of_link(link=link, action=ACTION_RESULT).all()


def count_results(link: SchemaConfigAudit) -> int:
    """How many runs a link already saved"""
    return len(list_results(link))


def add_result(link: SchemaConfigAudit, extra: dict) -> SchemaConfigAudit:
    """Save one run of a link. The row belongs to who generated the link: the
    run itself is anonymous and created_by is not nullable."""
    result = SchemaConfigAudit()
    result.schemaName = link.schemaName
    result.auditType = SchemaConfigAuditTypeEnum.GETNAME_VALIDATION.value
    result.extra = dict(extra, action=ACTION_RESULT, link_id=link.id)
    result.createdAt = datetime.today()
    result.createdBy = link.createdBy

    db.session.add(result)
    db.session.flush()

    return result


def get_ticket(link: SchemaConfigAudit) -> dict | None:
    """The ticket of a link, as its first ticket row recorded it, or None"""
    row = _rows_of_link(link=link, action=ACTION_TICKET).first()

    if row is None or not (row.extra or {}).get("ticket_id"):
        return None

    return {
        "ticket_id": row.extra["ticket_id"],
        "ticket_ref": row.extra.get("ticket_ref"),
    }


def add_ticket(link: SchemaConfigAudit, id_result: int, ticket: dict) -> None:
    """Record the ticket a link's receipts go to. A row of its own, written
    once per link, after the helpdesk answered: the run that led to it
    (``id_result``) was saved before the helpdesk was called and is not
    touched again."""
    row = SchemaConfigAudit()
    row.schemaName = link.schemaName
    row.auditType = SchemaConfigAuditTypeEnum.GETNAME_VALIDATION.value
    row.extra = {
        "action": ACTION_TICKET,
        "link_id": link.id,
        "result_id": id_result,
        "ticket_id": ticket.get("ticket_id"),
        "ticket_ref": ticket.get("ticket_ref"),
    }
    row.createdAt = datetime.today()
    row.createdBy = link.createdBy

    db.session.add(row)
    db.session.flush()
