"""Integration tests for the public segment draft page endpoints
(``POST /public/segment-draft/load`` and ``/save``, token in the JSON body,
docs/agents/segment-draft.md).

The link, apply and discard rows are written by the admin project in
``public.schema_config_audit``: ``_create_link`` and ``_close`` write them the
same way. Every row written here is removed by the ``draft_setup`` fixture.
The demo schema has one hospital, nine departments and two segments (1: setores
1 and 2; 2: setor 3).
"""

import hashlib
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import event, text

from mobile import app as mobile_app
from models.enums import SchemaConfigAuditTypeEnum
from models.main import db
from services import segment_draft_service
from tests.conftest import session, session_commit

AUDIT_TYPE = SchemaConfigAuditTypeEnum.SEGMENT_DRAFT.value
# invented for this file, never a real credential
LINK_SECRET = "fedcba9876543210fedcba9876543210fedcba9876543210"  # gitleaks:allow
CREATED_BY = 1
DEPARTMENTS = [(1, id_department) for id_department in range(1, 10)]


def _clean_rows():
    """Remove every link and draft of the segment draft page"""
    session.execute(
        text("DELETE FROM public.schema_config_audit WHERE tp_audit = :type"),
        {"type": AUDIT_TYPE},
    )
    session_commit()


@pytest.fixture
def draft_setup():
    """No link nor draft before or after each test"""
    _clean_rows()
    yield
    _clean_rows()


def _insert(extra: dict, created_by: int = CREATED_BY) -> int:
    """Write one row of the page's audit type and return its id"""
    id_row = session.execute(
        text(
            "INSERT INTO public.schema_config_audit "
            "(schema_name, tp_audit, extra, created_at, created_by) "
            "VALUES ('demo', :type, CAST(:extra AS json), now(), :created_by) "
            "RETURNING idschema_config_audit"
        ),
        {"type": AUDIT_TYPE, "created_by": created_by, "extra": json.dumps(extra)},
    ).scalar()
    session_commit()

    return id_row


def _create_link(
    expires_in: timedelta = timedelta(days=30), secret: str = LINK_SECRET
) -> str:
    """Write a link row as the admin project does and return its token"""
    expires_at = datetime.now(tz=timezone.utc) + expires_in
    id_link = _insert(
        {
            "action": "create_segment_draft_link",
            "token_hash": hashlib.sha256(secret.encode()).hexdigest(),
            "expires_at": expires_at.isoformat(),
        }
    )

    return f"{id_link}-{secret}"


def _revoke(token: str) -> int:
    """Revoke the schema's link, as the admin project does"""
    return _insert(
        {"action": "revoke_segment_draft_link", "link_id": int(token.split("-")[0])}
    )


def _close(action: str, id_draft: int) -> int:
    """Apply or discard a draft, as the admin project does"""
    return _insert({"action": action, "draft_id": id_draft})


def _drafts() -> list[dict]:
    """The draft rows saved, oldest first"""
    rows = session.execute(
        text(
            "SELECT idschema_config_audit, extra, created_by, schema_name "
            "FROM public.schema_config_audit "
            "WHERE tp_audit = :type AND extra ->> 'action' = 'segment_draft' "
            "ORDER BY idschema_config_audit"
        ),
        {"type": AUDIT_TYPE},
    ).all()
    session_commit()

    return [
        {"id": row[0], "extra": row[1], "created_by": row[2], "schema": row[3]}
        for row in rows
    ]


def _payload(base: int | None = None, **changes) -> dict:
    """A valid draft: segment 1 renamed, segment 2 removed, a new segment for
    the pediatric departments, the neonatal ones left without a segment"""
    segment_of = {1: "s1", 2: "s1", 3: "s1", 4: "n1", 5: "n1", 6: "n1"}
    payload = {
        "baseDraftId": base,
        "segments": [
            {"key": "s1", "id": 1, "name": "  Adulto   Crítico "},
            {"key": "n1", "id": None, "name": "Pediátrico"},
        ],
        "assignments": [
            {
                "idHospital": id_hospital,
                "idDepartment": id_department,
                "segment": segment_of.get(id_department),
            }
            for id_hospital, id_department in DEPARTMENTS
        ],
        "note": "Neonatal ainda em discussão",
    }
    payload.update(changes)

    return payload


