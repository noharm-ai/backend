"""Service: infection control follow-up

The infectologist reviews the patients on antimicrobials: each running drug is
judged conforming or not (valid until a date), with why it is given (empirical,
culture guided or prophylaxis) and the infection focus, optionally watching for
its expiry or a posology change, and a next review date can be scheduled. The admission
status and its pending reasons are kept by the rule in
infection_control_status_service; this service records the reviews and serves
the follow-up data.
"""

import json
from datetime import datetime, timedelta

from sqlalchemy.exc import OperationalError

from decorators.has_permission_decorator import Permission, has_permission
from exception.validation_error import ValidationError
from models.enums import (
    AntimicrobialEvaluationClosingEnum,
    AntimicrobialEvaluationStatusEnum,
    AntimicrobialTreatmentTypeEnum,
    FeatureEnum,
    InfectionControlOriginEnum,
    InfectionControlStatusEnum,
    InfectionFocusEnum,
    InterventionOriginEnum,
    InterventionReasonRelationTypeEnum,
    PrescriptionClinicalNoteStatusEnum,
)
from models.infection_control import (
    AntimicrobialEvaluation,
    InfectionControlAdmission,
    InfectionControlPending,
    InfectionControlReview,
)
from models.infection_control_config import (
    AWARE_SCORE_UNCLASSIFIED_WEIGHT,
    AWARE_SCORE_WEIGHTS,
)
from models.main import User, db
from models.prescription import Prescription, PrescriptionClinicalNote
from models.requests.infection_control_request import (
    AntimicrobialEvaluationRequest,
    ExamTriggersSaveRequest,
    InfectionControlBackfillRequest,
    InfectionControlListRequest,
    InfectionControlReviewRequest,
    InfectionControlStatusListRequest,
)
from repository import (
    clinical_notes_type_repository,
    user_activity_repository,
    user_repository,
)
from repository.infection_control import (
    antimicrobial_repository,
    infection_control_repository,
)
from services import (
    data_authorization_service,
    feature_service,
    intervention_service,
)
from services.infection_control import (
    antimicrobial_timeline_service,
    exam_trigger_service,
    review_exception_service,
    timeline_exam_service,
    trigger_default_service,
)
from services.infection_control import (
    infection_control_status_service as rule,
)
from services.infection_control.antimicrobial_timeline_service import (
    GAP_TOLERANCE,
    Course,
)
from utils import dateutils, db_utils, logger, prescriptionutils, status

# letters typed before the drugs are searched
MIN_DRUG_SEARCH = 3
# the worklist counts its matches up to this: the closed admissions grow
# without end, and counting them all could outlast the request
COUNT_LIMIT = 5000
# each worklist query stops after this: the request has 30s in all
WORKLIST_STATEMENT_TIMEOUT_MS = 10000
# postgres query_canceled, raised when statement_timeout runs out
QUERY_CANCELED = db_utils.QUERY_CANCELED
# what an evaluation tells of why the drug is given
TREATMENT_TYPES = {t.value for t in AntimicrobialTreatmentTypeEnum}
INFECTION_FOCI = {f.value for f in InfectionFocusEnum}


def _check_feature():
    if not feature_service.has_feature(FeatureEnum.INFECTION_CONTROL):
        raise ValidationError(
            "Controle de infecção não está habilitado",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )


def _serialize_pending(pending: InfectionControlPending) -> dict:
    return {
        "id": str(pending.id),
        "type": pending.pending_type,
        "origin": pending.origin,
        "idDrug": pending.id_drug,
        "idPrescription": (
            str(pending.id_prescription) if pending.id_prescription else None
        ),
        "details": pending.details,
        "createdAt": dateutils.to_iso(pending.created_at),
    }


def _reason_name(reason, parent_name: str | None) -> str:
    return (
        f"{parent_name} - {reason.description}" if parent_name else reason.description
    )


def _serialize_evaluation(
    evaluation: AntimicrobialEvaluation,
    names: dict,
    reason_names: dict | None = None,
    interventions: dict | None = None,
    drug_names: dict | None = None,
) -> dict:
    reason_names = reason_names or {}
    interventions = interventions or {}
    drug_names = drug_names or {}
    return {
        "id": str(evaluation.id),
        "idReview": str(evaluation.id_review),
        "idDrug": evaluation.id_drug,
        "idPrescription": str(evaluation.id_prescription),
        "courseStart": dateutils.to_iso(evaluation.course_start),
        "conforming": evaluation.conforming,
        "interventionReasons": [
            {"id": id_reason, "name": reason_names.get(id_reason)}
            for id_reason in evaluation.id_intervention_reasons or []
        ],
        "substituteDrug": (
            {
                "id": evaluation.id_substitute_drug,
                "name": drug_names.get(evaluation.id_substitute_drug),
            }
            if evaluation.id_substitute_drug
            else None
        ),
        "interventions": [
            {"id": str(i.idIntervention), "status": i.status}
            for i in interventions.get(evaluation.id, [])
        ],
        "notes": evaluation.notes,
        "treatmentType": evaluation.treatment_type,
        "infectionFoci": evaluation.infection_foci or [],
        "posology": evaluation.posology,
        "validFrom": dateutils.to_iso(evaluation.valid_from),
        "validUntil": dateutils.to_iso(evaluation.valid_until),
        "triggers": rule.pending_triggers(evaluation),
        # the exam trigger rules turned on, as copied with their baselines
        "examTriggers": exam_trigger_service.evaluation_exam_triggers(evaluation),
        "status": evaluation.status,
        "closedAt": dateutils.to_iso(evaluation.closed_at),
        "closingType": evaluation.closing_type,
        "createdAt": dateutils.to_iso(evaluation.created_at),
        "createdBy": names.get(evaluation.created_by),
    }


