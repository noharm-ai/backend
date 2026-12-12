"""Tests: prescription item notes and form (PUT /prescriptions/drug/<id>)

The prescription screen calls this endpoint to keep the pharmacist's note on a
prescribed drug (``notes``, a row of ``observacao`` keyed by the item, outlier 0)
and the item's pharmacy form (``form``, on ``presmed``). Each key is optional and
applied only when present. The item must exist, and the caller must be
authorized on the item's segment (the demo schema runs with
AUTHORIZATION_SEGMENT on; demo user 1 is authorized on segments 1 and 2 only).

Only a request against the seeded item was covered before: these tests reach
the first note of an item, the form, the segment refusal and the unknown item.
"""

from sqlalchemy import text

from models.appendix import Notes
from models.prescription import PrescriptionDrug
from tests.conftest import session, session_commit
from tests.utils.utils_test_prescription import (
    create_prescription,
    create_prescription_drug,
    test_counters,
)

AUTHORIZED_SEGMENT = 1
UNAUTHORIZED_SEGMENT = 99

# a presmed id the endpoint will never find
UNKNOWN_PD_ID = 100999998

ID_DRUG = 3

A_FORM = {"tp": "comprimido", "quantidade": 1}


def _url(id_prescription_drug) -> str:
    """The endpoint of one prescription item"""
    return f"/prescriptions/drug/{id_prescription_drug}"


def _create_drug(id_segment=AUTHORIZED_SEGMENT):
    """Create a prescription holding one drug; return (item id, admission number).

    The segment is written with an UPDATE because the presmed BEFORE INSERT
    trigger recomputes idsegmento from the department.
    """
    id_prescription = test_counters["id_prescription"]
    admission_number = test_counters["admission_number"]
    test_counters["id_prescription"] += 1
    test_counters["admission_number"] += 1

    create_prescription(
        id=id_prescription,
        admissionNumber=admission_number,
        idPatient=1,
    )
    drug = create_prescription_drug(
        id=int(f"{id_prescription}001"),
        idPrescription=id_prescription,
        idDrug=ID_DRUG,
    )

    drug.idSegment = id_segment
    session_commit()

    return drug.id, admission_number


def _notes_of(id_prescription_drug) -> list[Notes]:
    """The observacao rows kept for a prescription item"""
    session.expire_all()
    return (
        session.query(Notes)
        .filter(Notes.idPrescriptionDrug == id_prescription_drug)
        .all()
    )


def _reload(id_prescription_drug) -> PrescriptionDrug:
    """Read a prescription item back, ignoring the test session cache"""
    session.expire_all()
    return (
        session.query(PrescriptionDrug)
        .filter(PrescriptionDrug.id == id_prescription_drug)
        .first()
    )


def _demo_user_id() -> int:
    """The id of the user the test logins are made with"""
    return session.execute(
        text("SELECT idusuario FROM public.usuario WHERE email = 'demo'")
    ).scalar()


def _cleanup_notes(id_prescription_drug):
    """Remove the observacao rows a test wrote (the item ids are test-only)"""
    session.execute(
        text("DELETE FROM demo.observacao WHERE fkpresmed = :id"),
        {"id": id_prescription_drug},
    )
    session_commit()


def test_first_note_creates_the_item_observation(client, analyst_headers):
    """The first note of an item creates its observacao row (outlier 0)"""
    id_pd, admission_number = _create_drug()

    try:
        response = client.put(
            _url(id_pd),
            json={
                "notes": "Conferir função renal",
                "idDrug": ID_DRUG,
                "admissionNumber": admission_number,
            },
            headers=analyst_headers,
        )

        assert response.status_code == 200
        assert str(response.get_json()["data"]) == str(id_pd)

        notes = _notes_of(id_pd)
        assert len(notes) == 1
        assert notes[0].idOutlier == 0
        assert notes[0].notes == "Conferir função renal"
        assert notes[0].idDrug == ID_DRUG
        assert notes[0].admissionNumber == admission_number
        assert notes[0].user == _demo_user_id()
        assert notes[0].update is not None
    finally:
        _cleanup_notes(id_pd)


