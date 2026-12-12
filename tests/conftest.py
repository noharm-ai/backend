import json
import logging

import pytest
import sqlalchemy
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.flask_config import TestConfig
from config import Config
from mobile import app
from models.enums import FeatureEnum, NoHarmENV
from models.main import User


def pytest_configure(config):  # noqa: ARG001
    if Config.ENV != NoHarmENV.TEST.value:
        pytest.exit(
            f"ENV='{Config.ENV}' — tests must run with ENV=test. Use 'make test' instead of 'pytest' directly.",
            returncode=1,
        )


logging.basicConfig()
logging.getLogger("sqlalchemy.engine").setLevel(logging.ERROR)

engine = sqlalchemy.create_engine(TestConfig.SQLALCHEMY_DATABASE_URI)
DBSession = sessionmaker(bind=engine)
session = DBSession()
session.connection(execution_options={"schema_translate_map": {None: "demo"}})


def make_headers(jwt):
    return {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Authorization": "Bearer {}".format(jwt),
    }


def session_commit():
    session.commit()
    session.connection(execution_options={"schema_translate_map": {None: "demo"}})


@pytest.fixture
def client():
    client = app.test_client()
    yield client


def get_access(client, email="demo", password="demo", roles=["suporte"]):
    mimetype = "application/json"
    headers = {"Content-Type": mimetype, "Accept": mimetype}
    data = {"email": email, "password": password}
    url = "/authenticate"

    _update_roles(email, roles)

    response = client.post(url, data=json.dumps(data), headers=headers)
    my_json = response.data.decode("utf8").replace("'", '"')
    data_response = json.loads(my_json)
    access_token = data_response["access_token"]

    return access_token


def _update_roles(email, roles):
    user = session.query(User).filter_by(email=email).first()
    if user != None:
        user.config = {"roles": roles, "features": [FeatureEnum.STAGING_ACCESS.value]}
        session_commit()


def set_schema_params(value) -> None:
    """Writes the demo schema params record (memoria `schema-params`), as the
    admin project does; None removes it (the code defaults apply)"""
    session.execute(text("DELETE FROM demo.memoria WHERE tipo = 'schema-params'"))
    if value is not None:
        session.execute(
            text(
                "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
                "VALUES ('schema-params', CAST(:value AS json), now(), 0)"
            ),
            {"value": json.dumps(value)},
        )
    session_commit()


@pytest.fixture
def schema_params():
    """Sets the demo schema params for the test (set_schema_params) and removes
    them afterwards: without this fixture the code defaults apply"""
    yield set_schema_params
    set_schema_params(None)


@pytest.fixture(scope="session", autouse=True)
def clean_test_artifacts():
    """Wipe test-generated rows before and after the test session.

    Seed data is preserved. Test-generated prescriptions use IDs >= 100000
    (see tests/utils/utils_test_prescription.py::test_counters).
    """
    _cleanup()
    _setup_test_data()
    yield
    _cleanup()