def _get(client, token: str):
    """GET the page's data"""
    return client.post("/public/segment-draft/load", json={"token": token})


def _save(client, token: str, payload) -> object:
    """POST a draft (the token goes with it in the body)"""
    body = dict(payload, token=token) if isinstance(payload, dict) else payload
    return client.post("/public/segment-draft/save", json=body)


@pytest.mark.parametrize(
    "token",
    [
        "junk",
        "123",
        "-abc",
        "abc-def",
        "²-abc",
        "999999999-" + LINK_SECRET,
        "1" * 19 + "-" + LINK_SECRET,
    ],
)
def test_malformed_or_unknown_token_is_not_valid(client, draft_setup, token):
    """One shape for junk and unknown links: valid false, no reason, HTTP 200"""
    response = _get(client, token)

    assert response.status_code == 200
    assert response.get_json()["data"] == {"valid": False, "reason": None}


def test_wrong_secret_gives_no_reason(client, draft_setup):
    """The right id with the wrong secret says nothing about the link"""
    token = _create_link(expires_in=timedelta(days=-1))
    id_link = token.split("-")[0]

    response = _get(client, f"{id_link}-{'0' * 48}")

    assert response.get_json()["data"] == {"valid": False, "reason": None}


def test_link_of_another_kind_is_not_a_draft_link(client, draft_setup):
    """A getname validation link row with the same hash opens nothing here"""
    id_row = session.execute(
        text(
            "INSERT INTO public.schema_config_audit "
            "(schema_name, tp_audit, extra, created_at, created_by) "
            "VALUES ('demo', :type, CAST(:extra AS json), now(), 1) "
            "RETURNING idschema_config_audit"
        ),
        {
            "type": SchemaConfigAuditTypeEnum.GETNAME_VALIDATION.value,
            "extra": json.dumps(
                {
                    "action": "create_validation_link",
                    "token_hash": hashlib.sha256(LINK_SECRET.encode()).hexdigest(),
                    "expires_at": (
                        datetime.now(tz=timezone.utc) + timedelta(days=1)
                    ).isoformat(),
                }
            ),
        },
    ).scalar()
    session_commit()

    try:
        response = _get(client, f"{id_row}-{LINK_SECRET}")
        assert response.get_json()["data"] == {"valid": False, "reason": None}
    finally:
        session.execute(
            text(
                "DELETE FROM public.schema_config_audit WHERE idschema_config_audit = :id"
            ),
            {"id": id_row},
        )
        session_commit()


def test_expired_link(client, draft_setup):
    """Who holds the secret is told the link expired, and cannot save"""
    token = _create_link(expires_in=timedelta(minutes=-1))

    assert _get(client, token).get_json()["data"] == {
        "valid": False,
        "reason": "expired",
    }
    response = _save(client, token, _payload())
    assert response.status_code == 401
    assert _drafts() == []


@pytest.mark.parametrize("body", [None, {}, {"token": 123}, ["not", "an", "object"]])
def test_missing_token_is_not_valid(client, draft_setup, body):
    """No token in the body: an invalid link, and nothing is saved"""
    _create_link()

    response = client.post("/public/segment-draft/load", json=body)
    assert response.status_code == 200
    assert response.get_json()["data"] == {"valid": False, "reason": None}
    save = client.post(
        "/public/segment-draft/save",
        json=dict(_payload(), **body) if isinstance(body, dict) else body,
    )
    # no draft in the body either: refused as a malformed request first
    assert save.status_code == (401 if isinstance(body, dict) else 400)
    assert _drafts() == []


def test_token_in_the_path_or_a_get_is_not_served(client, draft_setup):
    """The token never travels in the path or the query string (access logs,
    browser telemetry): no route takes it there (the app answers an unknown
    route as an error)"""
    token = _create_link()

    assert client.get(f"/public/segment-draft/{token}").status_code != 200
    assert client.get(f"/public/segment-draft/load?token={token}").status_code != 200
    response = client.post(f"/public/segment-draft/{token}", json=_payload())
    assert response.status_code != 200
    assert _drafts() == []


