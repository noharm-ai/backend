"""Service: infection control status of an admission

The single rule that keeps an admission's infection control record
(ci_atendimento) and its pending reasons (ci_pendencia) in step with the
antimicrobials prescribed. The review save, the manual follow, the backfill
and the scheduled job (infection_control_job_service, driven by
backend-private) go through it, so it lives in one place. plan_rule decides,
apply_rule writes the plan; a saved review also records its evaluations here
(record_evaluation, resolve_on_review):

* an admission with a running antimicrobial course is followed; it is pending
  while it has an open reason and revised when none is left;
* a running course without an active evaluation opens a reason for its drug;
* a running course whose evaluation expired (the drug runs past its
  validity), or whose posology changed from the evaluated one, opens a reason
  when its evaluation opted into that trigger;
* so does an exam result that meets an exam trigger rule its evaluation
  turned on (exam_trigger_service; the full run sees these, as exams don't
  go through prescalc), and a culture result released after an evaluation
  that watches cultures (culture_trigger_service, same);
* an admission never reviewed opens a reason of its own, and so does one
  whose scheduled review date arrived;
* when a drug stops, its reasons are resolved and its evaluation is closed;
* a course of a drug the schema exempted from review (review_exception_service)
  opens no reason and its open ones are resolved (NOT_REQUIRED); the
  admission's own reasons (never reviewed, scheduled date) need a running
  course that is not exempt. A record running only exempt courses stays
  followed (its summary feeds DOT/LOT), revised, and the worklist hides it
  unless asked (indicadores.reviewRequired);
* with nothing running (or after discharge) the record is closed.

A schema in the lite mode (INFECTION_CONTROL_LITE alone, see
infection_control_mode_service) keeps only what the report's DOT/LOT needs:
the rule runs with nothing to review (`lite`), so it opens no reason, resolves
any left open (NOT_REQUIRED, or as the drug stopping or the discharge), keeps
the record revised while a course runs and closed after, and reads no exams
or cultures. Prescalc follows its admissions revised and queues nothing.

Each time it also keeps on the record what it saw (admission_features): the
worklist filters by it without going through the prescriptions. And it keeps
the summary the infection control report reads (resumo_acompanhamento, see
infection_control_summary_service).

Prescalc runs many times a day, so it doesn't apply the rule: it only
follows the admissions that start (or restart) an antimicrobial, and queues
the followed ones whose antimicrobials can open a reason (fila_atendimento,
see admission_queue_service and prescalc_needs_rule). The
scheduled job applies the rule: the light run to the queued admissions, the
full run to every followed one.

The functions here carry no permission check: they run inside callers that
have one (the static context or a decorated endpoint).
"""

import json
from dataclasses import dataclass, field
from datetime import datetime

from models.enums import (
    AntimicrobialEvaluationClosingEnum,
    AntimicrobialEvaluationStatusEnum,
    InfectionControlModeEnum,
    InfectionControlOriginEnum,
    InfectionControlPendingTypeEnum,
    InfectionControlResolutionEnum,
    InfectionControlStatusEnum,
)
from models.infection_control import (
    AntimicrobialEvaluation,
    InfectionControlAdmission,
    InfectionControlPending,
    InfectionControlReview,
)
from models.main import db
from models.prescription import Patient
from models.requests.infection_control_request import AntimicrobialEvaluationRequest
from repository import patient_repository
from repository.infection_control import (
    antimicrobial_repository,
    infection_control_repository,
)
from services.infection_control import (
    culture_trigger_service,
    exam_trigger_service,
    infection_control_mode_service,
    infection_control_summary_service,
    review_exception_service,
)
from services.infection_control.review_exception_service import (
    NO_EXCEPTIONS,
    ReviewExceptions,
)
from services.infection_control.evaluation_triggers import pending_triggers
from services.infection_control.antimicrobial_timeline_service import (
    GAP_TOLERANCE,
    Course,
    TimelineItem,
    build_item,
    group_courses,
)
from utils import dateutils, logger

# prescalc must not wait long for a writer holding the admission record
PRESCALC_LOCK_TIMEOUT_MS = 5000

# reasons a saved review settles by itself, whatever drugs it evaluates
REVIEW_RESOLVED_TYPES = [
    InfectionControlPendingTypeEnum.NEVER_REVIEWED.value,
    InfectionControlPendingTypeEnum.SCHEDULED_DATE.value,
]
# reasons of one drug that its new evaluation settles
EVALUATION_RESOLVED_TYPES = [
    InfectionControlPendingTypeEnum.NO_EVALUATION.value,
    InfectionControlPendingTypeEnum.EXPIRED.value,
    InfectionControlPendingTypeEnum.POSOLOGY_CHANGED.value,
    InfectionControlPendingTypeEnum.EXAM_RESULT.value,
    InfectionControlPendingTypeEnum.CULTURE_RESULT.value,
]
# reasons an evaluation may opt into (the others always apply)
OPTIONAL_TRIGGERS = {
    InfectionControlPendingTypeEnum.EXPIRED.value,
    InfectionControlPendingTypeEnum.POSOLOGY_CHANGED.value,
    InfectionControlPendingTypeEnum.CULTURE_RESULT.value,
}


@dataclass
class AdmissionCourses:
    """The antimicrobial courses of an admission, judged at `now`"""

    now: datetime
    courses: list[Course] = field(default_factory=list)
    # courses still running (or that may still continue, see is_ongoing)
    ongoing: list[Course] = field(default_factory=list)
    discharged: bool = False
    # the admission's patient record, read once for the rule (discharge, the
    # exam triggers' calculated exams, the summary)
    patient: Patient | None = None

    def ongoing_course(self, id_drug: int) -> Course | None:
        """The running course of a drug"""
        return next((c for c in self.ongoing if course_drug(c) == id_drug), None)