def _get_state(
    admission_number: int,
    now: datetime,
    admission_courses: rule.AdmissionCourses | None = None,
) -> dict:
    """The follow-up of an admission: status, open reasons, reviews and the
    evaluations of each antimicrobial course.

    Courses are listed by drug and start, the same key the antimicrobial
    timeline uses, so the page can place each evaluation on its course. The
    page passes the courses it already loaded for the timeline.
    """
    admission = infection_control_repository.get_admission(
        admission_number=admission_number
    )
    reviews = infection_control_repository.get_reviews(
        admission_number=admission_number
    )
    evaluations = infection_control_repository.get_evaluations(
        admission_number=admission_number
    )
    pendings = infection_control_repository.get_open_pendings(
        admission_number=admission_number
    )
    names = user_repository.get_user_names(
        {r.created_by for r in reviews} | {e.created_by for e in evaluations}
    )
    reason_names = {
        reason.id: _reason_name(reason, parent_name)
        for reason, parent_name in infection_control_repository.get_intervention_reasons(
            {r for e in evaluations for r in e.id_intervention_reasons or []}
        )
    }
    drug_names = infection_control_repository.get_drug_names(
        {e.id_substitute_drug for e in evaluations if e.id_substitute_drug}
    )
    interventions: dict[int, list] = {}
    for intervention in infection_control_repository.get_evaluation_interventions(
        admission_number=admission_number
    ):
        interventions.setdefault(
            intervention.id_infection_control_evaluation, []
        ).append(intervention)

    if admission_courses is None:
        admission_courses = rule.load_courses(
            admission_number=admission_number, now=now
        )
    exceptions = review_exception_service.load()
    courses = []
    for course in admission_courses.courses:
        history = [
            _serialize_evaluation(e, names, reason_names, interventions, drug_names)
            for e in reversed(evaluations)
            if rule.evaluation_matches_course(e, course)
        ]
        active = next(
            (
                e
                for e in history
                if e["status"] == AntimicrobialEvaluationStatusEnum.ACTIVE.value
            ),
            None,
        )
        courses.append(
            {
                "idDrug": rule.course_drug(course),
                "start": dateutils.to_iso(course.start),
                "ongoing": any(c is course for c in admission_courses.ongoing),
                # by the schema's review exceptions now: an exempt course opens
                # no reason, but may still be evaluated
                "reviewRequired": rule.review_required(course, exceptions),
                "evaluation": active,
                "history": history,
            }
        )

    return {
        "enabled": True,
        "admissionNumber": admission_number,
        "followed": admission is not None,
        "status": admission.status if admission else None,
        "statusDate": dateutils.to_iso(admission.status_date) if admission else None,
        "nextReviewDate": (
            dateutils.to_iso(admission.next_review_date) if admission else None
        ),
        "recalculatedAt": (
            dateutils.to_iso(admission.recalculated_at) if admission else None
        ),
        # the prescription-day the record points at, where a review and its
        # clinical note are written
        "idPrescription": (
            str(admission.id_last_prescription)
            if admission and admission.id_last_prescription
            else None
        ),
        "pendings": [_serialize_pending(p) for p in pendings],
        "reviews": [
            {
                "id": str(r.id),
                "notes": r.notes,
                "nextReviewDate": dateutils.to_iso(r.next_review_date),
                "createdAt": dateutils.to_iso(r.created_at),
                "createdBy": names.get(r.created_by),
            }
            for r in reviews
        ],
        "courses": courses,
    }


def _get_follow_up(
    admission_number: int,
    now: datetime,
    admission_courses: rule.AdmissionCourses | None = None,
) -> dict:
    if not feature_service.has_feature(FeatureEnum.INFECTION_CONTROL):
        return {"enabled": False, "admissionNumber": admission_number}

    return _get_state(
        admission_number=admission_number,
        now=now,
        admission_courses=admission_courses,
    )


@has_permission(Permission.READ_INFECTION_CONTROL)
def get_admission_state(admission_number: int):
    """Infection control follow-up of an admission"""
    return _get_follow_up(admission_number=admission_number, now=datetime.now())


@has_permission(Permission.READ_PRESCRIPTION, Permission.READ_INFECTION_CONTROL)
def get_admission_summary(admission_number: int):
    """Where an admission stands in the infection control, for the screening:
    the status, the open reasons and the last review with the evaluations it
    recorded, with the names of the drugs they name.

    Lighter than the admission page: it loads no course, and reads only the
    last review. The screening reads it on demand, when the user opens the
    CCIH details (its prescription brings only the status). It doesn't echo
    the admission number: the caller already has it. READ_PRESCRIPTION reads it
    too (the screening's users); full mode only, without INFECTION_CONTROL it
    answers ``enabled`` False.
    """
    if not feature_service.has_feature(FeatureEnum.INFECTION_CONTROL):
        return {"enabled": False}

    admission = infection_control_repository.get_admission(
        admission_number=admission_number
    )
    summary = {
        "enabled": True,
        "followed": admission is not None,
        "status": None,
        "statusDate": None,
        "nextReviewDate": None,
        "pendings": [],
        "lastReview": None,
        "drugNames": {},
    }
    if admission is None:
        return summary

    pendings = infection_control_repository.get_open_pendings(
        admission_number=admission_number
    )
    review = infection_control_repository.get_last_review(
        admission_number=admission_number
    )
    evaluations = (
        infection_control_repository.get_review_evaluations(id_review=review.id)
        if review
        else []
    )

    names = user_repository.get_user_names(
        ({review.created_by} if review else set()) | {e.created_by for e in evaluations}
    )
    reason_names = {
        reason.id: _reason_name(reason, parent_name)
        for reason, parent_name in infection_control_repository.get_intervention_reasons(
            {r for e in evaluations for r in e.id_intervention_reasons or []}
        )
    }
    drug_names = infection_control_repository.get_drug_names(
        {e.id_drug for e in evaluations}
        | {e.id_substitute_drug for e in evaluations if e.id_substitute_drug}
        | {p.id_drug for p in pendings if p.id_drug}
    )
    interventions: dict[int, list] = {}
    if evaluations:
        # the last review's evaluations only: a long stay has many reviews
        for intervention in infection_control_repository.get_evaluation_interventions(
            admission_number=admission_number,
            id_evaluations={e.id for e in evaluations},
        ):
            interventions.setdefault(
                intervention.id_infection_control_evaluation, []
            ).append(intervention)

    summary.update(
        {
            "status": admission.status,
            "statusDate": dateutils.to_iso(admission.status_date),
            "nextReviewDate": dateutils.to_iso(admission.next_review_date),
            "pendings": [_serialize_pending(p) for p in pendings],
            "lastReview": (
                {
                    "id": str(review.id),
                    "notes": review.notes,
                    "nextReviewDate": dateutils.to_iso(review.next_review_date),
                    "createdAt": dateutils.to_iso(review.created_at),
                    "createdBy": names.get(review.created_by),
                    "evaluations": [
                        _serialize_evaluation(
                            e, names, reason_names, interventions, drug_names
                        )
                        for e in evaluations
                    ],
                }
                if review
                else None
            ),
            "drugNames": drug_names,
        }
    )
    return summary