def test_revoked_link(client, draft_setup):
    """A link the admin revoked opens nothing and saves nothing, and says why
    only to who holds the secret"""
    token = _create_link()
    _revoke(token)

    assert _get(client, token).get_json()["data"] == {
        "valid": False,
        "reason": "revoked",
    }
    id_link = token.split("-")[0]
    assert _get(client, f"{id_link}-{'0' * 48}").get_json()["data"] == {
        "valid": False,
        "reason": None,
    }
    assert _save(client, token, _payload()).status_code == 401
    assert _drafts() == []


def test_a_new_link_revokes_the_previous_one(client, draft_setup):
    """A schema has one live link: the newest"""
    old = _create_link()
    new = _create_link(secret="ab" * 24)

    assert _get(client, old).get_json()["data"]["reason"] == "revoked"
    assert _get(client, new).get_json()["data"]["valid"] is True
    assert _save(client, old, _payload()).status_code == 401
    assert _save(client, new, _payload()).status_code == 200


def test_a_link_revoked_while_a_save_waits_saves_nothing(client, draft_setup):
    """The revocation lands after the link was checked but before the schema
    lock was taken (admin revokes under that lock): the save is refused"""
    token = _create_link()
    lock_schema = segment_draft_service.segment_draft_repository.lock_schema

    def revoke_then_lock(schema: str):
        """Admin revokes while this save is between its two locks"""
        _revoke(token)
        lock_schema(schema=schema)

    with patch.object(
        segment_draft_service.segment_draft_repository,
        "lock_schema",
        side_effect=revoke_then_lock,
    ):
        response = _save(client, token, _payload())

    assert response.status_code == 401
    assert _drafts() == []


def test_spent_link(client, draft_setup):
    """A link sends one draft: after it the link is spent, and a second save
    (another tab of the same link, say) saves nothing"""
    token = _create_link()

    first = _save(client, token, _payload())
    assert first.status_code == 200
    assert first.get_json()["data"]["saves"] == 1
    assert first.get_json()["data"]["maxSaves"] == 1

    assert _get(client, token).get_json()["data"] == {
        "valid": False,
        "reason": "exhausted",
    }
    for base in (first.get_json()["data"]["id"], None):
        assert _save(client, token, _payload(base=base)).status_code == 401

    assert len(_drafts()) == 1


def test_get_returns_the_current_configuration(client, draft_setup):
    """Hospitals, departments and segments with their departments; no draft"""
    token = _create_link()

    response = _get(client, token)

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["valid"] is True
    assert data["schema"] == "demo"
    assert data["saves"] == 0
    assert data["maxSaves"] == segment_draft_service.MAX_SAVES
    assert data["draft"] is None
    assert data["hospitals"] == [{"id": 1, "name": "Hospital Demonstração"}]
    assert {(d["idHospital"], d["idDepartment"]) for d in data["departments"]} == set(
        DEPARTMENTS
    )
    assert {"idHospital": 1, "idDepartment": 4, "name": "Setor Pediatrico 1"} in data[
        "departments"
    ]
    segments = {s["id"]: s for s in data["segments"]}
    assert segments[1]["name"] == "Segmento Adulto"
    assert sorted(d["idDepartment"] for d in segments[1]["departments"]) == [1, 2]
    assert segments[2]["departments"] == [{"idHospital": 1, "idDepartment": 3}]
    # names only: the page is anonymous
    assert set(segments[1]) == {"id", "name", "departments"}


