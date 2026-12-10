from datetime import datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AfterValidator, BaseModel, Field, StrictBool
from pydantic_core import PydanticCustomError

from models.infection_control_config import (
    MAX_REVIEW_EXCEPTIONS,
    MAX_TIMELINE_EXAMS,
    ExamTriggerRuleInput,
    normalize_exam_refs,
)

# dates are stored as naive local (hospital) time
LOCAL_TZ = ZoneInfo("America/Sao_Paulo")


def _to_local_naive(value: datetime) -> datetime:
    if value.tzinfo is not None:
        return value.astimezone(LOCAL_TZ).replace(tzinfo=None)
    return value


LocalDatetime = Annotated[datetime, AfterValidator(_to_local_naive)]


class AntimicrobialEvaluationRequest(BaseModel):
    """Conformity of one running antimicrobial, judged in a review"""

    idDrug: int
    conforming: bool
    notes: str | None = None
    # why the drug is given (AntimicrobialTreatmentTypeEnum) and the infections
    # it is given for (InfectionFocusEnum, one or more; none is required for a
    # prophylaxis)
    treatmentType: int | None = None
    infectionFoci: list[int] = []
    # intervention reasons (flagged for infection control): required for a
    # non-conformity; a conforming evaluation has them only with
    # createIntervention, for the intervention alone
    interventionReasons: list[int] = []
    # the drug recommended instead, for reasons related to another drug
    substituteDrug: int | None = None
    # record an intervention on the drug with those reasons: optional, for a
    # non-conformity or a conforming evaluation
    createIntervention: bool = False
    # the evaluation applies from this date, between the course start and now;
    # empty means from the review
    validFrom: LocalDatetime | None = None
    # the evaluation holds until this date
    validUntil: LocalDatetime
    # optional reasons that send the patient back to pending (pending types)
    triggers: list[int] = []
    # the exam trigger rules turned on (their ids; a rule deleted meanwhile is
    # left out)
    examTriggers: list[str] = []


class InfectionControlClinicalNoteRequest(BaseModel):
    """The clinical note a review writes in the patient's record"""

    # an active clinical note type (tipoevolucao); none only when the schema
    # has no active type
    idClinicalNoteType: str | None = None
    text: str


class InfectionControlReviewRequest(BaseModel):
    """A review of the patient: drugs evaluated, the next review date and,
    optionally, a clinical note"""

    admissionNumber: int
    notes: str | None = None
    nextReviewDate: LocalDatetime | None = None
    evaluations: list[AntimicrobialEvaluationRequest] = []
    clinicalNote: InfectionControlClinicalNoteRequest | None = None


class AntimicrobialCriterionRequest(BaseModel):
    """One running antimicrobial the worklist asks for: any of these drugs or
    substances, on a treatment day between these (D1 is the first 24 hours, as
    in the timeline). Every part is optional; an empty one asks for nothing"""

    idDrug: list[int] = []
    idSubstance: list[int] = []
    treatmentDayFrom: int | None = Field(default=None, ge=1)
    treatmentDayTo: int | None = Field(default=None, ge=1)


class WorklistOrderRequest(BaseModel):
    """One key of the worklist order: "status" (the open ones longest in their
    status first, then the closed ones latest closed first), "globalScore"
    (the highest global score of the latest prescription-day first, none
    last) or "awareScore" (the highest AWaRe score of the antimicrobials
    still prescribed first, none last). "asc" reverses it: the lowest score
    first (none still last), or the open ones shortest in their status first
    and the closed ones earliest closed first"""

    by: Literal["status", "globalScore", "awareScore"]
    direction: Literal["desc", "asc"] = "desc"


# the worklist order without one asked for: the heaviest antimicrobials first,
# then the longest in their status
DEFAULT_WORKLIST_ORDER = [
    WorklistOrderRequest(by="awareScore"),
    WorklistOrderRequest(by="status"),
]


def _unique_order_keys(order: list[WorklistOrderRequest]):
    """Refuses an order with the same key twice"""
    keys = [item.by for item in order]
    if len(keys) != len(set(keys)):
        # a custom error: a ValueError would put the exception itself in the
        # error's context, which the 400 answer can't serialize
        raise PydanticCustomError("unique_order_keys", "each order key at most once")
    return order