def test_a_new_note_replaces_the_previous_one(client, analyst_headers):
    """Saving again rewrites the same row instead of adding another"""
    id_pd, admission_number = _create_drug()
    payload = {"idDrug": ID_DRUG, "admissionNumber": admission_number}

    try:
        first = client.put(
            _url(id_pd), json={**payload, "notes": "primeira"}, headers=analyst_headers
        )
        second = client.put(
            _url(id_pd), json={**payload, "notes": "segunda"}, headers=analyst_headers
        )

        assert first.status_code == 200
        assert second.status_code == 200

        notes = _notes_of(id_pd)
        assert len(notes) == 1
        assert notes[0].notes == "segunda"
    finally:
        _cleanup_notes(id_pd)


def test_a_note_can_be_cleared(client, analyst_headers):
    """A null note empties the text of the row kept for the item"""
    id_pd, admission_number = _create_drug()
    payload = {"idDrug": ID_DRUG, "admissionNumber": admission_number}

    try:
        client.put(
            _url(id_pd), json={**payload, "notes": "a apagar"}, headers=analyst_headers
        )
        response = client.put(
            _url(id_pd), json={**payload, "notes": None}, headers=analyst_headers
        )

        assert response.status_code == 200
        notes = _notes_of(id_pd)
        assert len(notes) == 1
        assert notes[0].notes is None
    finally:
        _cleanup_notes(id_pd)


def test_form_is_stored_on_the_item(client, analyst_headers):
    """The form is written on presmed with who changed it, no note is created"""
    id_pd, _ = _create_drug()

    response = client.put(_url(id_pd), json={"form": A_FORM}, headers=analyst_headers)

    assert response.status_code == 200

    drug = _reload(id_pd)
    assert drug.form == A_FORM
    assert drug.user == _demo_user_id()
    assert drug.update is not None
    assert _notes_of(id_pd) == []


def test_notes_and_form_in_one_request(client, analyst_headers):
    """Both keys in one payload are both applied"""
    id_pd, admission_number = _create_drug()

    try:
        response = client.put(
            _url(id_pd),
            json={
                "notes": "nota e forma",
                "idDrug": ID_DRUG,
                "admissionNumber": admission_number,
                "form": A_FORM,
            },
            headers=analyst_headers,
        )

        assert response.status_code == 200
        assert _reload(id_pd).form == A_FORM
        assert [n.notes for n in _notes_of(id_pd)] == ["nota e forma"]
    finally:
        _cleanup_notes(id_pd)


def test_payload_without_known_keys_changes_nothing(client, analyst_headers):
    """Neither notes nor form: the item is answered and left untouched"""
    id_pd, _ = _create_drug()

    response = client.put(
        _url(id_pd), json={"unrelated": "value"}, headers=analyst_headers
    )

    assert response.status_code == 200
    assert str(response.get_json()["data"]) == str(id_pd)
    assert _reload(id_pd).form is None
    assert _notes_of(id_pd) == []


def test_unknown_item_is_refused(client, analyst_headers):
    """An item that doesn't exist answers 400 and writes no note"""
    response = client.put(
        _url(UNKNOWN_PD_ID),
        json={"notes": "nada", "idDrug": ID_DRUG, "admissionNumber": 1},
        headers=analyst_headers,
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "errors.businessRules"
    assert _notes_of(UNKNOWN_PD_ID) == []


def test_unauthorized_segment_is_refused(client, analyst_headers):
    """An item of a segment the user isn't authorized on answers 401, unchanged"""
    id_pd, admission_number = _create_drug(id_segment=UNAUTHORIZED_SEGMENT)

    response = client.put(
        _url(id_pd),
        json={
            "notes": "sem autorização",
            "idDrug": ID_DRUG,
            "admissionNumber": admission_number,
            "form": A_FORM,
        },
        headers=analyst_headers,
    )

    assert response.status_code == 401
    assert response.get_json()["code"] == "errors.unauthorized"
    assert _reload(id_pd).form is None
    assert _notes_of(id_pd) == []


def test_read_only_role_cannot_write(client, viewer_headers):
    """VIEWER lacks WRITE_PRESCRIPTION: 401 and nothing is written"""
    id_pd, admission_number = _create_drug()

    response = client.put(
        _url(id_pd),
        json={"notes": "leitura", "idDrug": ID_DRUG, "admissionNumber": admission_number},
        headers=viewer_headers,
    )

    assert response.status_code == 401
    assert _notes_of(id_pd) == []