def test_save_writes_a_draft_row(client, draft_setup):
    """The draft is a new row of the link, owned by who generated the link,
    with names normalized; nothing of segmento/segmentosetor changes"""
    token = _create_link()
    before = session.execute(
        text(
            "SELECT idsegmento, fkhospital, fksetor FROM demo.segmentosetor ORDER BY 3"
        )
    ).all()

    response = _save(client, token, _payload())

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["saves"] == 1
    assert datetime.fromisoformat(data["savedAt"]).tzinfo is not None
    [draft] = _drafts()
    assert data["id"] == draft["id"]
    assert draft["created_by"] == CREATED_BY
    assert draft["schema"] == "demo"
    extra = draft["extra"]
    assert extra["action"] == "segment_draft"
    assert extra["link_id"] == int(token.split("-")[0])
    assert extra["version"] == 1
    assert extra["segments"] == [
        {"key": "s1", "id": 1, "name": "Adulto Crítico"},
        {"key": "n1", "id": None, "name": "Pediátrico"},
    ]
    assert len(extra["assignments"]) == 9
    assert {"idHospital": 1, "idDepartment": 7, "segment": None} in extra["assignments"]
    assert extra["note"] == "Neonatal ainda em discussão"
    after = session.execute(
        text(
            "SELECT idsegmento, fkhospital, fksetor FROM demo.segmentosetor ORDER BY 3"
        )
    ).all()
    session_commit()
    assert after == before


def test_get_starts_from_the_pending_draft(client, draft_setup):
    """A new link opens the draft the previous one sent"""
    token = _create_link()
    id_draft = _save(client, token, _payload()).get_json()["data"]["id"]

    data = _get(client, _create_link(secret="ab" * 24)).get_json()["data"]

    assert data["saves"] == 0
    assert data["draft"]["id"] == id_draft
    # with its offset: a time the page can show in any timezone
    assert datetime.fromisoformat(data["draft"]["savedAt"]).tzinfo is not None
    assert data["draft"]["segments"][1] == {
        "key": "n1",
        "id": None,
        "name": "Pediátrico",
    }
    assert data["draft"]["note"] == "Neonatal ainda em discussão"


def test_a_new_link_continues_the_pending_draft(client, draft_setup):
    """The pending draft is the schema's, whatever link saved it"""
    old = _create_link()
    id_draft = _save(client, old, _payload()).get_json()["data"]["id"]
    new = _create_link(secret="ab" * 24)

    data = _get(client, new).get_json()["data"]

    assert data["draft"]["id"] == id_draft
    assert data["saves"] == 0
    response = _save(client, new, _payload(base=id_draft))
    assert response.status_code == 200


@pytest.mark.parametrize("action", ["apply_segment_draft", "discard_segment_draft"])
def test_applied_or_discarded_draft_is_no_longer_pending(client, draft_setup, action):
    """After the admin closes a draft the page starts from the configuration,
    and a save based on the closed draft is refused"""
    id_draft = _save(client, _create_link(), _payload()).get_json()["data"]["id"]
    token = _create_link(secret="ab" * 24)
    _close(action, id_draft)

    assert _get(client, token).get_json()["data"]["draft"] is None
    stale = _save(client, token, _payload(base=id_draft))
    assert stale.status_code == 409
    # a refused save does not spend the link
    fresh = _save(client, token, _payload(base=None))
    assert fresh.status_code == 200
    later = _get(client, _create_link(secret="cd" * 24)).get_json()["data"]
    assert later["draft"]["id"] == fresh.get_json()["data"]["id"]


@pytest.mark.parametrize(
    "extra",
    [
        {"action": "segment_draft", "link_id": 0, "version": 99, "anything": []},
        {"action": "segment_draft", "link_id": 0, "segments": []},
    ],
)
def test_draft_of_an_unknown_format_is_no_draft_to_start_from(
    client, draft_setup, extra
):
    """A row the page did not write in this format is no draft to start from,
    nor a base to save on: the page, which started from no draft, saves over
    it (otherwise nothing would ever save again)"""
    token = _create_link()
    id_draft = _insert(extra)

    assert _get(client, token).get_json()["data"]["draft"] is None
    assert _save(client, token, _payload(base=id_draft)).status_code == 409
    assert _drafts()[-1]["id"] == id_draft
    response = _save(client, token, _payload(base=None))
    assert response.status_code == 200
    assert _drafts()[-1]["id"] == response.get_json()["data"]["id"]


