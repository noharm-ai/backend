"""Tests: the antimicrobial items of an admission
(``antimicrobial_repository.get_admission_antimicrobials``), which every view
of the follow-up reads (timeline, summary, the rule).

The query must reach the prescription items (``presmed``) only through the
admission's prescriptions: joined to the drug attributes and the drug by the
bare ``presmed.fkmedicamento``, the planner may start from the antimicrobial
drugs instead and read every item of them in the schema's history, which on a
long admission of a large schema takes seconds. The joins use
``presmed.fkmedicamento + 0`` to keep it off that plan; these tests pin the
rows it returns and that the expression stays in the SQL.
"""

import re
from datetime import timedelta

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from models.main import db, dbSession
from repository.infection_control import antimicrobial_repository
from tests.integration.infection_control.helpers import (
    ADULT_SEGMENT,
    ANTIMICROBIAL_DRUG,
    DEPARTMENT_BY_SEGMENT,
    OTHER_DRUG,
    PATIENT_ID,
    _day,
    _prescribe,
)
from tests.utils.utils_test_prescription import (
    create_prescription,
    create_prescription_drug,
    test_counters,
)
from utils.static_context import static_user_context


def _prescribe_flagged(admission_number, date, **flags):
    """A prescription of the admission holding the antimicrobial, marked as
    aggregated (``agg=True``) or conciliation (``concilia="s"``)"""
    id_prescription = test_counters["id_prescription"]
    test_counters["id_prescription"] += 1

    create_prescription(
        id=id_prescription,
        admissionNumber=admission_number,
        idPatient=PATIENT_ID,
        idSegment=ADULT_SEGMENT,
        idDepartment=DEPARTMENT_BY_SEGMENT[ADULT_SEGMENT],
        date=date,
        expire=date + timedelta(days=1),
        **flags,
    )
    create_prescription_drug(
        id=int(f"{id_prescription}001"),
        idPrescription=id_prescription,
        idDrug=ANTIMICROBIAL_DRUG,
        idSegment=ADULT_SEGMENT,
        idMeasureUnit="1",
        idFrequency="3",
        dose=2.0,
    )
    return id_prescription


def _antimicrobials(admission_number):
    """(prescription, item, drug) of each row the repository returns, in its
    order"""
    with static_user_context("demo"):
        dbSession.setSchema("demo")
        rows = [
            (row.id_prescription, row.id_prescription_drug, row.id_drug)
            for row in antimicrobial_repository.get_admission_antimicrobials(
                admission_number=admission_number
            )
        ]
        db.session.remove()
    return rows


@pytest.fixture
def statements():
    """The SQL statements (whitespace collapsed) and their parameters executed
    while the test runs"""
    executed = []

    def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ARG001
        """Keeps the statement and its parameters"""
        executed.append((" ".join(statement.split()), parameters))

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield executed
    finally:
        event.remove(Engine, "before_cursor_execute", record)


def test_returns_the_admission_antimicrobial_items_in_order(
    admission, second_admission
):
    """Every antimicrobial item of the admission's real prescriptions, oldest
    prescription first and then by item; aggregated and conciliation
    prescriptions, other drugs and other admissions are left out"""
    # the newer prescription is created first, so its id is the lower one: the
    # order is by date, not by id
    newer = _prescribe(admission, _day(-1), _day(1))
    older = _prescribe(
        admission,
        _day(-3),
        _day(-2),
        drugs=(ANTIMICROBIAL_DRUG, OTHER_DRUG, ANTIMICROBIAL_DRUG),
    )
    _prescribe_flagged(admission, _day(-2), agg=True)
    _prescribe_flagged(admission, _day(-2), concilia="s")
    _prescribe(second_admission, _day(-2), _day(-1))

    assert newer < older
    assert _antimicrobials(admission) == [
        (older, int(f"{older}001"), ANTIMICROBIAL_DRUG),
        (older, int(f"{older}003"), ANTIMICROBIAL_DRUG),
        (newer, int(f"{newer}001"), ANTIMICROBIAL_DRUG),
    ]


def test_items_are_reached_only_through_the_admission_prescriptions(
    admission, statements
):
    """The drug attributes and the drug are joined to an expression of the
    item's drug (``+ 0``), not to the bare indexed column: the planner can't
    start from the antimicrobial drugs and read every item of them"""
    _prescribe(admission, _day(-1), _day(1))

    statements.clear()
    assert len(_antimicrobials(admission)) == 1

    queries = [
        (statement, parameters)
        for statement, parameters in statements
        if "JOIN demo.medatributos" in statement
    ]
    assert len(queries) == 1
    statement, parameters = queries[0]

    for joined in ("medatributos", "medicamento"):
        match = re.search(
            rf"demo\.{joined}\.fkmedicamento = "
            r"demo\.presmed\.fkmedicamento \+ %\((\w+)\)s",
            statement,
        )
        assert match, f"{joined} joined to the bare presmed.fkmedicamento"
        assert parameters[match.group(1)] == 0