@has_permission(Permission.READ_INFECTION_CONTROL)
def get_admission_view(admission_number: int, user_context: User):
    """The infection control page of an admission: the antimicrobial timeline
    and its follow-up, built from the same courses judged at the same time.

    The follow-up runs last, in a savepoint, and never raises: the timeline is
    shown without it (followUp None) and the page offers to load it again.
    """
    now = datetime.now()
    admission_courses = rule.load_courses(admission_number=admission_number, now=now)
    timeline = antimicrobial_timeline_service.get_timeline(
        admission_number=admission_number,
        courses=admission_courses.courses,
        now=now,
        user_context=user_context,
    )

    try:
        with db.session.begin_nested():
            follow_up = _get_follow_up(
                admission_number=admission_number,
                now=now,
                admission_courses=admission_courses,
            )
    except Exception as e:  # noqa: BLE001 - the timeline is shown without it
        logger.backend_logger.exception(str(e))
        # the event the endpoint errors log, which is the one monitored
        logger.backend_logger.warning(
            json.dumps(
                {
                    "event": "backend_exception",
                    "path": "infection_control_service.get_admission_view",
                    "schema": user_context.schema,
                    "user": user_context.id,
                    "message": str(e),
                    "admission_number": admission_number,
                }
            )
        )
        follow_up = None

    return {
        **timeline,
        "followUp": follow_up,
        # the exams the timeline opens with, chosen by the schema
        "timelineExams": timeline_exam_service.load(),
        # whether each fixed trigger starts on in a new drug evaluation
        "triggerDefaults": trigger_default_service.load(),
    }