def test_get_offers_the_segment_catalog(client, draft_setup):
    """The names a hospital can choose: two standard, four optional"""
    token = _create_link()

    catalog = _get(client, token).get_json()["data"]["catalog"]

    assert catalog == [
        {"name": "Adulto", "standard": True},
        {"name": "Pediátrico", "standard": True},
        {"name": "Quimioterápico", "standard": False},
        {"name": "Ambulatorial", "standard": False},
        {"name": "Adulto Crítico", "standard": False},
        {"name": "Neonatologia", "standard": False},
    ]


def test_existing_segments_keep_their_names(client, draft_setup):
    """A segment of the schema out of the catalog is kept as it is named"""
    token = _create_link()
    payload = _payload(
        segments=[
            {"key": "s1", "id": 1, "name": "Segmento  Adulto"},
            {"key": "s2", "id": 2, "name": "Segmento Adulto CPOE"},
            {"key": "n1", "id": None, "name": "Neonatologia"},
        ],
        assignments=[
            _assignment(id_department, "s1") for _, id_department in DEPARTMENTS
        ],
    )

    response = _save(client, token, payload)

    assert response.status_code == 200
    assert [s["name"] for s in _drafts()[0]["extra"]["segments"]] == [
        "Segmento Adulto",
        "Segmento Adulto CPOE",
        "Neonatologia",
    ]


# a segment of the test (ids >= 9000 are removed by conftest)
INACTIVE_SEGMENT = 9101


@pytest.fixture
def inactive_segment():
    """An inactive segment (status 0) of the schema, removed afterwards"""
    session.execute(
        text(
            "INSERT INTO demo.segmento (idsegmento, nome, status, tp_segmento, cpoe) "
            "VALUES (:id, 'ZZTEST Segmento Inativo', 0, 1, false)"
        ),
        {"id": INACTIVE_SEGMENT},
    )
    session_commit()
    yield
    session.execute(
        text("DELETE FROM demo.segmento WHERE idsegmento = :id"),
        {"id": INACTIVE_SEGMENT},
    )
    session_commit()


def test_inactive_segment_is_out_of_the_page(client, draft_setup, inactive_segment):
    """An inactive segment is not offered, a draft naming it is refused, and
    a stored draft that names it (inactivated after the send) loses it"""
    token = _create_link()

    data = _get(client, token).get_json()["data"]
    assert INACTIVE_SEGMENT not in {s["id"] for s in data["segments"]}

    payload = _payload(
        segments=[{"key": "s9", "id": INACTIVE_SEGMENT, "name": "Adulto"}],
        assignments=[
            _assignment(id_department, "s9") for _, id_department in DEPARTMENTS
        ],
    )
    assert _save(client, token, payload).status_code == 400

    _insert(
        {
            "action": "segment_draft",
            "link_id": 0,
            "version": 1,
            "segments": [
                {"key": "s1", "id": 1, "name": "Adulto"},
                {"key": "s9", "id": INACTIVE_SEGMENT, "name": "Pediátrico"},
            ],
            "assignments": [_assignment(1, "s1"), _assignment(2, "s9")],
            "note": None,
        }
    )
    draft = _get(client, token).get_json()["data"]["draft"]
    assert [s["key"] for s in draft["segments"]] == ["s1"]
    assert _assignment(2, None) in draft["assignments"]


# active segments of the test named like a catalog segment, with the case and
# spaces a name typed in admin may have; admin does not keep names unique, so
# the second one has the same name
CATALOG_NAMED_SEGMENT = 9102
SAME_NAMED_SEGMENT = 9103


@pytest.fixture
def catalog_named_segment():
    """Two active segments (status 1: the CI schema has the column NOT NULL)
    named " adulto " and "ADULTO",
    removed afterwards"""
    for id_segment, name in (
        (CATALOG_NAMED_SEGMENT, " adulto "),
        (SAME_NAMED_SEGMENT, "ADULTO"),
    ):
        session.execute(
            text(
                "INSERT INTO demo.segmento (idsegmento, nome, status, tp_segmento, cpoe) "
                "VALUES (:id, :name, 1, 1, false)"
            ),
            {"id": id_segment, "name": name},
        )
    session_commit()
    yield
    session.execute(
        text("DELETE FROM demo.segmento WHERE idsegmento IN (:a, :b)"),
        {"a": CATALOG_NAMED_SEGMENT, "b": SAME_NAMED_SEGMENT},
    )
    session_commit()