@dataclass
class RulePlan:
    """Changes the rule makes to one admission record"""

    close_evaluations: list[int] = field(default_factory=list)
    closing_type: AntimicrobialEvaluationClosingEnum | None = None
    open_pendings: list[dict] = field(default_factory=list)
    resolve_pendings: dict[InfectionControlResolutionEnum, list[int]] = field(
        default_factory=dict
    )
    status: InfectionControlStatusEnum = InfectionControlStatusEnum.CLOSED


@dataclass
class RuleEffect:
    """What one run of the rule changed on an admission record. The scheduled
    job logs it (infection_control_rule_effect) to measure how much of its
    work is useful: `changed` only tells a status change"""

    # pending reasons opened, by type name
    opened: dict[str, int] = field(default_factory=dict)
    # open culture reasons whose details a run refreshed
    refreshed: int = 0
    # pending reasons resolved, by resolution name
    resolved: dict[str, int] = field(default_factory=dict)
    closed_evaluations: int = 0
    status_before: int | None = None
    status_after: int | None = None
    # the report summary was rewritten, and whether its latest covered day moved
    summary_written: bool = False
    covered_until_moved: bool = False
    # the prescription-day the worklist shows (fkprescricao_ultima) moved
    pointer_moved: bool = False
    # what the worklist filters by (indicadores) changed
    features_changed: bool = False
    # when the rule was due before this run and when it is due next
    # (dt_proximo_recalculo), and how late this run came after it was due
    due_before: datetime | None = None
    due_after: datetime | None = None
    due_lateness_seconds: int | None = None

    @property
    def rule_changed(self) -> bool:
        """Whether a reason, an evaluation or the status changed"""
        return bool(
            self.opened
            or self.refreshed
            or self.resolved
            or self.closed_evaluations
            or self.status_before != self.status_after
        )

    @property
    def effective(self) -> bool:
        """Whether the run wrote anything a user or the report reads"""
        return (
            self.rule_changed
            or self.summary_written
            or self.pointer_moved
            or self.features_changed
        )

    def to_log(self) -> dict:
        """The effect as the fields of the job's log event"""
        return {
            "effective": self.effective,
            "ruleChanged": self.rule_changed,
            "opened": self.opened,
            "refreshed": self.refreshed,
            "resolved": self.resolved,
            "closedEvaluations": self.closed_evaluations,
            "statusBefore": self.status_before,
            "statusAfter": self.status_after,
            "summaryWritten": self.summary_written,
            "coveredUntilMoved": self.covered_until_moved,
            "pointerMoved": self.pointer_moved,
            "featuresChanged": self.features_changed,
            "dueBefore": dateutils.to_iso(self.due_before),
            "dueAfter": dateutils.to_iso(self.due_after),
            "dueLatenessSeconds": self.due_lateness_seconds,
        }


def latest_covered_day(summary: dict | None) -> str | None:
    """The latest day any course of a report summary covered (ISO date)"""
    days = [
        c.get("coveredUntil")
        for c in (summary or {}).get("courses") or []
        if c.get("coveredUntil")
    ]
    return max(days) if days else None


def course_drug(course: Course) -> int:
    """The drug of a course"""
    return course.items[0].id_drug


def review_required(course: Course, exceptions: ReviewExceptions) -> bool:
    """Whether the course needs review: its drug (or the drug's substance) is
    not among the schema's review exceptions"""
    return not exceptions.is_exempt(course_drug(course), course.items[-1].id_substance)


def is_ongoing(course: Course, now: datetime) -> bool:
    """Whether the course is running at `now`.

    A suspended course is over once suspended. Otherwise it is kept for the
    same tolerance the courses are grouped with: the next daily prescription
    may still arrive and continue it, and closing its evaluation in between
    would send the patient back to pending for nothing.
    """
    if course.last_item.suspended:
        return course.end > now

    return course.end + GAP_TOLERANCE > now


def evaluation_matches_course(
    evaluation: AntimicrobialEvaluation, course: Course
) -> bool:
    """Whether an evaluation was made for this course of the drug"""
    return (
        evaluation.id_drug == course_drug(course)
        and course.start <= evaluation.course_start <= course.end
    )


def item_posology(item: TimelineItem) -> dict:
    """The posology of a prescribed item"""
    return {
        "idPrescriptionDrug": str(item.id_prescription_drug),
        "dose": item.dose,
        "doseconv": item.doseconv,
        "measureUnit": item.measure_unit,
        "frequency": item.frequency,
        "dailyFrequency": item.daily_frequency,
        "route": item.route,
    }


# what same_posology compares, kept on a course that watches its posology
COMPARED_POSOLOGY_FIELDS = (
    "dose",
    "doseconv",
    "measureUnit",
    "frequency",
    "dailyFrequency",
    "route",
)


@dataclass(frozen=True)
class PrescribedAntimicrobial:
    """An antimicrobial item prescalc processed, with its posology as
    item_posology describes it"""

    id_drug: int
    posology: dict
    # the drug's substance, to tell whether the schema exempted it from review
    id_substance: int | None = None


def drug_list_posology(item: dict) -> dict:
    """The posology of an item of the prescription view's drug list (what
    prescalc processes), with the same fields as item_posology"""
    measure_unit = item.get("measureUnit") or {}
    frequency = item.get("frequency") or {}
    return {
        "dose": item.get("dose"),
        "doseconv": item.get("doseconv"),
        "measureUnit": measure_unit.get("label"),
        "frequency": frequency.get("label"),
        "dailyFrequency": item.get("dayFrequency"),
        "route": item.get("route"),
    }


def posology_snapshot(course: Course) -> dict:
    """The posology of the latest item of a course, kept on its evaluation"""
    return item_posology(course.items[-1])


def _same_number(a, b) -> bool:
    return round(float(a), 4) == round(float(b), 4)


def _same_text(a, b) -> bool:
    return (a or "").strip().upper() == (b or "").strip().upper()