class InfectionControlListRequest(BaseModel):
    """Followed admissions, filtered by status and by the worklist filters"""

    status: list[int] = []
    # department of the latest prescription of the admission
    idDepartment: list[int] = []
    # segment of the latest prescription of the admission
    idSegment: list[int] = []
    # admissions with an open pending reason of any of these types
    pendingTypes: list[int] = []
    admissionNumbers: list[int] = []
    # admissions whose scheduled review date has passed
    overdueReview: bool = False
    # the filters below read what the rule last saw running (indicadores)
    # admissions meeting any criterion, or every one with
    # antimicrobialsMatchAll, each by a running course of its own (e.g.
    # amoxicillin on D1 and vancomycin on D2)
    antimicrobials: list[AntimicrobialCriterionRequest] = Field(
        default=[], max_length=10
    )
    antimicrobialsMatchAll: bool = False
    # admissions running an antimicrobial of any of these AWaRe levels
    awareLevels: list[int] = []
    # admissions with an evaluation in force judged non conforming
    nonConforming: bool = False
    # admissions with an antimicrobial still prescribed, whichever it is, that
    # needs review: leaves out the ones only within the gap tolerance after
    # their last order ended
    activeCourse: bool = False
    # also the admissions running only antimicrobials that need no review (the
    # schema's review exceptions): hidden unless asked, or asked by number
    includeNotRequired: bool = False
    # closed admissions are listed only within this many days of closing,
    # unless asked by admission number: they grow without end
    closedDays: int = Field(default=30, ge=1, le=365)
    # the order of the list, before the limit cuts it, by its first key, then
    # its second on a tie and so on (the open ones always before the closed
    # ones, whatever the keys): see WorklistOrderRequest. At most one of each
    # key. Without it, orderBy and orderDirection below, then
    # DEFAULT_WORKLIST_ORDER
    order: Annotated[list[WorklistOrderRequest], AfterValidator(_unique_order_keys)] = (
        Field(default=[], max_length=3)
    )
    # one key alone, as the worklist asked before order (a frontend not yet
    # updated): read only without order; orderDirection alone reverses
    # "status"
    orderBy: Literal["status", "globalScore", "awareScore"] | None = None
    orderDirection: Literal["desc", "asc"] | None = None
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0)

    def worklist_order(self) -> list[WorklistOrderRequest]:
        """The order asked for: order, or the one key of orderBy and
        orderDirection, or DEFAULT_WORKLIST_ORDER"""
        if self.order:
            return self.order
        if self.orderBy or self.orderDirection:
            return [
                WorklistOrderRequest(
                    by=self.orderBy or "status",
                    direction=self.orderDirection or "desc",
                )
            ]
        return DEFAULT_WORKLIST_ORDER


class InfectionControlStatusListRequest(BaseModel):
    """The admissions the worklist shows, to refresh their status (one
    reviewed in another tab): no filter, no order, at most the worklist's
    limit"""

    admissionNumbers: list[int] = Field(default=[], max_length=500)


class InfectionControlBackfillRequest(BaseModel):
    """One batch of the backfill, resumed after the last admission processed"""

    after: int = 0
    limit: int = Field(default=50, ge=1, le=200)


class ExamTriggersListRequest(BaseModel):
    """The rules and the exams; with an admission, its patient's current
    result of each exam too"""

    admissionNumber: int | None = None


class ExamTriggersSaveRequest(BaseModel):
    """The schema's exam trigger rules, replacing those kept (a new rule has
    no id; a kept one sends its own)"""

    rules: list[ExamTriggerRuleInput] = Field(max_length=50)


class ReviewExceptionsSaveRequest(BaseModel):
    """The antimicrobials whose courses need no review, replacing those kept:
    substances (sctid) and drugs (fkmedicamento)"""

    substances: list[int] = Field(default=[], max_length=MAX_REVIEW_EXCEPTIONS)
    drugs: list[int] = Field(default=[], max_length=MAX_REVIEW_EXCEPTIONS)


class TimelineExamsSaveRequest(BaseModel):
    """The exams the antimicrobial timeline opens with, in order, replacing
    those kept: references (segmentoexame.tpexame_ref); or, with `default`,
    back to following the NoHarm default (exams ignored)"""

    exams: Annotated[list[str], AfterValidator(normalize_exam_refs)] = Field(
        default=[], max_length=MAX_TIMELINE_EXAMS
    )
    default: bool = False


class TriggerDefaultsSaveRequest(BaseModel):
    """Whether each fixed trigger starts on in a new drug evaluation,
    replacing what was kept"""

    expired: StrictBool
    posologyChanged: StrictBool
    cultureResult: StrictBool