def _all_to(key: str) -> list[dict]:
    """Every department of the demo hospital in one segment"""
    return [_assignment(id_department, key) for _, id_department in DEPARTMENTS]


def test_a_new_segment_cannot_take_the_name_of_one_left_out(
    client, draft_setup, catalog_named_segment
):
    """A removed segment is never deleted on apply: a new segment with its
    name (ignoring case and spaces) would leave the schema with two"""
    token = _create_link()

    left_out = _save(
        client,
        token,
        _payload(
            segments=[{"key": "n1", "id": None, "name": "Adulto"}],
            assignments=_all_to("n1"),
        ),
    )
    assert left_out.status_code == 400
    assert "já existe" in left_out.get_json()["message"]
    assert _drafts() == []

    kept = _save(
        client,
        token,
        _payload(
            segments=[
                {"key": "s9102", "id": CATALOG_NAMED_SEGMENT, "name": "adulto"},
                {"key": "n1", "id": None, "name": "Pediátrico"},
            ],
            assignments=_all_to("s9102"),
        ),
    )
    assert kept.status_code == 200
    # kept with its own name: stored as it is, so applying renames nothing
    assert _drafts()[0]["extra"]["segments"][0]["name"] == " adulto "


def test_a_renamed_segment_cannot_take_the_name_of_one_left_out(
    client, draft_setup, catalog_named_segment
):
    """The same holds for an existing segment renamed; one that keeps its own
    name never clashes, though a segment of that name is left out (admin
    does not keep names unique)"""
    token = _create_link(secret="ab" * 24)

    renamed = _save(
        client,
        token,
        _payload(
            segments=[{"key": "s1", "id": 1, "name": "Adulto"}],
            assignments=_all_to("s1"),
        ),
    )
    assert renamed.status_code == 400
    assert _drafts() == []

    own_name = _save(
        client,
        token,
        _payload(
            segments=[{"key": "s9103", "id": SAME_NAMED_SEGMENT, "name": "ADULTO"}],
            assignments=_all_to("s9103"),
        ),
    )
    assert own_name.status_code == 200


def test_a_served_draft_never_names_two_segments_alike(
    client, draft_setup, catalog_named_segment
):
    """A name taken since the draft was saved (a segment renamed in admin) is
    not served twice: an existing segment falls back to its current name, or
    is left out when that is taken too, and a new segment named like a kept
    one or like a segment the draft leaves out is left out; the page can save
    what it gets"""
    token = _create_link()
    id_draft = _insert(
        {
            "action": "segment_draft",
            "link_id": 0,
            "version": 1,
            "segments": [
                {"key": "s9102", "id": CATALOG_NAMED_SEGMENT, "name": "Adulto"},
                # "Adulto" is taken: back to its current name
                {"key": "s1", "id": 1, "name": "Adulto"},
                # its current name ("ADULTO") is taken too: left out
                {"key": "s9103", "id": SAME_NAMED_SEGMENT, "name": "Adulto"},
                {"key": "n1", "id": None, "name": "adulto"},
                {"key": "n2", "id": None, "name": "Adulto"},
                {"key": "n3", "id": None, "name": "Neonatologia"},
            ],
            "assignments": [
                _assignment(1, "s9102"),
                _assignment(2, "s1"),
                _assignment(3, "s9103"),
                _assignment(4, "n2"),
                _assignment(5, "n3"),
            ],
            "note": None,
        }
    )

    draft = _get(client, token).get_json()["data"]["draft"]

    assert draft["segments"] == [
        {"key": "s9102", "id": CATALOG_NAMED_SEGMENT, "name": "Adulto"},
        {"key": "s1", "id": 1, "name": "Segmento Adulto"},
        {"key": "n3", "id": None, "name": "Neonatologia"},
    ]
    assert draft["assignments"] == [
        _assignment(1, "s9102"),
        _assignment(2, "s1"),
        _assignment(3, None),
        _assignment(4, None),
        _assignment(5, "n3"),
    ]
    response = _save(
        client,
        token,
        {
            "baseDraftId": id_draft,
            "segments": draft["segments"],
            "assignments": draft["assignments"],
        },
    )
    assert response.status_code == 200