def same_posology(evaluated: dict, current: dict) -> bool:
    """Whether two posologies are the same treatment.

    Dose and frequency are compared converted (default unit, doses per day)
    when both sides have it, so writing the same posology another way is not
    a change; otherwise as written.
    """
    if evaluated.get("doseconv") is not None and current.get("doseconv") is not None:
        same_dose = _same_number(evaluated["doseconv"], current["doseconv"])
    elif evaluated.get("dose") is not None and current.get("dose") is not None:
        same_dose = _same_number(evaluated["dose"], current["dose"]) and _same_text(
            evaluated.get("measureUnit"), current.get("measureUnit")
        )
    else:
        same_dose = evaluated.get("dose") is None and current.get("dose") is None

    if (
        evaluated.get("dailyFrequency") is not None
        and current.get("dailyFrequency") is not None
    ):
        same_frequency = _same_number(
            evaluated["dailyFrequency"], current["dailyFrequency"]
        )
    else:
        same_frequency = _same_text(
            evaluated.get("frequency"), current.get("frequency")
        )

    return (
        same_dose
        and same_frequency
        and _same_text(evaluated.get("route"), current.get("route"))
    )


def posology_changed(evaluation: AntimicrobialEvaluation, course: Course) -> bool:
    """Whether the course is no longer prescribed as its evaluation judged it.

    Only the latest prescription counts, and any of its items of the drug
    matching is enough: a drug written in two lines (e.g. a loading dose)
    must not flip between changed and unchanged.
    """
    latest = course.items[-1].id_prescription
    return not any(
        same_posology(evaluation.posology, item_posology(item))
        for item in course.items
        if item.id_prescription == latest
    )


def load_courses(admission_number: int, now: datetime) -> AdmissionCourses:
    """The antimicrobial courses of an admission and which of them are running"""
    items = [
        build_item(row, now=now)
        for row in antimicrobial_repository.get_admission_antimicrobials(
            admission_number=admission_number
        )
    ]
    courses = group_courses(items)

    # discharged as infection_control_repository.is_discharged tells it
    patient = patient_repository.get_patient_by_admission(
        admission_number=admission_number
    )
    discharged = (
        patient is not None
        and patient.dischargeDate is not None
        and patient.dischargeDate <= now
    )

    return AdmissionCourses(
        now=now,
        courses=courses,
        ongoing=[] if discharged else [c for c in courses if is_ongoing(c, now)],
        discharged=discharged,
        patient=patient,
    )


def resolve_pending(
    pending: InfectionControlPending,
    resolution: InfectionControlResolutionEnum,
    user_id: int,
    now: datetime,
    id_review: int | None = None,
):
    """Close a pending reason"""
    pending.resolved_at = now
    pending.resolution_type = resolution.value
    pending.resolved_by = user_id
    pending.id_review = id_review


def record_evaluation(
    review: InfectionControlReview,
    course: Course,
    evaluation_data: AntimicrobialEvaluationRequest,
    active_evaluations: list[AntimicrobialEvaluation],
    open_pendings: list[InfectionControlPending],
    user_id: int,
    now: datetime,
    exam_triggers: list[dict] | None = None,
) -> AntimicrobialEvaluation:
    """Record the evaluation of a running course made in a review.

    The new evaluation replaces the one in force and resolves the reasons of
    its drug. `exam_triggers` are the exam trigger rules it turns on, with
    their baselines (exam_trigger_service.snapshot), kept among its triggers
    after the pending types. When it only covers a period over before the evaluation in force
    started, it is a record of the past: it goes straight to the history and
    leaves that evaluation and its reasons as they are.
    """
    latest = course.items[-1]
    in_force = [
        previous
        for previous in active_evaluations
        if evaluation_matches_course(previous, course)
    ]
    retroactive = bool(in_force) and all(
        # an evaluation of a course not started yet starts in the future: it
        # has been in force since it was saved
        evaluation_data.validUntil < min(previous.valid_from, now)
        for previous in in_force
    )

    evaluation = AntimicrobialEvaluation()
    evaluation.id_review = review.id
    evaluation.admission_number = review.admission_number
    evaluation.id_drug = evaluation_data.idDrug
    evaluation.id_prescription = latest.id_prescription
    evaluation.id_prescription_drug = latest.id_prescription_drug
    evaluation.course_start = course.start
    evaluation.conforming = evaluation_data.conforming
    evaluation.id_intervention_reasons = (
        sorted(set(evaluation_data.interventionReasons)) or None
    )
    evaluation.id_substitute_drug = evaluation_data.substituteDrug
    evaluation.notes = evaluation_data.notes
    evaluation.treatment_type = evaluation_data.treatmentType
    evaluation.infection_foci = sorted(set(evaluation_data.infectionFoci)) or None
    evaluation.posology = posology_snapshot(course)
    evaluation.valid_from = evaluation_data.validFrom or now
    evaluation.valid_until = evaluation_data.validUntil
    evaluation.triggers = sorted(set(evaluation_data.triggers)) + (exam_triggers or [])
    evaluation.status = AntimicrobialEvaluationStatusEnum.ACTIVE.value
    evaluation.created_at = now
    evaluation.created_by = user_id
    if retroactive:
        evaluation.status = AntimicrobialEvaluationStatusEnum.CLOSED.value
        evaluation.closed_at = now
        evaluation.closing_type = AntimicrobialEvaluationClosingEnum.RETROACTIVE.value
    db.session.add(evaluation)
    db.session.flush()

    if retroactive:
        return evaluation

    for previous in in_force:
        previous.status = AntimicrobialEvaluationStatusEnum.SUPERSEDED.value
        previous.closed_at = now
        previous.closing_type = AntimicrobialEvaluationClosingEnum.SUPERSEDED.value
        previous.id_superseded_by = evaluation.id
        previous.updated_at = now
        previous.updated_by = user_id

    for pending in open_pendings:
        if (
            pending.id_drug == evaluation.id_drug
            and pending.pending_type in EVALUATION_RESOLVED_TYPES
        ):
            resolve_pending(
                pending,
                resolution=InfectionControlResolutionEnum.EVALUATED,
                user_id=user_id,
                now=now,
                id_review=review.id,
            )

    return evaluation


