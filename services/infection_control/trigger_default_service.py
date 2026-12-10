"""Service: whether each fixed trigger starts on in a new drug evaluation

A drug evaluation watches optional triggers that send the patient back to
pending: the evaluation expiring (EXPIRED), the posology changing
(POSOLOGY_CHANGED), a culture result released (CULTURE_RESULT), and the exam
trigger rules (exam_trigger_service, each with its own enabledByDefault). The
review form turns the fixed ones on for a drug whose course has no evaluation
in force (its first, a new course's, or one after the previous was closed) as
the schema chooses here (models/infection_control_config.py,
TriggerDefaultsData), in its memoria (kind
MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS, an admin kind: only this service
writes it, and only for WRITE_INFECTION_CONTROL). A course with an
evaluation in force starts with that evaluation's choices. Without a record they all
start on, as before the setting existed (a field that can't be read is on,
see parse_trigger_defaults).

The admission view sends the defaults (load) with the timeline, so the review
opens with them. Only the form reads them: the rule reads each evaluation's
own triggers, so a change never touches an evaluation already made. Saving a
change keeps the version it replaces (kind
INFECTION_CONTROL_TRIGGER_DEFAULTS_PREVIOUS, see settings_version_service); a
save that changes nothing writes nothing.
"""

from decorators.has_permission_decorator import Permission, has_permission
from exception.validation_error import ValidationError
from models.enums import FeatureEnum, MemoryEnum
from models.infection_control_config import (
    TriggerDefaultsData,
    parse_trigger_defaults,
)
from models.main import User
from models.requests.infection_control_request import TriggerDefaultsSaveRequest
from repository.infection_control import settings_repository
from services import feature_service
from services.infection_control import settings_version_service
from services.infection_control.settings_version_service import SettingVersions
from utils import dateutils, status


def _defaults(record) -> TriggerDefaultsData:
    """The defaults a record keeps (all on without one)"""
    return parse_trigger_defaults(record.value if record else None)


def load() -> dict:
    """Whether each fixed trigger starts on in a new evaluation. No permission
    check: the admission view has one"""
    return _defaults(
        settings_repository.get_record(MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS)
    ).model_dump()


def _versions() -> SettingVersions:
    """The defaults kept and the version they replaced"""
    return settings_version_service.load(
        kind=MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS,
        previous_kind=MemoryEnum.INFECTION_CONTROL_TRIGGER_DEFAULTS_PREVIOUS,
    )


def _check_feature():
    """The infection control must be on for the schema"""
    if not feature_service.has_feature(FeatureEnum.INFECTION_CONTROL):
        raise ValidationError(
            "Controle de infecção não está habilitado",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )


def _view(versions: SettingVersions) -> dict:
    """The defaults in force, when and by whom they were saved and the
    version they replaced (previous, None without one)"""
    responsible = settings_version_service.responsible_names(versions)
    previous = versions.previous

    return {
        **_defaults(versions.record).model_dump(),
        **settings_version_service.saved_by(versions.record, responsible),
        "previous": (
            {
                **_defaults(previous).model_dump(),
                **settings_version_service.saved_by(previous, responsible),
            }
            if previous is not None
            else None
        ),
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def get_trigger_defaults():
    """Whether each fixed trigger starts on in a new evaluation"""
    _check_feature()

    return _view(_versions())


@has_permission(Permission.WRITE_INFECTION_CONTROL)
def save_trigger_defaults(request_data: TriggerDefaultsSaveRequest, user_context: User):
    """Replace whether each fixed trigger starts on in a new evaluation,
    keeping the version replaced"""
    _check_feature()

    versions = _versions()
    requested = TriggerDefaultsData(**request_data.model_dump())

    # nothing changed (a record kept as is, or all on without one): the
    # previous version stays the one before. A record that can't be read is
    # compared as stored, so a save rewrites it
    unchanged = (
        versions.record.value == requested.model_dump()
        if versions.record is not None
        else requested == TriggerDefaultsData()
    )
    if unchanged:
        return _view(versions)

    settings_version_service.save(
        versions,
        value=requested.model_dump(),
        user_id=user_context.id,
        # update_at has no time zone: local time, as the column holds it
        now=dateutils.now_local().replace(tzinfo=None),
    )

    return _view(versions)
