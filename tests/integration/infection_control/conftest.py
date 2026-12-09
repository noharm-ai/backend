"""Tests: infection control follow-up (ci_* tables)

An admission with a running antimicrobial is followed: prescalc creates its
record as pending and never reviewed (or reopens a closed one); the rule
(applied by the scheduled job, the review save and the backfill) opens one reason per drug without an evaluation and follows stops,
new drugs and discharge, expired evaluations, posology changes (when the
evaluation watches for them) and scheduled review dates; the infectologist's
review evaluates drugs, settles reasons and sets the status (pending while a
reason is open, revised when none is left, closed when no antimicrobial is
running anymore).

Seed data used (demo schema): drug 1 (AMPICILINA + SULBACTAM) is antimicrobial
on segment 1, drug 4 (BISACODIL) is not; the ``second_antimicrobial`` fixture
flags drug 4 as antimicrobial to have two drugs. Segment 2 is the CPOE segment;
the ``cpoe_antimicrobial`` fixture flags drug 1 as antimicrobial there too.
"""

import json
from datetime import datetime, timedelta

import pytest
from sqlalchemy import bindparam, text

from models.enums import FeatureEnum
from security.role import Role
from tests.conftest import get_access, make_headers, session, session_commit
from tests.integration.infection_control.helpers import (
    ADULT_SEGMENT,
    ANTIMICROBIAL_DRUG,
    CPOE_SEGMENT,
    OTHER_DRUG,
    PATIENT_ID,
    REASON_IC,
    REASON_IC_ALTERNATIVE,
    REASON_IC_INACTIVE,
    REASON_IC_SUBSTITUTION,
    REASON_IC_SUBSTITUTION_FLAG,
    REASON_IC_SUSPENSION,
    REASON_NOT_IC,
    REASON_PARENT,
    UNAUTHORIZED_SEGMENT,
)
from tests.utils.utils_test_prescription import test_counters


def _read_features():
    row = session.execute(
        text("SELECT valor FROM demo.memoria WHERE tipo = 'features'")
    ).first()
    return list(row[0]) if row else []


def _write_features(features):
    session.execute(
        text(
            "UPDATE demo.memoria SET valor = CAST(:value AS json) WHERE tipo = 'features'"
        ),
        {"value": json.dumps(features)},
    )
    session_commit()


@pytest.fixture
def infection_control():
    """Enable INFECTION_CONTROL for the demo schema"""
    original = _read_features()
    _write_features(original + [FeatureEnum.INFECTION_CONTROL.value])
    yield
    _write_features(original)


@pytest.fixture
def infection_control_lite():
    """Enable INFECTION_CONTROL_LITE alone for the demo schema (the lite mode)"""
    original = _read_features()
    _write_features(
        [f for f in original if f != FeatureEnum.INFECTION_CONTROL.value]
        + [FeatureEnum.INFECTION_CONTROL_LITE.value]
    )
    yield
    _write_features(original)


def _admit():
    """Admit a synthetic patient ten days ago, removing it (and its follow-up)
    afterwards"""
    admission_number = test_counters["admission_number"]
    test_counters["admission_number"] += 1

    session.execute(
        text(
            "INSERT INTO demo.pessoa "
            "(fkpessoa, nratendimento, dtinternacao, dtnascimento, sexo, peso) "
            "VALUES (:id_patient, :admission, :admission_date, '1970-05-04', 'F', 70)"
        ),
        {
            "id_patient": PATIENT_ID,
            "admission": admission_number,
            "admission_date": datetime.now() - timedelta(days=10),
        },
    )
    session_commit()

    yield admission_number

    for table in (
        "prescricao_evolucao",
        "fila_atendimento",
        "ci_pendencia",
        "ci_avaliacao_atm",
        "ci_revisao",
        "ci_atendimento",
        "pessoa",
        "pessoa_audit",
    ):
        session.execute(
            text(f"DELETE FROM demo.{table} WHERE nratendimento = :admission"),
            {"admission": admission_number},
        )
    session_commit()


@pytest.fixture
def admission():
    """A synthetic patient admitted ten days ago"""
    yield from _admit()


@pytest.fixture
def second_admission():
    """Another synthetic patient admitted ten days ago"""
    yield from _admit()


@pytest.fixture
def third_admission():
    """A third synthetic patient admitted ten days ago"""
    yield from _admit()


def _flag_antimicrobial(id_drug, id_segment, value):
    session.execute(
        text(
            "UPDATE demo.medatributos SET antimicro = :value "
            "WHERE fkmedicamento = :id_drug AND idsegmento = :id_segment"
        ),
        {"value": value, "id_drug": id_drug, "id_segment": id_segment},
    )
    session_commit()


@pytest.fixture
def second_antimicrobial():
    """Flag drug 4 as antimicrobial on the adult segment"""
    _flag_antimicrobial(OTHER_DRUG, ADULT_SEGMENT, True)
    yield OTHER_DRUG
    _flag_antimicrobial(OTHER_DRUG, ADULT_SEGMENT, False)


@pytest.fixture
def cpoe_antimicrobial():
    """Flag the antimicrobial drug on the CPOE segment as well"""
    session.execute(
        text(
            "INSERT INTO demo.medatributos (fkmedicamento, idsegmento, antimicro) "
            "VALUES (:id_drug, :id_segment, true)"
        ),
        {"id_drug": ANTIMICROBIAL_DRUG, "id_segment": CPOE_SEGMENT},
    )
    session_commit()

    yield

    for table in ("medatributos_audit", "medatributos"):
        session.execute(
            text(
                f"DELETE FROM demo.{table} "
                "WHERE fkmedicamento = :id_drug AND idsegmento = :id_segment"
            ),
            {"id_drug": ANTIMICROBIAL_DRUG, "id_segment": CPOE_SEGMENT},
        )
    session_commit()