def resolve_on_review(
    review: InfectionControlReview,
    open_pendings: list[InfectionControlPending],
    user_id: int,
    now: datetime,
):
    """Resolve the reasons any saved review settles (never reviewed, scheduled
    date), whatever drugs it evaluates"""
    for pending in open_pendings:
        if (
            pending.resolved_at is None
            and pending.pending_type in REVIEW_RESOLVED_TYPES
        ):
            resolve_pending(
                pending,
                resolution=InfectionControlResolutionEnum.REVIEW_SAVED,
                user_id=user_id,
                now=now,
                id_review=review.id,
            )


def sync_admission(
    admission_number: int,
    schema: str,
    origin: InfectionControlOriginEnum,
    user_id: int,
    now: datetime | None = None,
    lock_timeout_ms: int | None = None,
    lite: bool = False,
) -> InfectionControlAdmission | None:
    """Bring an admission's record up to date with its antimicrobials.

    The record is created (as pending) when the admission has a running
    course and is not followed yet. Returns the record, or None when the
    admission is not followed and has nothing running. `lite` runs the rule
    of the lite mode (see apply_rule).
    """
    admission, _ = sync_admission_with_effect(
        admission_number=admission_number,
        schema=schema,
        origin=origin,
        user_id=user_id,
        now=now,
        lock_timeout_ms=lock_timeout_ms,
        lite=lite,
    )
    return admission


def sync_admission_with_effect(
    admission_number: int,
    schema: str,
    origin: InfectionControlOriginEnum,
    user_id: int,
    now: datetime | None = None,
    lock_timeout_ms: int | None = None,
    lite: bool = False,
) -> tuple[InfectionControlAdmission | None, RuleEffect | None]:
    """sync_admission, also returning what the rule changed (None when it
    did not run: not followed and nothing running)"""
    now = now or datetime.now()
    admission_courses = load_courses(admission_number=admission_number, now=now)

    admission = infection_control_repository.lock_admission(
        admission_number=admission_number, lock_timeout_ms=lock_timeout_ms
    )
    if admission is None:
        if not admission_courses.ongoing:
            return None, None

        infection_control_repository.create_admission(
            admission_number=admission_number,
            origin=origin.value,
            user_id=user_id,
            now=now,
        )
        admission = infection_control_repository.lock_admission(
            admission_number=admission_number, lock_timeout_ms=lock_timeout_ms
        )

    effect = apply_rule(
        admission=admission,
        admission_courses=admission_courses,
        schema=schema,
        origin=origin,
        user_id=user_id,
        lite=lite,
    )

    return admission, effect


def course_reasons(
    course: Course,
    evaluation: AntimicrobialEvaluation | None,
    now: datetime,
    exam_results: exam_trigger_service.ExamResults | None = None,
    cultures: list[culture_trigger_service.CultureRelease] | None = None,
) -> list[tuple[InfectionControlPendingTypeEnum, dict]]:
    """The reasons a running course gives, with their details, judged by its
    active evaluation (and, for its exam and culture triggers, the exam results
    and the released cultures)"""
    if evaluation is None:
        return [
            (
                InfectionControlPendingTypeEnum.NO_EVALUATION,
                {"courseStart": dateutils.to_iso(course.start)},
            )
        ]

    triggers = pending_triggers(evaluation)
    reasons = []
    # expired only while the drug runs past the validity: a course kept in
    # the gap tolerance after its last order ended is not running past it
    if (
        InfectionControlPendingTypeEnum.EXPIRED.value in triggers
        and evaluation.valid_until <= now
        and evaluation.valid_until < course.end
    ):
        reasons.append(
            (
                InfectionControlPendingTypeEnum.EXPIRED,
                {"validUntil": dateutils.to_iso(evaluation.valid_until)},
            )
        )

    if (
        InfectionControlPendingTypeEnum.POSOLOGY_CHANGED.value in triggers
        and posology_changed(evaluation, course)
    ):
        reasons.append(
            (
                InfectionControlPendingTypeEnum.POSOLOGY_CHANGED,
                {
                    "evaluated": evaluation.posology,
                    "current": posology_snapshot(course),
                },
            )
        )

    # one reason per evaluation (the open reasons' unique index), naming
    # every rule a result met
    matches = exam_trigger_service.exam_matches(
        evaluation=evaluation, course=course, results=exam_results, now=now
    )
    if matches:
        reasons.append(
            (InfectionControlPendingTypeEnum.EXAM_RESULT, {"matches": matches})
        )

    culture = culture_trigger_service.culture_match(
        evaluation=evaluation, cultures=cultures, now=now
    )
    if culture:
        reasons.append((InfectionControlPendingTypeEnum.CULTURE_RESULT, culture))

    return reasons


def course_stops_at(course: Course) -> datetime | None:
    """When a running course stops running with no new prescription (see
    is_ongoing): its end, plus the gap tolerance unless suspended. None for a
    course with an open-ended order, which runs until someone suspends it"""
    if course.last_item.suspended:
        return course.end

    if any(i.planned_end is None and not i.suspended for i in course.items):
        return None

    return course.end + GAP_TOLERANCE


