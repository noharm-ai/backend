"""Service: segment draft page (public, see docs/agents/segment-draft.md)

Which department goes into which segment is part of a schema's initial
configuration, and the hospital knows its departments better than the NoHarm
staff. The admin project generates a link (a row in public.schema_config_audit
holding the hash of a secret); who opens it groups the departments into
segments, with no login, and saves a draft. Nothing of segmento/segmentosetor
changes here: the NoHarm staff applies (or discards) the draft in the admin.

Deliberately undecorated: there is no user to check a permission for. The token
in the link is the credential, and it never gives more than the two functions
below: the names of the schema's hospitals, departments and segments, and
saving a draft.
"""

import hashlib
import hmac
from datetime import datetime, timezone

from exception.validation_error import ValidationError
from models.appendix import SchemaConfigAudit
from models.requests.segment_draft_request import SegmentDraftSaveRequest
from repository import segment_draft_repository
from utils import status

# A link sends one draft: the page is public, so once the hospital sends its
# draft the link is spent, and a change asks the NoHarm team for a new link
# (which opens that draft to continue it).
MAX_SAVES = 1
DRAFT_VERSION = 1

# The segments a hospital can create on the page: names chosen from this list,
# never typed. The standard ones are where a schema with no segment starts;
# the others are optional, and the page warns that they need departments with
# enough patients and prescription history for reliable scores.
STANDARD_SEGMENTS = ("Adulto", "Pediátrico")
OPTIONAL_SEGMENTS = ("Quimioterápico", "Ambulatorial", "Adulto Crítico", "Neonatologia")
SEGMENT_CATALOG = STANDARD_SEGMENTS + OPTIONAL_SEGMENTS


def _parse_token(token: str) -> tuple[int, str] | None:
    """Split a link token (``<id of the link row>-<secret>``)"""
    id_link, separator, secret = (token or "").partition("-")

    # ascii decimal only: isdigit() also takes characters int() refuses ("²")
    if (
        not separator
        or not (id_link.isascii() and id_link.isdecimal())
        or len(id_link) > 18
        or not secret
    ):
        return None

    return int(id_link), secret


def _expires_at(link: SchemaConfigAudit) -> datetime | None:
    """When a link stops working (None when the row has no valid date)"""
    try:
        expires_at = datetime.fromisoformat(str(link.extra.get("expires_at")))
    except ValueError:
        return None

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)

    return expires_at


def _resolve_link(
    token: str, lock: bool = False
) -> tuple[SchemaConfigAudit | None, str | None]:
    """The link a token opens, or why it opens none (``expired``, ``revoked``
    and ``exhausted`` are told apart only to who holds the right secret)."""
    parsed = _parse_token(token)
    if parsed is None:
        return None, None

    id_link, secret = parsed
    if lock:
        segment_draft_repository.lock_link(id_link=id_link)
    link = segment_draft_repository.get_link(id_link=id_link)
    if link is None:
        return None, None

    secret_hash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    if not hmac.compare_digest(secret_hash, str(link.extra.get("token_hash", ""))):
        return None, None

    reason = _dead_reason(link)
    return (None, reason) if reason else (link, None)


def _dead_reason(link: SchemaConfigAudit) -> str | None:
    """Why a link (of the right secret) no longer opens the page, or None"""
    expires_at = _expires_at(link)
    if expires_at is None or expires_at <= datetime.now(tz=timezone.utc):
        return "expired"

    # a schema has one live link: a newer link, or a revocation, kills it
    if segment_draft_repository.is_superseded(link):
        return "revoked"

    if segment_draft_repository.count_drafts(link) >= MAX_SAVES:
        return "exhausted"

    return None


def _require_link(token: str, lock: bool = False) -> SchemaConfigAudit:
    """The link of a token, or a 401 for the page to show as an invalid link"""
    link, _ = _resolve_link(token=token, lock=lock)

    if link is None:
        raise ValidationError(
            "Link de configuração de segmentos inválido ou expirado",
            "errors.unauthorizedUser",
            status.HTTP_401_UNAUTHORIZED,
        )

    return link