def _cleanup():
    session.execute(text("DELETE FROM demo.prescricao WHERE fkprescricao >= 100000"))
    session.execute(
        text("DELETE FROM demo.prescricao_audit WHERE fkprescricao >= 100000")
    )

    session.execute(text("DELETE FROM demo.presmed WHERE fkpresmed >= 100000001"))
    session.execute(text("DELETE FROM demo.presmed_audit WHERE fkpresmed >= 100000001"))
    # item notes written against test items (test_prescription_drug_notes.py)
    session.execute(text("DELETE FROM demo.observacao WHERE fkpresmed >= 100000001"))

    session.execute(text("DELETE FROM demo.checkedindex"))

    # infection control follow-up: no seed rows, and prescalc fills it for
    # seed admissions too
    for table in (
        "fila_atendimento",
        "ci_pendencia",
        "ci_avaliacao_atm",
        "ci_revisao",
        "ci_atendimento",
    ):
        session.execute(text(f"DELETE FROM demo.{table}"))

    # regulation indicators panel: no seed rows, filled only by
    # tests/integration/test_reports_regulation.py
    session.execute(text("DELETE FROM demo.rel_painel_juntos"))

    # patients created for conciliation flows (seed admissions stay below 100000)
    session.execute(text("DELETE FROM demo.pessoa WHERE nratendimento >= 100000"))
    session.execute(text("DELETE FROM demo.pessoa_audit WHERE nratendimento >= 100000"))

    session.execute(
        text("DELETE FROM demo.usuario WHERE email LIKE 'test%@example.com'")
    )

    session.execute(
        text("UPDATE demo.prescricao set status = '0' WHERE fkprescricao in (9199, 20)")
    )

    # segments created by tests/integration/test_segment.py (ids >= 9000)
    session.execute(text("DELETE FROM demo.segmento WHERE idsegmento >= 9000"))

    # the schema params record (schema_params fixture)
    session.execute(text("DELETE FROM demo.memoria WHERE tipo = 'schema-params'"))

    # every kind inserted by _setup_test_data, so a re-run does not stack duplicates
    session.execute(
        text(
            "DELETE FROM demo.memoria WHERE tipo IN "
            "('map-origin-solution', 'map-origin-diet', 'map-origin-procedure')"
        )
    )

    session.execute(
        text("DELETE FROM demo.prescricao_evolucao WHERE fkprescricao = 20")
    )

    # Daily activity counters of the synthetic users (ids >= 99900) used by
    # test_user_activity.py; the real users' rows are left alone because the
    # whole suite writes to them on every login
    session.execute(
        text("DELETE FROM public.usuario_atividade WHERE idusuario >= 99900")
    )

    # Login notifications and their dismissal records (ids >= 100000)
    session.execute(text("DELETE FROM public.notifica WHERE idnotifica >= 100000"))
    session.execute(
        text("DELETE FROM public.memoria WHERE tipo LIKE 'info-alert-1000%'")
    )
    session.execute(text("DELETE FROM demo.memoria WHERE tipo LIKE 'info-alert-1000%'"))

    # Admin schema-memory test records (reserved kind prefix, includes _bkp rows)
    session.execute(text("DELETE FROM demo.memoria WHERE tipo LIKE 'zztest-am%'"))

    # Admin custom-report test records (reserved uppercase name prefix)
    session.execute(
        text("DELETE FROM demo.relatorio WHERE nome LIKE 'ZZTEST!_RPT%' ESCAPE '!'")
    )

    # Admin tag test records (reserved uppercase name prefixes)
    session.execute(
        text(
            "DELETE FROM demo.marcador "
            "WHERE nome LIKE 'ZZTEST!_ADMIN%' ESCAPE '!' "
            "OR nome LIKE 'NAVEGACAO!_ZZTEST%' ESCAPE '!'"
        )
    )

    # Unit-conversion test records (IDs >= 90000)
    session.execute(text("DELETE FROM demo.medatributos WHERE fkmedicamento >= 90000"))
    session.execute(
        text("DELETE FROM demo.medatributos_audit WHERE fkmedicamento >= 90000")
    )
    session.execute(
        text("DELETE FROM demo.unidadeconverte WHERE fkmedicamento >= 90000")
    )
    session.execute(text("DELETE FROM demo.prescricaoagg WHERE fkmedicamento >= 90000"))
    # observation notes written against a test outlier (see test_outlier_notes.py)
    session.execute(text("DELETE FROM demo.observacao WHERE idoutlier >= 90000"))
    session.execute(text("DELETE FROM demo.outlier WHERE idoutlier >= 90000"))
    # outliers generated by the score pipeline take their id from the table
    # sequence, so they are matched by drug instead of by id
    session.execute(text("DELETE FROM demo.outlier WHERE fkmedicamento >= 90000"))
    session.execute(text("DELETE FROM demo.medicamento WHERE fkmedicamento >= 90000"))
    session.execute(text("DELETE FROM public.substancia WHERE sctid >= 90000"))

    # Regulation test records (see tests/utils/utils_test_regulation.py)
    session.execute(
        text("DELETE FROM demo.reg_movimentacao WHERE fkreg_solicitacao >= 900000")
    )
    session.execute(
        text(
            "DELETE FROM demo.reg_solicitacao_atributo WHERE fkreg_solicitacao >= 900000"
        )
    )
    session.execute(
        text("DELETE FROM demo.reg_solicitacao WHERE fkreg_solicitacao >= 900000")
    )
    session.execute(
        text(
            "DELETE FROM demo.reg_tipo_solicitacao WHERE fkreg_tipo_solicitacao >= 900000"
        )
    )
    session.execute(text("DELETE FROM public.tb_cid10 WHERE co_cid10 >= 900000"))

    session_commit()
    pass


def _setup_test_data():
    session.execute(
        text(
            "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
            "VALUES (:kind, CAST(:value AS json), now(), 1)"
        ),
        {"kind": "map-origin-solution", "value": '["Soluções"]'},
    )
    session.execute(
        text(
            "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
            "VALUES (:kind, CAST(:value AS json), now(), 1)"
        ),
        {"kind": "map-origin-diet", "value": '["Dietas"]'},
    )
    session.execute(
        text(
            "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
            "VALUES (:kind, CAST(:value AS json), now(), 1)"
        ),
        {"kind": "map-origin-procedure", "value": '["Proced/Exames"]'},
    )
    session_commit()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()

    test_fn = item.obj
    docstring = getattr(test_fn, "__doc__")
    if docstring:
        report.nodeid = docstring