def next_due_at(
    ongoing: list[Course],
    evaluations: list[AntimicrobialEvaluation],
    next_review_date: datetime | None,
    now: datetime,
    discharge_date: datetime | None = None,
    exceptions: ReviewExceptions = NO_EXCEPTIONS,
    review: bool = True,
) -> datetime | None:
    """The earliest moment after `now` when the rule would change the record
    with no new data (dt_proximo_recalculo), None when nothing is due: a
    running course stopping, an evaluation in force expiring (EXPIRED
    trigger) or the scheduled review date, on a course that needs review,
    and a discharge dated ahead. Without `review` (the lite mode) None: its
    nightly run is enough. What new data changes (prescriptions, exams,
    cultures, a discharge recorded late) is queued or swept, not due"""
    if not review:
        return None

    reviewable = [c for c in ongoing if review_required(c, exceptions)]
    moments = [course_stops_at(c) for c in ongoing]

    for evaluation in evaluations:
        if (
            InfectionControlPendingTypeEnum.EXPIRED.value
            in pending_triggers(evaluation)
            and evaluation.valid_until is not None
            and any(evaluation_matches_course(evaluation, c) for c in reviewable)
        ):
            moments.append(evaluation.valid_until)

    if reviewable:
        moments.append(next_review_date)

    moments.append(discharge_date)

    future = [m for m in moments if m is not None and m > now]
    return min(future) if future else None


def plan_rule(
    ongoing: list[Course],
    discharged: bool,
    id_last_review: int | None,
    active_evaluations: list[AntimicrobialEvaluation],
    open_pendings: list[InfectionControlPending],
    now: datetime,
    next_review_date: datetime | None = None,
    exam_results: exam_trigger_service.ExamResults | None = None,
    cultures: list[culture_trigger_service.CultureRelease] | None = None,
    exceptions: ReviewExceptions = NO_EXCEPTIONS,
    review: bool = True,
) -> RulePlan:
    """Decide which evaluations close, which reasons open or resolve and the
    resulting status, without touching the database (the exam results the
    evaluations' exam triggers watch, the released cultures and the review
    exceptions are read before). Without `review` (the lite mode) nothing is
    reviewable, as if every course were exempt"""
    plan = RulePlan()
    # only these open reasons; an exempt course still runs (its evaluation
    # stays in force, the record stays followed)
    reviewable = (
        [c for c in ongoing if review_required(c, exceptions)] if review else []
    )

    # evaluations of courses that are over are no longer in force
    kept_evaluations = []
    for evaluation in active_evaluations:
        if any(evaluation_matches_course(evaluation, c) for c in ongoing):
            kept_evaluations.append(evaluation)
        else:
            plan.close_evaluations.append(evaluation.id)

    if plan.close_evaluations:
        plan.closing_type = (
            AntimicrobialEvaluationClosingEnum.DISCHARGE
            if discharged
            else AntimicrobialEvaluationClosingEnum.COURSE_ENDED
        )

    if reviewable:
        if id_last_review is None:
            plan.open_pendings.append(
                {"pending_type": InfectionControlPendingTypeEnum.NEVER_REVIEWED}
            )

        if next_review_date is not None and next_review_date <= now:
            plan.open_pendings.append(
                {
                    "pending_type": InfectionControlPendingTypeEnum.SCHEDULED_DATE,
                    "details": {"nextReviewDate": dateutils.to_iso(next_review_date)},
                }
            )

        for course in reviewable:
            latest = course.items[-1]
            evaluation = next(
                (e for e in kept_evaluations if evaluation_matches_course(e, course)),
                None,
            )
            for pending_type, details in course_reasons(
                course, evaluation, now, exam_results=exam_results, cultures=cultures
            ):
                plan.open_pendings.append(
                    {
                        "pending_type": pending_type,
                        "id_drug": course_drug(course),
                        "id_prescription": latest.id_prescription,
                        "id_evaluation": evaluation.id if evaluation else None,
                        "details": {"drug": latest.drug, **details},
                    }
                )

    # reasons of drugs that stopped running are resolved, and so are those of
    # drugs exempted from review while they were open
    ongoing_drugs = {course_drug(c) for c in ongoing}
    reviewable_drugs = {course_drug(c) for c in reviewable}
    still_open = 0
    for pending in open_pendings:
        if not ongoing:
            resolution = (
                InfectionControlResolutionEnum.DISCHARGE
                if discharged
                else InfectionControlResolutionEnum.DRUG_NO_LONGER_ACTIVE
            )
        elif (
            pending.id_drug is not None and pending.id_drug not in ongoing_drugs
        ) or pending.id_evaluation in plan.close_evaluations:
            # a drug restarted in a new course: the old evaluation's reasons go
            resolution = InfectionControlResolutionEnum.DRUG_NO_LONGER_ACTIVE
        elif (pending.id_drug is None and not reviewable) or (
            pending.id_drug is not None and pending.id_drug not in reviewable_drugs
        ):
            resolution = InfectionControlResolutionEnum.NOT_REQUIRED
        else:
            still_open += 1
            continue

        plan.resolve_pendings.setdefault(resolution, []).append(pending.id)

    # reasons opened now are always for running drugs, so they stay open
    if not ongoing:
        plan.status = InfectionControlStatusEnum.CLOSED
    elif still_open or plan.open_pendings:
        plan.status = InfectionControlStatusEnum.PENDING
    else:
        plan.status = InfectionControlStatusEnum.REVISED

    return plan


def course_active_until(course: Course) -> str | None:
    """Until when a running course is still prescribed (its last order ends or
    was suspended), None while it holds an open-ended CPOE order with no
    suspension: it runs until someone suspends it (build_item ends it at the
    time of the run, which would read as ended right after). An open-ended
    order suspended ahead runs until its suspension. After that the course is
    only kept for the gap tolerance (is_ongoing). Kept as a time, not as a
    flag, so the worklist compares it with the time of the search: the rule
    runs only a few times a day"""
    ends = []
    for item in course.items:
        if item.planned_end is None and not item.suspended:
            if item.suspended_date is None:
                return None
            ends.append(max(item.suspended_date, item.start))
        else:
            ends.append(item.end)

    return dateutils.to_iso(max(ends))