def _draft_segment_view(segment, current_names: dict[int, str]) -> dict | None:
    """A segment of a saved draft as the page can save it again: an existing
    one keeps a catalog name or else its current name, a new one needs a
    catalog name, and one that no longer exists is left out"""
    if not isinstance(segment, dict):
        return None

    name = _normalized(
        segment.get("name") if isinstance(segment.get("name"), str) else ""
    )
    if segment.get("id") is None:
        return segment if name in SEGMENT_CATALOG else None
    if segment.get("id") not in current_names:
        return None
    if name in SEGMENT_CATALOG:
        return segment

    return dict(segment, name=current_names[segment["id"]])


def _draft_view(
    draft: SchemaConfigAudit | None,
    current_names: dict[int, str],
    departments: set[tuple[int, int]],
) -> dict | None:
    """A saved draft, as the page starts from it, against the schema as it is
    now (``current_names``: the name of each segment): a segment of the draft
    that no longer exists, or a new one out of the catalog, is left out (its
    departments go back to no segment), and so is a department that no longer
    exists - the page could never save them again. A row this page did not
    write in the current format is no draft to start from."""
    if draft is None:
        return None

    extra = draft.extra if isinstance(draft.extra, dict) else {}
    if extra.get("version") != DRAFT_VERSION:
        return None

    segments = [
        view
        for view in (
            _draft_segment_view(segment, current_names)
            for segment in extra.get("segments") or []
        )
        if view is not None
    ]
    keys = {segment.get("key") for segment in segments}
    assignments = [
        dict(
            assignment,
            segment=(
                assignment.get("segment") if assignment.get("segment") in keys else None
            ),
        )
        for assignment in extra.get("assignments") or []
        if isinstance(assignment, dict)
        and (assignment.get("idHospital"), assignment.get("idDepartment"))
        in departments
    ]

    return {
        "id": draft.id,
        "savedAt": draft.createdAt.isoformat() if draft.createdAt else None,
        "segments": segments,
        "assignments": assignments,
        "note": extra.get("note"),
    }


def get_draft(token: str) -> dict:
    """What the page needs: the schema's hospitals, departments and segments,
    and the pending draft. An unknown, malformed, expired or spent token
    answers valid=False with HTTP 200: on a public page a bad link is an
    expected case, and one shape of answer separates nothing for who guesses."""
    link, reason = _resolve_link(token=token)

    if link is None:
        return {"valid": False, "reason": reason}

    schema = link.schemaName
    members: dict[int, list[dict]] = {}
    for row in segment_draft_repository.list_segment_departments(schema=schema):
        members.setdefault(row.id, []).append(
            {"idHospital": row.idHospital, "idDepartment": row.idDepartment}
        )
    segments = segment_draft_repository.list_segments(schema=schema)
    departments = segment_draft_repository.list_departments(schema=schema)

    return {
        "valid": True,
        "schema": schema,
        "expiresAt": _expires_at(link).isoformat(),
        "saves": segment_draft_repository.count_drafts(link),
        "maxSaves": MAX_SAVES,
        "hospitals": [
            {"id": h.id, "name": h.name}
            for h in segment_draft_repository.list_hospitals(schema=schema)
        ],
        "departments": [
            {"idHospital": d.idHospital, "idDepartment": d.id, "name": d.name}
            for d in departments
        ],
        "segments": [
            {"id": s.id, "name": s.description, "departments": members.get(s.id, [])}
            for s in segments
        ],
        "catalog": [
            {"name": name, "standard": name in STANDARD_SEGMENTS}
            for name in SEGMENT_CATALOG
        ],
        "draft": _draft_view(
            draft=segment_draft_repository.get_pending_draft(schema),
            current_names={s.id: _normalized(s.description) for s in segments},
            departments={(d.idHospital, d.id) for d in departments},
        ),
    }


def _normalized(name: str | None) -> str:
    """A segment name without surrounding or repeated spaces"""
    return " ".join((name or "").split())


def _invalid(message: str):
    """A draft the schema refutes: nothing is saved"""
    return ValidationError(message, "errors.businessRules", status.HTTP_400_BAD_REQUEST)


