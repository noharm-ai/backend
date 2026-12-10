"""Tests: whether each fixed trigger starts on in a new drug evaluation

Each schema chooses whether the evaluation expiring, the posology changing
and a culture result released start on when a drug's course has no
evaluation in force (GET/PUT /infection-control/trigger-defaults, in its memoria,
written only by WRITE_INFECTION_CONTROL). Without a choice they all start on.
The admission view sends them with the timeline, for the review form. Saving
a change keeps the version it replaced, with who saved each.
"""

import pytest
from sqlalchemy import text

from models.enums import MemoryEnum
from tests.conftest import session, session_commit
from tests.integration.infection_control.helpers import _prescribe_today
from utils import status

URL = "/infection-control/trigger-defaults"
KIND = MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS.value
PREVIOUS_KIND = MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS_PREVIOUS.value
ALL_ON = {"expired": True, "posologyChanged": True, "cultureResult": True}


def _delete_settings():
    """Delete the defaults and the version they replaced"""
    session.execute(
        text("DELETE FROM demo.memoria WHERE tipo IN (:kind, :previous)"),
        {"kind": KIND, "previous": PREVIOUS_KIND},
    )
    session_commit()


@pytest.fixture(autouse=True)
def no_settings():
    """No defaults chosen before and after each test"""
    _delete_settings()
    yield
    _delete_settings()


def _get(client, headers):
    """GET the defaults, expecting success"""
    response = client.get(URL, headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    return response.get_json()["data"]


def _saved(client, headers, defaults):
    """PUT the defaults, expecting success"""
    response = client.put(URL, json=defaults, headers=headers)
    assert response.status_code == status.HTTP_200_OK, response.get_json()
    return response.get_json()["data"]


def _values(data):
    """The three defaults of an answer"""
    return {key: data[key] for key in ALL_ON}


def _records():
    """How many records of the setting the schema keeps"""
    return session.execute(
        text("SELECT count(*) FROM demo.memoria WHERE tipo = :kind"),
        {"kind": KIND},
    ).scalar()


def test_all_on_without_a_choice(
    client, infection_controller_headers, infection_control
):
    """A schema that never chose them turns every trigger on, as before"""
    data = _get(client, infection_controller_headers)

    assert _values(data) == ALL_ON
    assert data["updatedAt"] is None
    assert data["updatedBy"] is None
    assert data["previous"] is None


def test_saves_and_keeps_the_previous_version(
    client, infection_controller_headers, infection_control
):
    """A change is kept with when and by whom, and the next one keeps it as
    the version replaced"""
    first = _saved(
        client,
        infection_controller_headers,
        {**ALL_ON, "posologyChanged": False},
    )
    assert _values(first) == {**ALL_ON, "posologyChanged": False}
    assert first["updatedBy"] is not None
    assert first["previous"] is None

    second = _saved(
        client,
        infection_controller_headers,
        {"expired": False, "posologyChanged": False, "cultureResult": True},
    )
    assert _values(second) == {
        "expired": False,
        "posologyChanged": False,
        "cultureResult": True,
    }
    assert _values(second["previous"]) == {**ALL_ON, "posologyChanged": False}
    assert second["previous"]["updatedAt"] == first["updatedAt"]
    assert second["previous"]["updatedBy"] == first["updatedBy"]


def test_saving_no_change_writes_nothing(
    client, infection_controller_headers, infection_control
):
    """All on, as without a record, creates no record"""
    data = _saved(client, infection_controller_headers, ALL_ON)

    assert _values(data) == ALL_ON
    assert _records() == 0


@pytest.mark.parametrize(
    "body",
    [
        {"expired": True, "posologyChanged": True},
        {**ALL_ON, "cultureResult": "no"},
        {**ALL_ON, "expired": None},
    ],
)
def test_rejects_an_incomplete_or_invalid_choice(
    client, infection_controller_headers, infection_control, body
):
    """Each of the three is given, as a boolean"""
    response = client.put(URL, json=body, headers=infection_controller_headers)

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert _records() == 0


@pytest.mark.parametrize("headers_fixture", ["analyst_headers", "viewer_headers"])
def test_only_infection_control_writes_it(
    client, request, headers_fixture, infection_control
):
    """Viewing roles read the defaults but can't change them; others can't
    read them"""
    headers = request.getfixturevalue(headers_fixture)

    response = client.put(URL, json={**ALL_ON, "expired": False}, headers=headers)
    assert response.status_code == status.HTTP_401_UNAUTHORIZED
    expected = (
        status.HTTP_200_OK
        if headers_fixture == "analyst_headers"
        else status.HTTP_401_UNAUTHORIZED
    )
    assert client.get(URL, headers=headers).status_code == expected
    assert _records() == 0


def test_the_generic_memory_endpoints_cant_write_it(
    client, infection_controller_headers, infection_control
):
    """Written only by its own endpoint"""
    for kind in (KIND, PREVIOUS_KIND):
        response = client.put(
            f"/memory/unique/{kind}",
            json={"value": {**ALL_ON, "expired": False}},
            headers=infection_controller_headers,
        )
        assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_a_record_that_cant_be_read_turns_them_on(
    client, infection_controller_headers, infection_control
):
    """A broken record reads as no choice"""
    session.execute(
        text(
            "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
            "VALUES (:kind, '\"broken\"'::jsonb, now(), 0)"
        ),
        {"kind": KIND},
    )
    session_commit()

    assert _values(_get(client, infection_controller_headers)) == ALL_ON

    # saving all on rewrites it
    _saved(client, infection_controller_headers, ALL_ON)
    assert (
        session.execute(
            text("SELECT valor FROM demo.memoria WHERE tipo = :kind"),
            {"kind": KIND},
        ).scalar()
        == ALL_ON
    )


def test_a_bad_field_turns_only_itself_on(
    client, infection_controller_headers, infection_control
):
    """A field that can't be read is on; the others keep their choice"""
    session.execute(
        text(
            "INSERT INTO demo.memoria (tipo, valor, update_at, update_by) "
            "VALUES (:kind, CAST(:value AS jsonb), now(), 0)"
        ),
        {
            "kind": KIND,
            "value": '{"expired": false, "posologyChanged": null, '
            '"cultureResult": false}',
        },
    )
    session_commit()

    assert _values(_get(client, infection_controller_headers)) == {
        "expired": False,
        "posologyChanged": True,
        "cultureResult": False,
    }


@pytest.mark.parametrize("body", [[], True, "on"])
def test_rejects_a_body_that_is_not_an_object(
    client, infection_controller_headers, infection_control, body
):
    """A body that is not an object is a bad request, not a server error"""
    response = client.put(URL, json=body, headers=infection_controller_headers)

    assert response.status_code == status.HTTP_400_BAD_REQUEST


def test_the_admission_view_sends_the_defaults(
    client, infection_controller_headers, infection_control, admission
):
    """The timeline comes with the defaults the review opens with"""
    _prescribe_today(admission)
    url = f"/infection-control/antimicrobial-timeline/{admission}"

    data = client.get(url, headers=infection_controller_headers).get_json()["data"]
    assert data["triggerDefaults"] == ALL_ON

    _saved(client, infection_controller_headers, {**ALL_ON, "cultureResult": False})
    data = client.get(url, headers=infection_controller_headers).get_json()["data"]
    assert data["triggerDefaults"] == {**ALL_ON, "cultureResult": False}