def admission_features(
    ongoing: list[Course],
    evaluations: list[AntimicrobialEvaluation],
    posology_pending_drugs: set[int] | None = None,
    exceptions: ReviewExceptions = NO_EXCEPTIONS,
    courses: list[Course] | None = None,
    expired_pending_drugs: set[int] | None = None,
) -> dict:
    """What the worklist filters by, kept on the admission record (indicadores)
    as prescalc keeps the drugs of a prescription: joining the prescriptions of
    every followed admission on each search would cost too much.

    Each running course (drug, substance, AWaRe level and start, so a drug can
    be searched on a treatment day; its end, so the worklist tells a course
    still prescribed from one kept only for the gap tolerance, see
    course_active_until) and whether an evaluation in force judged one non
    conforming. Nothing runs on a closed record. It holds as of the
    last time the rule ran.

    It also tells prescalc whether to queue the admission for the rule
    (prescalc_needs_rule): the running drugs, and the posology a course was
    evaluated with (evaluatedPosology) when its evaluation watches posology
    changes and no posology reason of the drug is open (posology_pending_drugs),
    and when its evaluation expires (validUntil) when the evaluation watches
    its expiry and no expired reason of the drug is open
    (expired_pending_drugs).

    Each course says whether it needs review (the schema's review exceptions),
    and the record whether any running course does (reviewRequired, the
    worklist hides the records without one unless asked). With nothing running
    the record keeps whether any of its courses (all of them, when given) did,
    so a closed record that only ran exempt courses stays hidden too.
    """
    posology_pending_drugs = posology_pending_drugs or set()
    expired_pending_drugs = expired_pending_drugs or set()

    def course_features(course: Course) -> dict:
        required = review_required(course, exceptions)
        features = {
            "idDrug": course_drug(course),
            "idSubstance": course.items[-1].id_substance,
            "awareLevel": course.items[-1].atb_level,
            "start": dateutils.to_iso(course.start),
            "end": course_active_until(course),
            "reviewRequired": required,
        }
        evaluation = next(
            (e for e in evaluations if evaluation_matches_course(e, course)), None
        )
        # an exempt course opens no posology reason: nothing for prescalc to
        # compare
        if (
            required
            and evaluation is not None
            and evaluation.posology
            and InfectionControlPendingTypeEnum.POSOLOGY_CHANGED.value
            in pending_triggers(evaluation)
            and course_drug(course) not in posology_pending_drugs
        ):
            features["evaluatedPosology"] = {
                key: evaluation.posology.get(key) for key in COMPARED_POSOLOGY_FIELDS
            }
        # a daily prescription can carry the course past an expiry the rule
        # already judged (it was due then, with the course ending before it):
        # prescalc queues it (prescalc_needs_rule)
        if (
            required
            and evaluation is not None
            and evaluation.valid_until is not None
            and InfectionControlPendingTypeEnum.EXPIRED.value
            in pending_triggers(evaluation)
            and course_drug(course) not in expired_pending_drugs
        ):
            features["validUntil"] = dateutils.to_iso(evaluation.valid_until)
        return features

    judged = ongoing or courses or []
    return {
        "courses": [course_features(course) for course in ongoing],
        "nonConforming": any(not e.conforming for e in evaluations),
        "reviewRequired": not judged
        or any(review_required(c, exceptions) for c in judged),
    }


def prescalc_needs_rule(
    features: dict | None,
    antimicrobials: list[PrescribedAntimicrobial],
    now: datetime | None = None,
) -> bool:
    """Whether the antimicrobials prescalc processed can open a reason on a
    followed record, judged by what the rule last kept on it
    (admission_features):
    * a drug without a running course: a new drug or a course restarting. A
      record the rule hasn't run on yet has no courses, so every drug counts;
    * a drug whose course watches its posology (evaluatedPosology) and none of
      whose items is prescribed as evaluated (same_posology). A course kept
      before the posology was stored has none: its change waits for the full
      run until the rule runs on it again;
    * a drug whose evaluation watches its expiry and expired (validUntil, at
      `now`): the rule judged the expiry when it was due, maybe with the
      course ending before it, and this prescription carries the course on.

    Everything else (a course ending, discharge) only time changes: the rule
    keeps when it is due (next_due_at).
    """
    courses = {
        course.get("idDrug"): course for course in (features or {}).get("courses") or []
    }
    posologies_by_drug: dict[int, list[dict]] = {}
    for antimicrobial in antimicrobials:
        posologies_by_drug.setdefault(antimicrobial.id_drug, []).append(
            antimicrobial.posology
        )

    for id_drug, posologies in posologies_by_drug.items():
        course = courses.get(id_drug)
        if course is None:
            return True

        evaluated = course.get("evaluatedPosology")
        if evaluated and not any(
            same_posology(evaluated, posology) for posology in posologies
        ):
            return True

        # its evaluation expired: the rule judged it when it was due, maybe
        # with the course ending before it, and this prescription carries the
        # course on
        valid_until = course.get("validUntil")
        if valid_until and datetime.fromisoformat(valid_until) <= (
            now or datetime.now()
        ):
            return True

    return False