def _validated_segments(
    request_data: SegmentDraftSaveRequest, current_names: dict[int, str]
) -> list[dict]:
    """The segments of a draft, once checked: every id is one of the schema's
    segments (``current_names``) and appears once, every name is one of the
    catalog or the current name of that segment, keys and names are unique"""
    keys: set[str] = set()
    names: set[str] = set()
    ids: set[int] = set()
    segments = []
    for segment in request_data.segments:
        name = _normalized(segment.name)
        if not name:
            raise _invalid("Todo segmento precisa de um nome")
        if name not in SEGMENT_CATALOG and name != current_names.get(segment.id):
            raise _invalid(
                f"O segmento {name} não é um dos segmentos que a página oferece"
            )
        if segment.key in keys:
            raise _invalid("Segmento repetido no rascunho")
        if name.casefold() in names:
            raise _invalid(f"Há mais de um segmento com o nome {name}")
        if segment.id is not None:
            if segment.id not in current_names:
                raise _invalid(
                    "O rascunho usa um segmento que não existe mais: recarregue a página"
                )
            if segment.id in ids:
                raise _invalid("Segmento repetido no rascunho")
            ids.add(segment.id)
        keys.add(segment.key)
        names.add(name.casefold())
        segments.append({"key": segment.key, "id": segment.id, "name": name})

    return segments


def _validated_extra(schema: str, request_data: SegmentDraftSaveRequest) -> dict:
    """The draft as it is stored, once checked against the schema: its
    segments (``_validated_segments``), every department exists and appears
    once, and is put in a segment of the draft or in none"""
    segments = _validated_segments(
        request_data,
        current_names={
            s.id: _normalized(s.description)
            for s in segment_draft_repository.list_segments(schema=schema)
        },
    )
    keys = {segment["key"] for segment in segments}
    departments = {
        (d.idHospital, d.id)
        for d in segment_draft_repository.list_departments(schema=schema)
    }

    seen: set[tuple[int, int]] = set()
    assignments = []
    for assignment in request_data.assignments:
        department = (assignment.idHospital, assignment.idDepartment)
        if department in seen:
            raise _invalid("Setor repetido no rascunho")
        if department not in departments:
            raise _invalid(
                "O rascunho tem um setor que não existe mais: recarregue a página"
            )
        if assignment.segment is not None and assignment.segment not in keys:
            raise _invalid("Setor atribuído a um segmento que não está no rascunho")
        seen.add(department)
        assignments.append(
            {
                "idHospital": assignment.idHospital,
                "idDepartment": assignment.idDepartment,
                "segment": assignment.segment,
            }
        )

    note = (request_data.note or "").strip() or None

    return {
        "version": DRAFT_VERSION,
        "segments": segments,
        "assignments": assignments,
        "note": note,
    }


def save_draft(token: str, request_data: SegmentDraftSaveRequest) -> dict:
    """Save a draft of the link's schema, as a new row: the newest draft is the
    pending one. Refused (409) when the draft the page started from is no longer
    the pending one, so nobody overwrites a draft they never saw."""
    link = _require_link(token=token, lock=True)
    schema = link.schemaName

    segment_draft_repository.lock_schema(schema=schema)
    # admin revokes (and creates links) under this same lock: once it is held,
    # a link revoked meanwhile saves nothing
    if segment_draft_repository.is_superseded(link):
        raise ValidationError(
            "Link de configuração de segmentos inválido ou expirado",
            "errors.unauthorizedUser",
            status.HTTP_401_UNAUTHORIZED,
        )
    pending = segment_draft_repository.get_pending_draft(schema=schema)
    if (pending.id if pending else None) != request_data.baseDraftId:
        raise ValidationError(
            "O rascunho foi alterado por outra pessoa ou já foi aplicado pela "
            "NoHarm: recarregue a página",
            "errors.businessRules",
            status.HTTP_409_CONFLICT,
        )

    draft = segment_draft_repository.add_draft(
        link=link, extra=_validated_extra(schema=schema, request_data=request_data)
    )

    return {
        "id": draft.id,
        "savedAt": draft.createdAt.isoformat(),
        "saves": segment_draft_repository.count_drafts(link),
        "maxSaves": MAX_SAVES,
    }
