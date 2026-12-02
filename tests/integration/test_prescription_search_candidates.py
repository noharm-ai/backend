"""Integration tests for the prescription arms of GET /prescriptions/search
(``prescription_service.search`` and ``_search_candidate_ids``).

The term matches a prescription id, or an admission number (its 5 newest
aggregated prescriptions already in effect). The two arms are looked up apart
(one OR defeats both indexes on a large schema), so these tests pin what the
split must keep from the single OR: the same rows, in date order, with the
same priority, at most 5, and a prescription matching both arms only once.
The conciliation row is still listed with them.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from models.prescription import Patient
from tests.conftest import session, session_commit
from tests.utils.utils_test_prescription import create_prescription

# 992xxx: a block no other test uses, inside the cleanup range (>= 100000)
ADMISSION = 992001

# seven aggregated prescriptions in effect, newest first (index = days ago)
AGG_IDS = [992101, 992102, 992103, 992104, 992105, 992106, 992107]
PRESC_AGG_FUTURE = 992110
PRESC_REGULAR = 992111
PRESC_CONCILIA = 992112

# an admission whose number is also the id of one of its own aggregated
# prescriptions: that prescription matches both arms
SELF_ADMISSION = 992201
SELF_OLDER = 992202

# a prescription id that is also the number of another admission with more
# than 5 aggregated prescriptions, all newer than it
SHARED_KEY = 992301
SHARED_ADMISSION_OF_KEY = 992302
SHARED_AGG_IDS = [992311, 992312, 992313, 992314, 992315, 992316]


def _patient(admission_number: int):
    """Add a fictitious patient for the admission."""
    patient = Patient()
    patient.admissionNumber = admission_number
    patient.idPatient = 1
    patient.idHospital = 1
    patient.admissionDate = datetime(2021, 3, 1)
    patient.birthdate = datetime(1975, 1, 2)
    patient.gender = "M"
    session.add(patient)
    session_commit()


@pytest.fixture
def seed_candidates():
    """Create the admissions and prescriptions every test below searches."""
    now = datetime.now()

    _patient(ADMISSION)
    for days_ago, id_prescription in enumerate(AGG_IDS):
        create_prescription(
            id=id_prescription,
            admissionNumber=ADMISSION,
            idPatient=1,
            date=now - timedelta(days=days_ago, hours=1),
            agg=True,
        )
    # newer than all, but in the future: never listed by admission
    create_prescription(
        id=PRESC_AGG_FUTURE,
        admissionNumber=ADMISSION,
        idPatient=1,
        date=now + timedelta(days=2),
        agg=True,
    )
    # newer than all, but not aggregated: never listed by admission
    create_prescription(
        id=PRESC_REGULAR,
        admissionNumber=ADMISSION,
        idPatient=1,
        date=now - timedelta(minutes=10),
    )
    create_prescription(
        id=PRESC_CONCILIA,
        admissionNumber=ADMISSION,
        idPatient=1,
        date=now - timedelta(days=10),
        concilia="s",
    )

    _patient(SELF_ADMISSION)
    create_prescription(
        id=SELF_ADMISSION,
        admissionNumber=SELF_ADMISSION,
        idPatient=1,
        date=now - timedelta(hours=1),
        agg=True,
    )
    create_prescription(
        id=SELF_OLDER,
        admissionNumber=SELF_ADMISSION,
        idPatient=1,
        date=now - timedelta(days=1),
        agg=True,
    )

    _patient(SHARED_ADMISSION_OF_KEY)
    create_prescription(
        id=SHARED_KEY,
        admissionNumber=SHARED_ADMISSION_OF_KEY,
        idPatient=1,
        date=now - timedelta(days=30),
    )
    _patient(SHARED_KEY)
    for days_ago, id_prescription in enumerate(SHARED_AGG_IDS):
        create_prescription(
            id=id_prescription,
            admissionNumber=SHARED_KEY,
            idPatient=1,
            date=now - timedelta(days=days_ago, hours=1),
            agg=True,
        )

    yield

    session.execute(
        text("DELETE FROM demo.prescricao WHERE fkprescricao BETWEEN :first AND :last"),
        {"first": 992000, "last": 992999},
    )
    session.execute(
        text("DELETE FROM demo.pessoa WHERE nratendimento BETWEEN :first AND :last"),
        {"first": 992000, "last": 992999},
    )
    session_commit()


def _search(client, headers, term):
    """Call the fast search and return the prescription rows of the answer."""
    response = client.get(f"/prescriptions/search?term={term}", headers=headers)
    assert response.status_code == 200

    return [
        item for item in response.get_json()["data"] if item["type"] == "prescription"
    ]


def _ids(rows):
    """The returned prescription ids, in order."""
    return [row["idPrescription"] for row in rows]


def test_search_by_id_returns_only_that_prescription(
    client, analyst_headers, seed_candidates
):
    """An id that is no admission number lists that prescription alone, even
    when it is not aggregated."""
    rows = _search(client, analyst_headers, PRESC_REGULAR)

    assert _ids(rows) == [str(PRESC_REGULAR)]
    assert rows[0]["admissionNumber"] == ADMISSION
    assert rows[0]["agg"] is None


def test_search_by_admission_lists_newest_five_aggregated(
    client, analyst_headers, seed_candidates
):
    """An admission number lists its 5 newest aggregated prescriptions in
    effect, newest first; the future-dated and the not aggregated ones are left
    out. The conciliation has priority 1, so it comes right after the newest
    one (the final order is priority, then conciliation last)."""
    rows = _search(client, analyst_headers, ADMISSION)
    aggregated = [row for row in rows if row["concilia"] is None]

    assert _ids(aggregated) == [str(i) for i in AGG_IDS[:5]]
    dates = [row["date"] for row in aggregated]
    assert dates == sorted(dates, reverse=True)

    assert _ids(rows) == [
        str(AGG_IDS[0]),
        str(PRESC_CONCILIA),
        *[str(i) for i in AGG_IDS[1:5]],
    ]
    assert rows[1]["concilia"] == "s"


def test_search_matching_both_arms_lists_prescription_once(
    client, analyst_headers, seed_candidates
):
    """A prescription whose id is its own admission number matches both arms
    and is listed once, before the older one of the admission."""
    rows = _search(client, analyst_headers, SELF_ADMISSION)

    assert _ids(rows) == [str(SELF_ADMISSION), str(SELF_OLDER)]


def test_search_id_older_than_five_admission_rows_is_left_out(
    client, analyst_headers, seed_candidates
):
    """With a term that is both an id and another admission's number, the 5
    newest of all the matches are kept: an id older than 5 aggregated
    prescriptions of that admission is not listed (as before the split)."""
    rows = _search(client, analyst_headers, SHARED_KEY)

    assert _ids(rows) == [str(i) for i in SHARED_AGG_IDS[:5]]
    assert str(SHARED_KEY) not in _ids(rows)