def test_a_served_draft_takes_no_name_of_a_segment_left_out(
    client, draft_setup, catalog_named_segment
):
    """A segment the draft leaves out was renamed by the staff after the send:
    a new segment of that name is served without it, an existing one renamed
    to it goes back to its current name, and one keeping its own name stays"""
    token = _create_link()
    id_draft = _insert(
        {
            "action": "segment_draft",
            "link_id": 0,
            "version": 1,
            "segments": [
                {"key": "s1", "id": 1, "name": "Adulto"},
                {"key": "s9103", "id": SAME_NAMED_SEGMENT, "name": "ADULTO"},
                {"key": "n1", "id": None, "name": "Adulto"},
            ],
            "assignments": [
                _assignment(1, "s1"),
                _assignment(2, "s9103"),
                _assignment(3, "n1"),
            ],
            "note": None,
        }
    )

    draft = _get(client, token).get_json()["data"]["draft"]

    assert draft["segments"] == [
        {"key": "s1", "id": 1, "name": "Segmento Adulto"},
        {"key": "s9103", "id": SAME_NAMED_SEGMENT, "name": "ADULTO"},
    ]
    assert draft["assignments"] == [
        _assignment(1, "s1"),
        _assignment(2, "s9103"),
        _assignment(3, None),
    ]
    response = _save(
        client,
        token,
        {
            "baseDraftId": id_draft,
            "segments": draft["segments"],
            "assignments": draft["assignments"],
        },
    )
    assert response.status_code == 200


def _assignment(id_department: int, segment: str | None):
    """One assignment of the demo hospital"""
    return {"idHospital": 1, "idDepartment": id_department, "segment": segment}


@pytest.mark.parametrize(
    "changes",
    [
        # catalog names and departments in a segment of the draft below: each
        # case is refused by the check it names, not by the catalog nor by an
        # assignment to a key the draft does not have
        # a segment id that is not one of the schema's
        {
            "segments": [{"key": "s1", "id": 9999, "name": "Adulto"}],
            "assignments": _all_to("s1"),
        },
        # the same existing segment twice
        {
            "segments": [
                {"key": "s1", "id": 1, "name": "Adulto"},
                {"key": "s2", "id": 1, "name": "Pediátrico"},
            ],
            "assignments": _all_to("s2"),
        },
        # the same key twice
        {
            "segments": [
                {"key": "s1", "id": 1, "name": "Adulto"},
                {"key": "s1", "id": None, "name": "Pediátrico"},
            ],
            "assignments": _all_to("s1"),
        },
        # the same name twice
        {
            "segments": [
                {"key": "s1", "id": 1, "name": "Pediátrico"},
                {"key": "n1", "id": None, "name": " Pediátrico "},
            ]
        },
        # a new segment whose name is not one of the catalog
        {"segments": [{"key": "n1", "id": None, "name": "UTI Adulto"}]},
        # a catalog name in another case is another name
        {"segments": [{"key": "n1", "id": None, "name": "adulto"}]},
        # an existing segment renamed to a name out of the catalog
        {"segments": [{"key": "s1", "id": 1, "name": "UTI Adulto"}]},
        # a name of spaces only
        {"segments": [{"key": "n1", "id": None, "name": "   "}]},
        # a department that does not exist
        {"assignments": [_assignment(9999, None)]},
        # a department of another hospital
        {"assignments": [{"idHospital": 2, "idDepartment": 1, "segment": None}]},
        # the same department twice
        {"assignments": [_assignment(1, "s1"), _assignment(1, None)]},
        # a key that is not a segment of the draft
        {"assignments": [_assignment(1, "zz")]},
    ],
)
def test_draft_the_schema_refutes_is_not_saved(client, draft_setup, changes):
    """400 and nothing saved"""
    token = _create_link()

    response = _save(client, token, _payload(**changes))

    assert response.status_code == 400
    assert response.get_json()["status"] == "error"
    assert _drafts() == []


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        "draft",
        {},
        {"segments": [], "assignments": [], "note": "x" * 2001},
        {"segments": [{"key": "UPPER", "id": None, "name": "A"}], "assignments": []},
        {"segments": [{"key": "n1", "id": None, "name": "x" * 251}], "assignments": []},
        {"segments": [], "assignments": [{"idHospital": "a", "idDepartment": 1}]},
        {
            "segments": [
                {"key": f"n{i}", "id": None, "name": f"S{i}"} for i in range(101)
            ],
            "assignments": [],
        },
    ],
)
def test_malformed_draft_is_refused(client, draft_setup, payload):
    """What the request model refuses: 400, never a crash"""
    token = _create_link()

    response = _save(client, token, payload)

    assert response.status_code == 400
    assert _drafts() == []