def _validate_indication(evaluation: AntimicrobialEvaluationRequest):
    """Check why the drug is given and the infections it is given for: both
    asked, the foci only when the drug does not prevent an infection"""
    if evaluation.treatmentType not in TREATMENT_TYPES:
        raise ValidationError(
            "Informe o tipo de tratamento",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    if (
        not evaluation.infectionFoci
        and evaluation.treatmentType not in AntimicrobialTreatmentTypeEnum.prophylaxis()
    ):
        raise ValidationError(
            "Informe o foco infeccioso",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )
    if not set(evaluation.infectionFoci) <= INFECTION_FOCI:
        raise ValidationError(
            "Foco infeccioso inválido",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )


# how far before the live course start a start may be and still be taken as a
# form loaded before the course changed (moved to the course start); a start
# further back is a mistake and is rejected
MAX_STALE_START = timedelta(days=7)


def _check_start(
    evaluation: AntimicrobialEvaluationRequest,
    course: Course,
    now: datetime,
    admission_number: int,
    user_context: User,
) -> bool:
    """Check where the evaluation starts: from the course start up to now (or up
    to the course start when the course starts later than now, e.g. a
    prescription dated ahead, so the form's default start is valid).

    An empty start is the latest of now and the course start. A start slightly
    before the live course start comes from a form loaded before the course
    changed (its first prescriptions archived, the course rebuilt): it is moved
    to the course start, since an evaluation never covers time before its
    course; one further back than MAX_STALE_START, or after the limit, is
    rejected. Moves and rejections are logged with the bound and the distance
    in seconds (ids only). Returns whether the start was moved."""
    latest = max(now, course.start)
    if evaluation.validFrom is None:
        evaluation.validFrom = latest
        return False

    if evaluation.validFrom < course.start:
        # clients send the second of the course start, which keeps fractions:
        # that is the course start itself, not worth a log
        stale = evaluation.validFrom < course.start.replace(microsecond=0)
        too_old = course.start - evaluation.validFrom > MAX_STALE_START
        if stale or too_old:
            _log_start_check(
                "before_course_start",
                evaluation,
                course,
                now,
                admission_number,
                user_context,
                rejected=too_old,
            )
        if too_old:
            raise ValidationError(
                "O início da avaliação deve estar entre o início do tratamento e agora",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )
        evaluation.validFrom = course.start
        moved = True
    else:
        moved = False

    if evaluation.validFrom > latest:
        _log_start_check(
            "after_limit",
            evaluation,
            course,
            now,
            admission_number,
            user_context,
            rejected=True,
        )
        raise ValidationError(
            "O início da avaliação deve estar entre o início do tratamento e agora",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    return moved


def _log_start_check(
    bound: str,
    evaluation: AntimicrobialEvaluationRequest,
    course: Course,
    now: datetime,
    admission_number: int,
    user_context: User,
    rejected: bool,
):
    """Log which bound of the evaluation start failed and by how many seconds
    (ids and distances only, no personal data)"""
    limit = max(now, course.start) if bound == "after_limit" else course.start
    logger.backend_logger.warning(
        json.dumps(
            {
                "event": "infection_control_review_start",
                "bound": bound,
                "schema": user_context.schema,
                "user": user_context.id,
                "admission_number": admission_number,
                "id_drug": evaluation.idDrug,
                "seconds": round(abs((evaluation.validFrom - limit).total_seconds())),
                "course_starts_after_now": course.start > now,
                "rejected": rejected,
            }
        )
    )


def _validate_review(
    request_data: InfectionControlReviewRequest,
    admission_courses: rule.AdmissionCourses,
    now: datetime,
    user_context: User,
) -> dict:
    """Check the review; returns the intervention reasons it uses, by id"""
    if request_data.nextReviewDate is not None and request_data.nextReviewDate <= now:
        raise ValidationError(
            "A data da próxima revisão deve ser futura",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    drugs = [e.idDrug for e in request_data.evaluations]
    if len(drugs) != len(set(drugs)):
        raise ValidationError(
            "Antimicrobiano avaliado mais de uma vez",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    for evaluation in request_data.evaluations:
        course = admission_courses.ongoing_course(evaluation.idDrug)
        if course is None:
            raise ValidationError(
                "Antimicrobiano não está em uso neste atendimento",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        start_moved = _check_start(
            evaluation=evaluation,
            course=course,
            now=now,
            admission_number=request_data.admissionNumber,
            user_context=user_context,
        )

        # the validity may already be over (a retroactive record), but not
        # before the evaluation starts
        if evaluation.validUntil < course.start:
            # a moved start means the form was loaded before the course
            # changed: reloading fixes it; otherwise it is the user's validity
            raise ValidationError(
                (
                    "A validade da avaliação termina antes do início do tratamento; "
                    "recarregue a revisão"
                    if start_moved
                    else "A validade da avaliação deve terminar depois do início do tratamento"
                ),
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        if evaluation.validUntil < evaluation.validFrom:
            raise ValidationError(
                "A validade da avaliação deve ser posterior ao seu início",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        if not set(evaluation.triggers) <= rule.OPTIONAL_TRIGGERS:
            raise ValidationError(
                "Gatilho de pendência inválido",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        _validate_indication(evaluation)

        # a non-conformity is given its reasons, and may record an intervention;
        # a conforming evaluation has reasons only for the intervention it
        # chooses to record (optional, and rarer)
        if (
            evaluation.conforming
            and evaluation.interventionReasons
            and not evaluation.createIntervention
        ):
            raise ValidationError(
                "Avaliação conforme só tem motivo ao registrar intervenção",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        if not evaluation.interventionReasons and (
            not evaluation.conforming or evaluation.createIntervention
        ):
            raise ValidationError(
                (
                    "Informe o motivo da intervenção"
                    if evaluation.conforming
                    else "Informe o motivo da não conformidade"
                ),
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

    reasons = _get_reasons(
        id_reasons={
            id_reason
            for evaluation in request_data.evaluations
            for id_reason in evaluation.interventionReasons
        },
        message="Motivo de intervenção inválido",
    )

    for evaluation in request_data.evaluations:
        _validate_substitute(
            reasons=[reasons[r] for r in evaluation.interventionReasons],
            substitute=evaluation.substituteDrug,
        )

    _validate_substitute_antimicrobials(
        {
            evaluation.substituteDrug
            for evaluation in request_data.evaluations
            if evaluation.substituteDrug is not None
        }
    )

    return reasons


def _get_reasons(id_reasons: set[int], message: str) -> dict:
    """The intervention reasons, by id: each one active and flagged for
    infection control"""
    reasons = {
        reason.id: reason
        for reason, _ in infection_control_repository.get_intervention_reasons(
            id_reasons
        )
        if reason.active and reason.infection_control
    }
    if id_reasons - reasons.keys():
        raise ValidationError(
            message, "errors.invalidParams", status.HTTP_400_BAD_REQUEST
        )

    return reasons


def _validate_substitute(reasons: list, substitute: int | None):
    """A reason related to another drug takes a substitute; one whose relation
    is required must have it"""
    relation_types = {reason.relation_type for reason in reasons}
    if substitute is None:
        if InterventionReasonRelationTypeEnum.REQUIRED.value in relation_types:
            raise ValidationError(
                "Informe o medicamento substituto",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )
    elif not relation_types & {
        InterventionReasonRelationTypeEnum.OPTIONAL.value,
        InterventionReasonRelationTypeEnum.REQUIRED.value,
    }:
        raise ValidationError(
            "Os motivos não indicam medicamento substituto",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )


def _validate_substitute_antimicrobials(id_substitutes: set[int]):
    """The substitute is another antimicrobial"""
    antimicrobials = {
        id_drug
        for id_drug, _ in infection_control_repository.search_antimicrobials(
            id_drugs=id_substitutes, limit=len(id_substitutes)
        )
    }
    if id_substitutes - antimicrobials:
        raise ValidationError(
            "O medicamento substituto deve ser um antimicrobiano",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )


def _validate_segment_authorization(id_segment: int | None, user_context: User):
    """The user may write on the patient's current segment, as the screening
    checks before any write"""
    if not data_authorization_service.has_segment_authorization(
        id_segment=id_segment, user=user_context
    ):
        raise ValidationError(
            "Usuário não autorizado neste segmento",
            "errors.businessRules",
            status.HTTP_401_UNAUTHORIZED,
        )


def _validate_clinical_note(
    request_data: InfectionControlReviewRequest,
    admission: InfectionControlAdmission,
    user_context: User,
):
    """Check the clinical note of a review; returns the prescription it is
    written on: the prescription-day the record points at, as the review"""
    clinical_note = request_data.clinicalNote

    if not clinical_note.text.strip():
        raise ValidationError(
            "Informe o texto da evolução",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    note_types = {
        note_type.id
        for note_type in clinical_notes_type_repository.list_clinical_notes_types(
            active=True
        )
    }
    # a schema with no active type writes the note without one
    valid_type = (
        clinical_note.idClinicalNoteType in note_types
        if note_types
        else clinical_note.idClinicalNoteType is None
    )
    if not valid_type:
        raise ValidationError(
            "Tipo de evolução inválido",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    prescription = (
        db.session.get(Prescription, admission.id_last_prescription)
        if admission.id_last_prescription is not None
        else None
    )
    if prescription is None:
        raise ValidationError(
            "Atendimento sem prescrição para registrar a evolução",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    return prescription


def _record_clinical_note(
    request_data: InfectionControlReviewRequest,
    review: InfectionControlReview,
    prescription,
    user_context: User,
    now: datetime,
):
    """Write the clinical note of a review, pending its integration. It is
    always a prescription clinical note (prescricao_evolucao), as with
    MULTI_CLINICAL_NOTES, whether or not the schema has the feature, and
    points at the review"""
    record = PrescriptionClinicalNote()
    record.idPrescription = prescription.id
    record.idInfectionControlReview = review.id
    record.admission_number = prescription.admissionNumber
    record.idClinicalNoteType = request_data.clinicalNote.idClinicalNoteType
    record.tpStatus = PrescriptionClinicalNoteStatusEnum.PENDING.value
    record.text = request_data.clinicalNote.text
    record.createdAt = now
    record.createdBy = user_context.id
    record.updatedAt = now
    record.updatedBy = user_context.id
    db.session.add(record)
    db.session.flush()

    user_activity_repository.increment_evolutions(user_context.id)


def _record_intervention(
    evaluation: AntimicrobialEvaluation,
    reasons: list,
    id_department: int | None,
    user_context: User,
):
    """Record an intervention on the drug with the evaluation's reasons (a
    non-conformity's, or the ones a conforming evaluation gave it), as the
    prescription screening would, kept by infection control"""
    # a record of the past would land on the drug prescribed now
    if evaluation.closing_type == AntimicrobialEvaluationClosingEnum.RETROACTIVE.value:
        raise ValidationError(
            "Avaliação retroativa não registra intervenção",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    # the drug may be in another segment than the patient now
    intervention_service.validate_drug_segment_authorization(
        id_prescription_drug=evaluation.id_prescription_drug, user=user_context
    )

    intervention_service.create_drug_intervention(
        user_context=user_context,
        id_prescription_drug=evaluation.id_prescription_drug,
        admission_number=evaluation.admission_number,
        id_intervention_reason=evaluation.id_intervention_reasons,
        reasons=reasons,
        id_department=id_department,
        observation=evaluation.notes,
        id_infection_control_evaluation=evaluation.id,
        interactions=(
            [evaluation.id_substitute_drug] if evaluation.id_substitute_drug else None
        ),
        origin_type=InterventionOriginEnum.INFECTION_CONTROL,
    )


@has_permission(Permission.WRITE_INFECTION_CONTROL)
def save_review(request_data: InfectionControlReviewRequest, user_context: User):
    """Record a review: evaluate running antimicrobials, schedule the next
    review and bring the admission status up to date"""
    _check_feature()

    now = datetime.now()
    admission_number = request_data.admissionNumber
    admission_courses = rule.load_courses(admission_number=admission_number, now=now)
    reasons = _validate_review(
        request_data=request_data,
        admission_courses=admission_courses,
        now=now,
        user_context=user_context,
    )
    exam_trigger_rules = {
        r.id: r
        for r in exam_trigger_service.load_rules(user_id=user_context.id, now=now)
    }
    # the rules each evaluation turns on (a rule deleted since the form loaded
    # is left out) and their baselines, read once for all of them before the
    # admission is locked, so the lock isn't held over the exams reads
    evaluations_rules = [
        [
            exam_trigger_rules[id_rule]
            for id_rule in dict.fromkeys(evaluation_data.examTriggers)
            if id_rule in exam_trigger_rules
        ]
        for evaluation_data in request_data.evaluations
    ]
    baselines = exam_trigger_service.load_baselines(
        exam_refs={r.examRef for rules in evaluations_rules for r in rules},
        admission_number=admission_number,
        schema=user_context.schema,
        now=now,
    )

    admission = infection_control_repository.lock_admission(
        admission_number=admission_number
    )
    # an admission is reviewed only once followed (by prescalc, the backfill or
    # started by hand)
    if admission is None:
        raise ValidationError(
            "Atendimento não está no acompanhamento do controle de infecção",
            "errors.invalidRecord",
            status.HTTP_400_BAD_REQUEST,
        )
    # the segment of the prescription-day the record points at (the latest
    # one), as the worklist shows it
    last_prescription = (
        db.session.get(Prescription, admission.id_last_prescription)
        if admission.id_last_prescription is not None
        else None
    )
    _validate_segment_authorization(
        id_segment=last_prescription.idSegment if last_prescription else None,
        user_context=user_context,
    )
    note_prescription = (
        _validate_clinical_note(
            request_data=request_data, admission=admission, user_context=user_context
        )
        if request_data.clinicalNote is not None
        else None
    )

    review = InfectionControlReview()
    review.admission_number = admission_number
    # the prescription-day the record points at, as the worklist shows it
    review.id_prescription = admission.id_last_prescription
    review.notes = request_data.notes
    review.next_review_date = request_data.nextReviewDate
    review.created_at = now
    review.created_by = user_context.id
    db.session.add(review)
    db.session.flush()

    admission.id_last_review = review.id
    admission.next_review_date = request_data.nextReviewDate
    admission.updated_at = now
    admission.updated_by = user_context.id

    active_evaluations = infection_control_repository.get_active_evaluations(
        admission_number=admission_number
    )
    open_pendings = infection_control_repository.get_open_pendings(
        admission_number=admission_number
    )

    id_department = None
    for evaluation_data, evaluation_rules in zip(
        request_data.evaluations, evaluations_rules
    ):
        evaluation = rule.record_evaluation(
            review=review,
            course=admission_courses.ongoing_course(evaluation_data.idDrug),
            evaluation_data=evaluation_data,
            active_evaluations=active_evaluations,
            open_pendings=open_pendings,
            user_id=user_context.id,
            now=now,
            exam_triggers=exam_trigger_service.snapshot(
                rules=evaluation_rules, baselines=baselines
            ),
        )

        if evaluation_data.createIntervention:
            if id_department is None:
                id_department = intervention_service.get_current_department(
                    admission_number
                )
            _record_intervention(
                evaluation=evaluation,
                reasons=[reasons[r] for r in evaluation.id_intervention_reasons],
                id_department=id_department,
                user_context=user_context,
            )

    if note_prescription is not None:
        _record_clinical_note(
            request_data=request_data,
            review=review,
            prescription=note_prescription,
            user_context=user_context,
            now=now,
        )

    rule.resolve_on_review(
        review=review, open_pendings=open_pendings, user_id=user_context.id, now=now
    )

    rule.apply_rule(
        admission=admission,
        admission_courses=admission_courses,
        schema=user_context.schema,
        origin=InfectionControlOriginEnum.REVIEW,
        user_id=user_context.id,
    )

    return _get_state(admission_number=admission_number, now=now)


def _drug_targets(admission_courses: rule.AdmissionCourses) -> list[dict]:
    """The running antimicrobials an intervention can be registered on: the
    latest prescribed item of each ongoing course (as a review records one),
    with what the intervention form shows and transcribes of it"""
    latest = {
        course.items[-1].id_prescription_drug: course.items[-1]
        for course in admission_courses.ongoing
    }
    if not latest:
        return []

    rows = infection_control_repository.get_prescription_drugs_with_posology(
        id_prescription_drugs=set(latest.keys())
    )

    targets = [
        {
            "idPrescriptionDrug": str(pd.id),
            "idPrescription": str(pd.idPrescription),
            "idDrug": str(pd.idDrug),
            "drug": latest[pd.id].drug,
            "dose": pd.dose,
            "measureUnit": (
                {"value": unit.id, "label": unit.description} if unit else None
            ),
            "frequency": (
                {"value": frequency.id, "label": frequency.description}
                if frequency
                else None
            ),
            "route": pd.route,
            "interval": pd.interval,
            "time": prescriptionutils.timeValue(pd.interval),
            "idSegment": pd.idSegment,
        }
        for pd, unit, frequency in rows
    ]

    return sorted(targets, key=lambda target: (target["drug"] or "").lower())


def _patient_target(admission_number: int) -> dict | None:
    """The prescription an intervention on the patient is registered on: the
    one the screening shows for the patient now"""
    prescription = antimicrobial_timeline_service.get_screening_prescription(
        admission_number=admission_number
    )
    if prescription is None:
        return None

    return {
        "idPrescription": str(prescription.id),
        "idSegment": prescription.idSegment,
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def list_interventions(admission_number: int):
    """The interventions infection control registered for an admission, in a
    review or in its intervention area, as the screening lists them (pending
    first, then the latest first), and what a new one can be registered on:
    the running antimicrobials and the patient"""
    _check_feature()

    admission_courses = rule.load_courses(
        admission_number=admission_number, now=datetime.now()
    )

    return {
        "interventions": intervention_service.get_interventions(
            admissionNumber=admission_number, infection_control=True
        ),
        "targets": {
            "drugs": _drug_targets(admission_courses),
            "patient": _patient_target(admission_number),
        },
    }


@has_permission(Permission.WRITE_INFECTION_CONTROL)
def save_intervention(user_context: User, **intervention):
    """Register or change, with the screening's intervention form, an
    intervention kept by infection control (PUT /intervention with its
    origin). A new one is on a running antimicrobial or on the patient (see
    list_interventions); an existing one must be kept by infection control.
    Its reasons are the ones flagged for infection control. Answers as
    intervention_service.save_intervention"""
    _check_feature()

    id_intervention = intervention.get("id_intervention")
    if id_intervention:
        existing = infection_control_repository.get_intervention(id_intervention)
        if existing is None or not intervention_service.is_infection_control(existing):
            raise ValidationError(
                "Registro inválido",
                "errors.invalidRecord",
                status.HTTP_400_BAD_REQUEST,
            )
        intervention_service.validate_infection_control_change(existing)
    else:
        intervention.update(_validate_new_target(intervention))

    id_reasons = intervention.get("id_intervention_reason")
    if not id_intervention and not id_reasons:
        raise ValidationError(
            "Informe o motivo da intervenção",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )
    if id_reasons:
        _get_reasons(
            id_reasons=set(id_reasons), message="Motivo de intervenção inválido"
        )

    return intervention_service.save_intervention(
        user_context=user_context,
        origin_type=InterventionOriginEnum.INFECTION_CONTROL,
        **intervention,
    )


def _validate_new_target(intervention: dict) -> dict:
    """A new intervention is on the latest item of a running antimicrobial or
    on the screening prescription of the patient; returns its target, as
    save_intervention takes it"""
    admission_number = intervention.get("admission_number")
    if not admission_number:
        raise ValidationError(
            "Parâmetros inválidos",
            "errors.invalidParameter",
            status.HTTP_400_BAD_REQUEST,
        )

    id_prescription_drug = str(intervention.get("id_prescription_drug") or "0")
    if id_prescription_drug != "0":
        targets = _drug_targets(
            rule.load_courses(admission_number=admission_number, now=datetime.now())
        )
        if id_prescription_drug not in {t["idPrescriptionDrug"] for t in targets}:
            raise ValidationError(
                "Antimicrobiano não está em uso neste atendimento",
                "errors.invalidParams",
                status.HTTP_400_BAD_REQUEST,
            )

        return {
            "id_prescription": 0,
            "id_prescription_drug": id_prescription_drug,
            "agg_id_prescription": None,
        }

    patient = _patient_target(admission_number)
    if patient is None:
        raise ValidationError(
            "Atendimento sem prescrição para registrar a intervenção",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )
    if str(intervention.get("id_prescription")) != patient["idPrescription"]:
        raise ValidationError(
            "A intervenção no paciente é registrada na prescrição atual",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    id_prescription = int(patient["idPrescription"])
    return {
        "id_prescription": id_prescription,
        "id_prescription_drug": "0",
        "agg_id_prescription": id_prescription,
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def list_clinical_note_types():
    """The active clinical note types, one of which a review's note is given"""
    _check_feature()

    return [
        {"id": note_type.id, "name": note_type.name}
        for note_type in clinical_notes_type_repository.list_clinical_notes_types(
            active=True
        )
    ]


def _exam_triggers_view(rules: list) -> dict:
    """The rules and the exams they can watch (the catalog, public.exame);
    `available` is false when the schema has no result for the exam (no active
    exam mapped to the reference, or no creatinine for a CKD) or the catalog no
    longer offers it: a rule on it would never fire"""
    catalog = exam_trigger_service.trigger_exams()
    available = exam_trigger_service.available_exams(set(catalog))
    return {
        "rules": [
            {**r.model_dump(), "available": r.examRef in available} for r in rules
        ],
        "exams": [
            {"examRef": exam_ref, "name": name, "available": exam_ref in available}
            for exam_ref, name in catalog.items()
        ],
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def list_exam_triggers(user_context: User, admission_number: int | None = None):
    """The schema's exam trigger rules, which a review turns on per drug
    evaluation, and the exams a rule can watch. With an admission, `current`
    has its patient's latest result of each exam the schema has (None without
    one): the baseline a review saved now would keep"""
    _check_feature()

    now = datetime.now()
    view = _exam_triggers_view(
        exam_trigger_service.load_rules(user_id=user_context.id, now=now)
    )
    if admission_number is not None:
        view["current"] = exam_trigger_service.current_results(
            exam_refs={e["examRef"] for e in view["exams"] if e["available"]},
            admission_number=admission_number,
            schema=user_context.schema,
            now=now,
        )

    return view


@has_permission(Permission.WRITE_INFECTION_CONTROL)
def save_exam_triggers(request_data: ExamTriggersSaveRequest, user_context: User):
    """Replaces the schema's exam trigger rules (the evaluations keep the
    copies they made)"""
    _check_feature()

    try:
        rules = exam_trigger_service.save_rules(
            rules=request_data.rules, user_id=user_context.id, now=datetime.now()
        )
    except ValueError as e:
        raise ValidationError(
            "Gatilho de exame inexistente",
            "errors.invalidRecord",
            status.HTTP_400_BAD_REQUEST,
        ) from e

    return _exam_triggers_view(rules)


@has_permission(Permission.READ_PRESCRIPTION, Permission.READ_INFECTION_CONTROL)
def search_antimicrobials(term: str | None):
    """Antimicrobials by name, to recommend one instead of another"""
    _check_feature()

    term = (term or "").strip()
    if len(term) < MIN_DRUG_SEARCH:
        return []

    return [
        {"id": id_drug, "name": name}
        for id_drug, name in infection_control_repository.search_antimicrobials(
            term=term
        )
    ]


@has_permission(Permission.WRITE_INFECTION_CONTROL)
def follow_admission(admission_number: int, user_context: User):
    """Start following an admission by hand, as prescalc does when it sees an
    antimicrobial: the record is created pending, with the reasons of its
    running drugs. An admission already followed just gets the rule applied."""
    _check_feature()

    now = datetime.now()
    if infection_control_repository.is_discharged(
        admission_number=admission_number, now=now
    ):
        raise ValidationError(
            "Paciente com alta não entra no acompanhamento",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )
    # the segment of the latest prescription, as the admission page shows it:
    # an admission prescalc missed may have no prescription-day yet
    last_prescription = antimicrobial_repository.get_last_prescription(
        admission_number=admission_number
    )
    _validate_segment_authorization(
        id_segment=(
            last_prescription.Prescription.idSegment if last_prescription else None
        ),
        user_context=user_context,
    )

    admission = rule.sync_admission(
        admission_number=admission_number,
        schema=user_context.schema,
        origin=InfectionControlOriginEnum.MANUAL,
        user_id=user_context.id,
        now=now,
    )
    if admission is None:
        raise ValidationError(
            "Nenhum antimicrobiano em uso neste atendimento",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    return _get_state(admission_number=admission_number, now=now)


def _search_admissions(
    statuses: list[int], request_data: InfectionControlListRequest, now: datetime
) -> tuple[list, int]:
    """The worklist rows and how many match, each query bounded by
    WORKLIST_STATEMENT_TIMEOUT_MS: a search that slow asks for more filters"""
    try:
        with infection_control_repository.statement_timeout(
            WORKLIST_STATEMENT_TIMEOUT_MS
        ):
            rows = infection_control_repository.list_admissions(
                statuses=statuses, filters=request_data, now=now
            )

            # the list holds every match from the offset unless the limit cut
            # it (an empty page past the offset says nothing)
            if len(rows) < request_data.limit and (rows or request_data.offset == 0):
                return rows, request_data.offset + len(rows)

            return rows, infection_control_repository.count_admissions(
                statuses=statuses,
                filters=request_data,
                now=now,
                limit=COUNT_LIMIT + 1,
            )
    except OperationalError as e:
        if getattr(e.orig, "pgcode", None) != QUERY_CANCELED:
            raise

        raise ValidationError(
            "A busca demorou demais. Utilize mais filtros",
            "errors.queryTimeout",
            status.HTTP_400_BAD_REQUEST,
        ) from e


def _naive_datetime(value) -> datetime | None:
    """A naive datetime read from an `indicadores` value, None when it can't
    be read (missing, malformed or with an offset)"""
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is None else None


def _validity_over_after_course(
    *,
    id_drug: int,
    course_start: datetime,
    valid_until: datetime,
    features: dict | None,
    recalculated_at: datetime | None,
    now: datetime,
) -> bool:
    """Whether an evaluation's validity is over and its course stopped being
    prescribed before it: the drug never ran past the validity, so it opens no
    expired reason and its date tells nothing to the worklist. The evaluation
    stays in force until the course leaves the gap tolerance.

    It reads the course end the rule last kept in `indicadores`, which moves
    only when the rule runs (prescalc doesn't queue an ordinary renewal), so
    it is trusted only when that run came once the validity was over
    (`recalculated_at`): an earlier run can't tell a renewal that carries the
    drug past it. The course is the drug's latest one starting by the
    evaluated course start. A course not found, without `end` (an open-ended
    CPOE order, or kept before `end` existed) or with a date that can't be
    read counts as running"""
    if valid_until > now or recalculated_at is None or recalculated_at < valid_until:
        return False

    course = None
    latest_start = None
    for candidate in (features or {}).get("courses") or []:
        if candidate.get("idDrug") != id_drug:
            continue
        start = _naive_datetime(candidate.get("start"))
        # a later course of the drug is not the one evaluated
        if start is None or start > course_start:
            continue
        if latest_start is None or start > latest_start:
            course, latest_start = candidate, start

    if course is None:
        return False

    end = _naive_datetime(course.get("end"))
    return end is not None and valid_until >= end


def _worklist_status(
    admissions: list[InfectionControlAdmission], now: datetime
) -> tuple[dict, dict]:
    """The open reasons (serialized) and the earliest validity of the
    evaluations in force of each admission (leaving out a validity over on a
    course that stopped before it): one query each"""
    admission_numbers = [admission.admission_number for admission in admissions]
    pendings_by_admission: dict[int, list] = {}
    for pending in infection_control_repository.get_open_pendings_by_admission(
        admission_numbers=admission_numbers
    ):
        pendings_by_admission.setdefault(pending.admission_number, []).append(
            _serialize_pending(pending)
        )

    admissions_by_number = {
        admission.admission_number: admission for admission in admissions
    }
    validity: dict[int, datetime] = {}
    for row in infection_control_repository.get_active_validities(
        admission_numbers=admission_numbers
    ):
        if _validity_over_after_course(
            id_drug=row.id_drug,
            course_start=row.course_start,
            valid_until=row.valid_until,
            features=admissions_by_number[row.admission_number].features,
            recalculated_at=admissions_by_number[row.admission_number].recalculated_at,
            now=now,
        ):
            continue
        earliest = validity.get(row.admission_number)
        if earliest is None or row.valid_until < earliest:
            validity[row.admission_number] = row.valid_until

    return pendings_by_admission, validity


def _running_courses(features: dict | None, now: datetime) -> list[dict] | None:
    """The courses the rule last kept on a record (indicadores) that are still
    prescribed at `now`: no end (an open-ended CPOE order), or one not
    reached; an end that can't be read counts as running. None while the rule
    never ran on the record (no courses kept)"""
    courses = (features or {}).get("courses")
    if not isinstance(courses, list):
        return None
    running = []
    for course in courses:
        end = _naive_datetime(course.get("end"))
        if end is None or end > now:
            running.append(course)
    return running


def _aware_score(features: dict | None, now: datetime) -> int | None:
    """The AWaRe score of a record: the sum of the AWaRe weights
    (AWARE_SCORE_WEIGHTS) of its courses still prescribed (_running_courses),
    exempt from review or not; the treatment day doesn't count. 0 when none
    is, None while the rule never ran on the record. The worklist orders by
    the same sum in SQL (infection_control_repository._aware_score): keep the
    two alike"""
    running = _running_courses(features, now)
    if running is None:
        return None
    return sum(
        AWARE_SCORE_WEIGHTS.get(
            course.get("awareLevel"), AWARE_SCORE_UNCLASSIFIED_WEIGHT
        )
        for course in running
    )


def _aware_score_level(features: dict | None, now: datetime) -> int | None:
    """The highest AWaRe group (AntimicrobialLevelEnum) among the courses of a
    record still prescribed (_running_courses), the color the worklist gives
    its AWaRe score: Not recommended above Reserve, above Watch, above
    Access. None when none of them has a group (or none is running)"""
    levels = [
        course.get("awareLevel")
        for course in _running_courses(features, now) or []
        if course.get("awareLevel") in AWARE_SCORE_WEIGHTS
    ]
    return max(levels) if levels else None


def _serialize_worklist_status(
    admission: InfectionControlAdmission,
    pendings_by_admission: dict,
    validity: dict,
    now: datetime,
) -> dict:
    """What a review, a manual follow or the rule changes on a worklist row"""
    return {
        "admissionNumber": admission.admission_number,
        "status": admission.status,
        "statusDate": dateutils.to_iso(admission.status_date),
        "nextReviewDate": dateutils.to_iso(admission.next_review_date),
        "earliestValidUntil": dateutils.to_iso(
            validity.get(admission.admission_number)
        ),
        "pendings": pendings_by_admission.get(admission.admission_number, []),
        # the review save and the rule rewrite the running courses
        "awareScore": _aware_score(admission.features, now),
        "awareScoreLevel": _aware_score_level(admission.features, now),
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def list_admissions(request_data: InfectionControlListRequest):
    """Followed admissions for the worklist, in the order asked for
    (request_data.worklist_order(): by default the highest AWaRe score first,
    then the longest in their status)"""
    _check_feature()

    statuses = request_data.status or [
        InfectionControlStatusEnum.PENDING.value,
        InfectionControlStatusEnum.REVISED.value,
    ]
    now = datetime.now()
    rows, count = _search_admissions(
        statuses=statuses, request_data=request_data, now=now
    )
    pendings_by_admission, validity = _worklist_status(
        [row.InfectionControlAdmission for row in rows], now
    )

    admissions = []
    for row in rows:
        admission = row.InfectionControlAdmission
        patient = row.Patient
        admissions.append(
            {
                "idPatient": str(patient.idPatient) if patient else None,
                "birthdate": dateutils.to_iso(patient.birthdate) if patient else None,
                "gender": patient.gender if patient else None,
                "admissionDate": (
                    dateutils.to_iso(patient.admissionDate) if patient else None
                ),
                "bed": row.bed,
                "department": row.department,
                # of the latest prescription-day, as the prioritization shows it
                "globalScore": row.global_score,
                **_serialize_worklist_status(
                    admission, pendings_by_admission, validity, now
                ),
            }
        )

    return {
        # all the matching admissions, up to COUNT_LIMIT: more than listed when
        # the limit cut the list
        "count": min(count, COUNT_LIMIT),
        # more than COUNT_LIMIT match
        "countLimited": count > COUNT_LIMIT,
        "admissions": admissions,
    }


@has_permission(Permission.READ_INFECTION_CONTROL)
def list_admissions_status(request_data: InfectionControlStatusListRequest):
    """The status of the admissions the worklist shows, without its filters
    or joins: the worklist asks for it when it gets the focus back, so a
    patient reviewed in another tab shows as reviewed (as the prescription
    prioritization does with /prescriptions/status-list). The admissions not
    followed are left out"""
    _check_feature()

    admission_numbers = list(dict.fromkeys(request_data.admissionNumbers))
    admissions = infection_control_repository.get_admissions(
        admission_numbers=admission_numbers
    )
    now = datetime.now()
    pendings_by_admission, validity = _worklist_status(admissions, now)

    return [
        _serialize_worklist_status(admission, pendings_by_admission, validity, now)
        for admission in admissions
    ]


@has_permission(Permission.INTEGRATION_UTILS)
def backfill(request_data: InfectionControlBackfillRequest, user_context: User):
    """Follow the admissions already on antimicrobials when the feature is
    turned on (prescalc only sees new prescriptions).

    Runs one batch per call; call again with `after` = the returned `next`
    until it is None.
    """
    _check_feature()

    now = datetime.now()
    candidates = infection_control_repository.get_backfill_candidates(
        since=now - GAP_TOLERANCE, after=request_data.after, limit=request_data.limit
    )

    created = 0
    for admission_number in candidates:
        admission = rule.sync_admission(
            admission_number=admission_number,
            schema=user_context.schema,
            origin=InfectionControlOriginEnum.BACKFILL,
            user_id=user_context.id,
            now=now,
        )
        if admission is not None:
            created += 1

    return {
        "processed": len(candidates),
        "created": created,
        "next": (candidates[-1] if len(candidates) == request_data.limit else None),
    }


@has_permission(Permission.INTEGRATION_UTILS)
def backfill_summary(request_data: InfectionControlBackfillRequest, user_context: User):
    """Fill the summary of the followed admissions that have none yet (the
    closed ones, which the job no longer runs), from their courses and
    cultures.

    Runs one batch per call; call again with `after` = the returned `next`
    until it is None. The courses only see the prescriptions not archived yet,
    so run it before more of them are.
    """
    _check_feature()

    now = datetime.now()
    candidates = infection_control_repository.get_summary_backfill_candidates(
        after=request_data.after, limit=request_data.limit
    )

    filled = 0
    for admission_number in candidates:
        admission = rule.sync_admission(
            admission_number=admission_number,
            schema=user_context.schema,
            origin=InfectionControlOriginEnum.BACKFILL,
            user_id=user_context.id,
            now=now,
        )
        if admission is None or admission.summary is None:
            continue

        filled += 1

    return {
        "processed": len(candidates),
        "filled": filled,
        "next": (candidates[-1] if len(candidates) == request_data.limit else None),
    }
