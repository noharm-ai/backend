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
from utils import dateutils, status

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


def _readable(draft: SchemaConfigAudit | None) -> dict | None:
    """The body of a draft row the page can start from: one this page wrote
    in the current format. None for any other (no draft to start from)."""
    if draft is None or not isinstance(draft.extra, dict):
        return None
    if draft.extra.get("version") != DRAFT_VERSION:
        return None

    return draft.extra


def _draft_segment_view(segment, current: dict[int, str]) -> dict | None:
    """A segment of a saved draft as the page can save it again: an existing
    one keeps a catalog name or else its current name, a new one needs a
    catalog name, and one that no longer exists is left out"""
    if not isinstance(segment, dict):
        return None

    name = _normalized(
        segment.get("name") if isinstance(segment.get("name"), str) else ""
    )
    if segment.get("id") is None:
        return dict(segment, name=name) if name in SEGMENT_CATALOG else None
    if segment.get("id") not in current:
        return None
    if name in SEGMENT_CATALOG:
        return dict(segment, name=name)

    return dict(segment, name=current[segment["id"]])


def _servable_segments(views: list[dict], current: dict[int, str]) -> list[dict]:
    """The segments of a served draft with no name the save would refuse
    (``_validated_segments``), so the page can always save it again - a name
    taken since the send (a segment renamed in admin) is not served twice.
    Existing segments come first: one whose name is taken, or that renames it
    to the name of a segment the draft leaves out, falls back to its current
    name, and is left out (removed) only when that is taken too; then a new
    one is left out when its name is taken or belongs to a segment the draft
    leaves out. Names are compared as ``_folded``."""
    in_views = {view["id"] for view in views if view.get("id") is not None}
    left_out = {_folded(name) for id_, name in current.items() if id_ not in in_views}
    taken: set[str] = set()
    kept: dict[int, dict] = {}
    for index, view in enumerate(views):
        if view.get("id") is None:
            continue
        own = current[view["id"]]
        for name in (view["name"], own):
            renamed = _folded(name) != _folded(own)
            if _folded(name) in taken or (renamed and _folded(name) in left_out):
                continue
            taken.add(_folded(name))
            kept[index] = dict(view, name=name)
            break

    # an existing segment left out above is one the draft leaves out now
    kept_ids = {view["id"] for view in kept.values()}
    left_out |= {_folded(name) for id_, name in current.items() if id_ not in kept_ids}
    for index, view in enumerate(views):
        if view.get("id") is not None:
            continue
        name = _folded(view["name"])
        if name not in taken and name not in left_out:
            taken.add(name)
            kept[index] = view

    return [kept[index] for index in sorted(kept)]


def _draft_view(
    draft: SchemaConfigAudit | None,
    current: dict[int, str],
    departments: set[tuple[int, int]],
) -> dict | None:
    """A saved draft, as the page starts from it, against the schema as it is
    now (``current``: the name of each segment): a segment of the draft that
    no longer exists, or a new one out of the catalog, is left out (its
    departments go back to no segment), names are never served twice
    (``_servable_segments``), and a department that no longer exists is left
    out - the page could never save them again. A row this page did not write
    in the current format is no draft to start from."""
    extra = _readable(draft)
    if extra is None:
        return None

    segments = _servable_segments(
        [
            view
            for view in (
                _draft_segment_view(segment, current)
                for segment in extra.get("segments") or []
            )
            if view is not None
        ],
        current,
    )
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
        "savedAt": _iso(draft.createdAt),
        "segments": segments,
        "assignments": assignments,
        "note": extra.get("note"),
    }


def _iso(value: datetime | None) -> str | None:
    """A time of the audit table (local time, no time zone) with its offset"""
    local = dateutils.as_local(value)
    return local.isoformat() if local else None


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
            current={s.id: s.description for s in segments},
            departments={(d.idHospital, d.id) for d in departments},
        ),
    }


def _normalized(name: str | None) -> str:
    """A segment name without surrounding or repeated spaces"""
    return " ".join((name or "").split())


def _folded(name: str | None) -> str:
    """A segment name as names are compared: no extra spaces, any case"""
    return _normalized(name).casefold()


def _invalid(message: str):
    """A draft the schema refutes: nothing is saved"""
    return ValidationError(message, "errors.businessRules", status.HTTP_400_BAD_REQUEST)


def _validated_segments(
    request_data: SegmentDraftSaveRequest, current: dict[int, str]
) -> list[dict]:
    """The segments of a draft, once checked: every id is one of the schema's
    segments (``current``: the name of each) and appears once, every name is
    one of the catalog or the current name of that segment, keys and names
    are unique, and no segment takes the name of an active segment the draft
    leaves out (a removed segment is never deleted on apply, so the schema
    would end up with two of that name) - a new one, or an existing one
    renamed; one that keeps its own name never clashes (a schema may already
    have two alike). Names are compared as ``_folded`` (no extra spaces, any
    case), as admin does. A segment kept with its current name stores that
    name as it is, so applying renames nothing."""
    kept = {segment.id for segment in request_data.segments}
    left_out = {_folded(name) for id_, name in current.items() if id_ not in kept}
    keys: set[str] = set()
    names: set[str] = set()
    ids: set[int] = set()
    segments = []
    for segment in request_data.segments:
        name = _normalized(segment.name)
        current_name = current.get(segment.id)
        if not name:
            raise _invalid("Todo segmento precisa de um nome")
        if name not in SEGMENT_CATALOG and name != _normalized(current_name):
            raise _invalid(
                f"O segmento {name} não é um dos segmentos que a página oferece"
            )
        if segment.key in keys:
            raise _invalid("Segmento repetido no rascunho")
        if _folded(name) in names:
            raise _invalid(f"Há mais de um segmento com o nome {name}")
        renamed = segment.id is None or _folded(name) != _folded(current_name)
        if renamed and _folded(name) in left_out:
            raise _invalid(
                f"O segmento {name} já existe: traga-o de volta em vez de criar outro"
            )
        if segment.id is not None:
            if segment.id not in current:
                raise _invalid(
                    "O rascunho usa um segmento que não existe mais: recarregue a página"
                )
            if segment.id in ids:
                raise _invalid("Segmento repetido no rascunho")
            ids.add(segment.id)
            if name == _normalized(current_name):
                name = current_name
        keys.add(segment.key)
        names.add(_folded(name))
        segments.append({"key": segment.key, "id": segment.id, "name": name})

    return segments


def _validated_extra(schema: str, request_data: SegmentDraftSaveRequest) -> dict:
    """The draft as it is stored, once checked against the schema: its
    segments (``_validated_segments``), every department exists and appears
    once, and is put in a segment of the draft or in none"""
    segments = _validated_segments(
        request_data,
        current={
            s.id: s.description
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
    # the base is the pending draft as the page sees it: one it cannot read
    # (another format) is no draft to start from, so a page that started from
    # none may save over it - otherwise nothing would ever save again
    pending = segment_draft_repository.get_pending_draft(schema=schema)
    base = pending.id if _readable(pending) is not None else None
    if base != request_data.baseDraftId:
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
        "savedAt": _iso(draft.createdAt),
        "saves": segment_draft_repository.count_drafts(link),
        "maxSaves": MAX_SAVES,
    }