def test_empty_draft_is_a_draft(client, draft_setup):
    """No segment and no department is something the hospital may propose"""
    token = _create_link()

    response = _save(client, token, {"segments": [], "assignments": []})

    assert response.status_code == 200
    assert _drafts()[0]["extra"]["note"] is None


def test_audit_table_is_only_inserted_into_never_updated_or_locked(client, draft_setup):
    """The application's database user has INSERT and SELECT on the audit
    table, not UPDATE (nor row locks, which ask for it): the test database
    connects as a superuser and would let both through, so the statements are
    checked."""
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        """Keep what the application sends to the database"""
        statements.append(" ".join(statement.split()).lower())

    # a link sends one draft: this one continues the draft of a previous link
    id_first = _save(client, _create_link(), _payload()).get_json()["data"]["id"]
    token = _create_link(secret="ab" * 24)
    with mobile_app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        _get(client, token)
        _save(client, token, _payload(base=id_first))
        _get(client, token)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    on_audit = [s for s in statements if "schema_config_audit" in s]
    assert any(s.startswith("insert into public.schema_config_audit") for s in on_audit)
    assert not [s for s in on_audit if s.startswith(("update", "delete"))]
    assert not [s for s in statements if "for update" in s or "for share" in s]
    # what serializes the saves instead: advisory locks
    assert [s for s in statements if "pg_advisory_xact_lock" in s]
    # nothing written to the schema's segment tables
    assert not [
        s
        for s in statements
        if s.startswith(("insert", "update", "delete")) and "segment" in s
    ]
    assert len(_drafts()) == 2


def test_draft_is_served_against_the_schema_as_it_is_now(client, draft_setup):
    """A segment of the draft deleted since, or a new one out of the catalog
    (their departments come back with no segment), and a department that no
    longer exists are left out, so the page can save again; the row itself is
    not changed"""
    token = _create_link()
    id_draft = _insert(
        {
            "action": "segment_draft",
            # sent through a previous link: this one has not sent its draft yet
            "link_id": 0,
            "version": 1,
            "segments": [
                {"key": "s1", "id": 1, "name": "Adulto"},
                {"key": "s9", "id": 9999, "name": "Apagado"},
                {"key": "n1", "id": None, "name": "Neonatologia"},
                {"key": "n2", "id": None, "name": "Fora do catálogo"},
            ],
            "assignments": [
                _assignment(1, "s1"),
                _assignment(2, "s9"),
                _assignment(3, "n1"),
                _assignment(4, "n2"),
                _assignment(9999, "n1"),
            ],
            "note": None,
        }
    )

    draft = _get(client, token).get_json()["data"]["draft"]

    assert draft["id"] == id_draft
    assert [s["key"] for s in draft["segments"]] == ["s1", "n1"]
    assert draft["assignments"] == [
        _assignment(1, "s1"),
        _assignment(2, None),
        _assignment(3, "n1"),
        _assignment(4, None),
    ]
    assert len(_drafts()[0]["extra"]["segments"]) == 4
    # what the page sends back from it is accepted
    response = _save(
        client,
        token,
        {
            "baseDraftId": id_draft,
            "segments": draft["segments"],
            "assignments": draft["assignments"],
        },
    )
    assert response.status_code == 200