@pytest.fixture
def admin_utils_headers(client):
    """Headers with the ADMIN role (INTEGRATION_UTILS)"""
    return make_headers(get_access(client, roles=[Role.ADMIN.value]))


def _write_clinical_note_type(id_type, name, active):
    session.execute(
        text(
            "INSERT INTO demo.tipoevolucao "
            "(idtipoevolucao, nome, ativo, created_at, created_by) "
            "VALUES (:id, :name, :active, now(), 0)"
        ),
        {"id": id_type, "name": name, "active": active},
    )
    session_commit()


@pytest.fixture
def clinical_note_types():
    """An active clinical note type and an inactive one; returns their ids"""
    types = {"active": "CI-TESTE", "inactive": "CI-INATIVO"}
    _write_clinical_note_type(types["active"], "Controle de infecção", True)
    _write_clinical_note_type(types["inactive"], "Tipo inativo", False)

    yield types

    session.execute(
        text("DELETE FROM demo.tipoevolucao WHERE idtipoevolucao IN :ids").bindparams(
            bindparam("ids", expanding=True)
        ),
        {"ids": list(types.values())},
    )
    session_commit()


@pytest.fixture
def without_clinical_note_types():
    """No active clinical note type in the schema: the active ones are turned
    off for the test and back on after it"""
    active = [
        row.idtipoevolucao
        for row in session.execute(
            text("SELECT idtipoevolucao FROM demo.tipoevolucao WHERE ativo")
        ).all()
    ]
    statement = text(
        "UPDATE demo.tipoevolucao SET ativo = :active WHERE idtipoevolucao IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    if active:
        session.execute(statement, {"active": False, "ids": active})
        session_commit()

    yield

    if active:
        session.execute(statement, {"active": True, "ids": active})
        session_commit()


@pytest.fixture
def without_multi_clinical_notes(infection_control):
    """INFECTION_CONTROL on and MULTI_CLINICAL_NOTES off"""
    original = _read_features()
    _write_features(
        [f for f in original if f != FeatureEnum.MULTI_CLINICAL_NOTES.value]
    )
    yield
    _write_features(original)


@pytest.fixture
def reasons():
    """Intervention reasons for the review, one of them under a parent"""
    rows = [
        # id, name, parent, active, suspension, substitution, relation, ic
        (REASON_PARENT, "ZZTEST Antimicrobiano", 0, True, False, False, 0, True),
        (REASON_IC, "ZZTEST Espectro", REASON_PARENT, True, False, False, 0, True),
        (REASON_IC_SUSPENSION, "ZZTEST Suspender", 0, True, True, False, 0, True),
        (REASON_NOT_IC, "ZZTEST Diluição", 0, True, False, False, 0, False),
        (REASON_IC_INACTIVE, "ZZTEST Inativo", 0, False, False, False, 0, True),
        (REASON_IC_SUBSTITUTION, "ZZTEST Substituir", 0, True, False, True, 2, True),
        (REASON_IC_ALTERNATIVE, "ZZTEST Alternativa", 0, True, False, False, 1, True),
        (REASON_IC_SUBSTITUTION_FLAG, "ZZTEST Trocar", 0, True, False, True, 0, True),
    ]
    for (
        id_reason,
        name,
        parent,
        active,
        suspension,
        substitution,
        relation_type,
        infection_control,
    ) in rows:
        session.execute(
            text(
                "INSERT INTO demo.motivointervencao "
                "(idmotivointervencao, nome, idmotivomae, ativo, suspensao, "
                "substituicao, tp_relacao, controle_infeccao) "
                "VALUES (:id, :name, :parent, :active, :suspension, "
                ":substitution, :relation_type, :ic)"
            ),
            {
                "id": id_reason,
                "name": name,
                "parent": parent,
                "active": active,
                "suspension": suspension,
                "substitution": substitution,
                "relation_type": relation_type,
                "ic": infection_control,
            },
        )
    session_commit()

    yield

    session.execute(
        text(
            "DELETE FROM demo.motivointervencao "
            "WHERE idmotivointervencao BETWEEN 30100 AND 30199"
        )
    )
    session_commit()


@pytest.fixture
def interventions(admission):
    """Drop the interventions written for the admission"""
    yield
    session.execute(
        text(
            "DELETE FROM demo.intervencao_audit WHERE idintervencao IN "
            "(SELECT idintervencao FROM demo.intervencao WHERE nratendimento = :a)"
        ),
        {"a": admission},
    )
    session.execute(
        text("DELETE FROM demo.intervencao WHERE nratendimento = :a"),
        {"a": admission},
    )
    session_commit()


@pytest.fixture
def unauthorized_segment_antimicrobial():
    """Flag the antimicrobial on the unauthorized segment too, so a drug moved
    there still runs as an antimicrobial"""
    params = {"id_drug": ANTIMICROBIAL_DRUG, "id_segment": UNAUTHORIZED_SEGMENT}
    session.execute(
        text(
            "INSERT INTO demo.medatributos (fkmedicamento, idsegmento, antimicro) "
            "VALUES (:id_drug, :id_segment, true)"
        ),
        params,
    )
    session_commit()

    yield

    for table in ("medatributos_audit", "medatributos"):
        session.execute(
            text(
                f"DELETE FROM demo.{table} "
                "WHERE fkmedicamento = :id_drug AND idsegmento = :id_segment"
            ),
            params,
        )
    session_commit()