def apply_rule(
    admission: InfectionControlAdmission,
    admission_courses: AdmissionCourses,
    schema: str,
    origin: InfectionControlOriginEnum,
    user_id: int,
    lite: bool = False,
) -> RuleEffect:
    """Plan the rule for a locked admission record and write the plan: close
    evaluations, open and resolve pending reasons, set the status and keep
    what the worklist filters by. Returns what it changed.

    `lite` (the lite mode, only the report's DOT/LOT) plans with nothing to
    review: no reason opens and the open ones are resolved, so the record is
    revised while a course runs and closed after. It reads no exams, cultures
    or last prescription-day (the worklist's), only what the summary needs"""
    now = admission_courses.now
    admission_number = admission.admission_number
    # as the record was, to tell what this run changed
    effect = RuleEffect(
        status_before=admission.status, due_before=admission.next_due_at
    )
    if admission.next_due_at is not None and admission.next_due_at <= now:
        effect.due_lateness_seconds = round(
            (now - admission.next_due_at).total_seconds()
        )
    features_before = admission.features
    pointer_before = admission.id_last_prescription
    covered_before = latest_covered_day(admission.summary)
    # every evaluation, for the summary; the rule judges the ones in force
    evaluations = infection_control_repository.get_evaluations(
        admission_number=admission_number
    )
    active_evaluations = [
        e
        for e in evaluations
        if e.status == AntimicrobialEvaluationStatusEnum.ACTIVE.value
    ]
    open_pendings = infection_control_repository.get_open_pendings(
        admission_number=admission_number
    )
    exceptions = review_exception_service.load()

    plan = plan_rule(
        ongoing=admission_courses.ongoing,
        discharged=admission_courses.discharged,
        id_last_review=admission.id_last_review,
        active_evaluations=active_evaluations,
        open_pendings=open_pendings,
        now=now,
        next_review_date=admission.next_review_date,
        exam_results=(
            None
            if lite
            else exam_trigger_service.load_results(
                admission_number=admission_number,
                schema=schema,
                evaluations=active_evaluations,
                patient=admission_courses.patient,
            )
        ),
        # read by the scheduled job only: a review save holds the record meanwhile, and a
        # culture it would see the next run sees (light runs follow the culture cache)
        cultures=(
            culture_trigger_service.load_cultures(
                schema=schema,
                evaluations=active_evaluations,
                patient=admission_courses.patient,
            )
            if origin == InfectionControlOriginEnum.JOB and not lite
            else None
        ),
        exceptions=exceptions,
        review=not lite,
    )

    evaluations_by_id = {e.id: e for e in active_evaluations}
    for id_evaluation in plan.close_evaluations:
        evaluation = evaluations_by_id[id_evaluation]
        evaluation.status = AntimicrobialEvaluationStatusEnum.CLOSED.value
        evaluation.closed_at = now
        evaluation.closing_type = plan.closing_type.value
        evaluation.updated_at = now
        evaluation.updated_by = user_id
    effect.closed_evaluations = len(plan.close_evaluations)

    open_by_evaluation = {(p.pending_type, p.id_evaluation): p for p in open_pendings}
    for pending in plan.open_pendings:
        opened = infection_control_repository.open_pending(
            admission_number=admission_number,
            pending_type=pending["pending_type"].value,
            origin=origin.value,
            user_id=user_id,
            now=now,
            id_drug=pending.get("id_drug"),
            id_prescription=pending.get("id_prescription"),
            id_evaluation=pending.get("id_evaluation"),
            details=pending.get("details"),
        )
        if opened:
            name = pending["pending_type"].name
            effect.opened[name] = effect.opened.get(name, 0) + 1
        # an open culture reason names every culture released since its
        # evaluation, including the ones that came after it opened
        if (
            not opened
            and pending["pending_type"]
            == InfectionControlPendingTypeEnum.CULTURE_RESULT
        ):
            current = open_by_evaluation.get(
                (pending["pending_type"].value, pending.get("id_evaluation"))
            )
            if current is not None and current.details != pending.get("details"):
                current.details = pending.get("details")
                effect.refreshed += 1

    pendings_by_id = {p.id: p for p in open_pendings}
    for resolution, id_pending_list in plan.resolve_pendings.items():
        for id_pending in id_pending_list:
            resolve_pending(
                pendings_by_id[id_pending],
                resolution=resolution,
                user_id=user_id,
                now=now,
            )
        if id_pending_list:
            effect.resolved[resolution.name] = len(id_pending_list)

    if admission.status != plan.status.value:
        admission.status = plan.status.value
        admission.status_date = now
        admission.updated_at = now
        admission.updated_by = user_id

    resolved = {
        id_pending
        for id_pending_list in plan.resolve_pendings.values()
        for id_pending in id_pending_list
    }
    posology_changed = InfectionControlPendingTypeEnum.POSOLOGY_CHANGED
    admission.features = admission_features(
        ongoing=admission_courses.ongoing,
        evaluations=[
            e for e in active_evaluations if e.id not in plan.close_evaluations
        ],
        # its reason is open: no need to watch the posology until it is reviewed
        posology_pending_drugs={
            p.id_drug
            for p in open_pendings
            if p.pending_type == posology_changed.value and p.id not in resolved
        }
        | {
            p["id_drug"]
            for p in plan.open_pendings
            if p["pending_type"] == posology_changed
        },
        exceptions=exceptions,
        courses=admission_courses.courses,
        # its reason is open: prescalc needn't queue it until it is reviewed
        expired_pending_drugs={
            p.id_drug
            for p in open_pendings
            if p.pending_type == InfectionControlPendingTypeEnum.EXPIRED.value
            and p.id not in resolved
        }
        | {
            p["id_drug"]
            for p in plan.open_pendings
            if p["pending_type"] == InfectionControlPendingTypeEnum.EXPIRED
        },
    )
    # the reads below don't depend on the changes above: without autoflush
    # the record is written once, by the flush at the end
    with db.session.no_autoflush:
        # prescalc points a new record at its prescription-day; the patient
        # changes department and bed after that (the worklist's: not in lite)
        if not lite:
            admission.id_last_prescription = (
                infection_control_repository.get_last_prescription_day_id(
                    admission_number=admission_number
                )
            )
        admission.recalculated_at = now
        admission.next_due_at = next_due_at(
            ongoing=admission_courses.ongoing,
            evaluations=[
                e for e in active_evaluations if e.id not in plan.close_evaluations
            ],
            next_review_date=admission.next_review_date,
            now=now,
            discharge_date=(
                admission_courses.patient.dischargeDate
                if admission_courses.patient is not None
                else None
            ),
            exceptions=exceptions,
            review=not lite,
        )
        effect.due_after = admission.next_due_at
        # what the infection control report reads of the admission
        effect.summary_written = infection_control_summary_service.update_summary(
            admission=admission,
            admission_courses=admission_courses,
            status=plan.status,
            evaluations=evaluations,
            exceptions=exceptions,
            # nothing is reviewed in lite: its courses never need review
            review=not lite,
        )
    db.session.flush()

    effect.status_after = admission.status
    effect.features_changed = admission.features != features_before
    effect.pointer_moved = admission.id_last_prescription != pointer_before
    effect.covered_until_moved = latest_covered_day(admission.summary) != covered_before
    return effect


def follow_from_prescalc(
    schema: str,
    admission_number: int,
    features: dict,
    user_id: int,
    id_prescription_day: int,
    id_prescription: int | None = None,
    antimicrobials: list[PrescribedAntimicrobial] | None = None,
):
    """Prescalc hook: follow an admission whose prescription-day has an
    antimicrobial.

    Only what can't wait for the job, and cheap enough for prescalc (no
    antimicrobial history, no wait for a record being reviewed):
    * an admission not followed yet gets its record, pending and never
      reviewed, pointed at this prescription-day (the job keeps it on the
      latest one);
    * a closed record is reopened as pending (the antimicrobial restarted).

    A discharged patient is left alone. When every antimicrobial prescalc
    processed (not suspended: `antimicrobials`) is exempt from review (the
    schema's review exceptions), the record is created or reopened revised,
    without the never reviewed reason and hidden from the worklist until the
    rule runs on it (indicadores.reviewRequired false). Without any (all
    suspended), it is followed as before.

    A followed record is left to the job, which also opens the reasons of each
    drug: prescalc queues it for the light run right after this hook when its
    antimicrobials can open a reason (admission_queue_service.notify,
    prescalc_needs_rule; a record created or reopened here always can). Only
    for schemas with the INFECTION_CONTROL feature, or the lite mode
    (INFECTION_CONTROL_LITE alone): there the record is created or reopened
    revised, without reasons, and nothing is queued (the queue's consumer is
    the full mode's), since only the report's DOT/LOT reads it.

    Runs in a savepoint and never raises: the prescription-day is the core
    product and must be saved even if this step fails.
    """
    if not features or not features.get("am"):
        return

    # flush prescalc's own changes first: begin_nested() would flush them inside
    # the try below, and their errors must surface as prescalc errors
    db.session.flush()

    try:
        with (
            db.session.begin_nested(),
            infection_control_repository.lock_timeout(PRESCALC_LOCK_TIMEOUT_MS),
        ):
            mode = infection_control_mode_service.get_mode()
            if mode is None:
                return

            lite = mode == InfectionControlModeEnum.LITE
            _follow_from_prescalc(
                admission_number=admission_number,
                user_id=user_id,
                now=datetime.now(),
                id_prescription_day=id_prescription_day,
                id_prescription=id_prescription,
                review_required=(
                    False if lite else _prescalc_review_required(antimicrobials)
                ),
                lite=lite,
            )
    except Exception as e:  # noqa: BLE001 - must not break the prescription-day
        # same event as the static context's errors, which is the one monitored
        logger.backend_logger.error(
            json.dumps(
                {
                    "event": "backend_exception",
                    "path": "infection_control_status_service.follow_from_prescalc",
                    "schema": schema,
                    "message": str(e),
                    "admission_number": admission_number,
                }
            )
        )


def _prescalc_review_required(
    antimicrobials: list[PrescribedAntimicrobial] | None,
) -> bool:
    """Whether an antimicrobial prescalc processed needs review (any, when it
    processed none not suspended: followed as before the exceptions)"""
    if not antimicrobials:
        return True

    exceptions = review_exception_service.load()
    return any(
        not exceptions.is_exempt(a.id_drug, a.id_substance) for a in antimicrobials
    )


def _follow_from_prescalc(
    admission_number: int,
    user_id: int,
    now: datetime,
    id_prescription_day: int,
    id_prescription: int | None,
    review_required: bool = True,
    lite: bool = False,
):
    """Create or reopen the record of an admission whose prescription-day has
    an antimicrobial (see follow_from_prescalc); in the lite mode revised,
    without reasons and without the worklist's indicadores"""
    # a discharged patient's prescriptions are still recalculated
    # (e.g. drugs suspended at discharge): they start nothing
    if infection_control_repository.is_discharged(
        admission_number=admission_number, now=now
    ):
        return

    # only exempt antimicrobials: nothing to review until the rule says
    # otherwise (it runs soon: prescalc queues a record it created or reopened)
    status = (
        InfectionControlStatusEnum.PENDING
        if review_required
        else InfectionControlStatusEnum.REVISED
    )
    # the worklist's: the lite mode has none
    features = None if review_required or lite else {"reviewRequired": False}
    created = infection_control_repository.create_admission(
        admission_number=admission_number,
        origin=InfectionControlOriginEnum.PRESCALC.value,
        user_id=user_id,
        now=now,
        id_last_prescription=id_prescription_day,
        status=status.value,
        features=features,
    )
    reopened = (
        None
        if created
        else infection_control_repository.reopen_admission(
            admission_number=admission_number,
            user_id=user_id,
            now=now,
            status=status.value,
            features=features,
        )
    )

    # a followed record shows this prescription-day's department and bed
    # right away, without waiting for the rule (the lite mode keeps none)
    if not created and not lite:
        infection_control_repository.advance_last_prescription(
            admission_number=admission_number,
            id_prescription_day=id_prescription_day,
        )

    # reopened after a review: the job opens the reasons of its drugs
    if not review_required:
        return

    if created or (reopened and reopened.id_last_review is None):
        infection_control_repository.open_pending(
            admission_number=admission_number,
            pending_type=InfectionControlPendingTypeEnum.NEVER_REVIEWED.value,
            origin=InfectionControlOriginEnum.PRESCALC.value,
            user_id=user_id,
            now=now,
            id_prescription=id_prescription,
        )
