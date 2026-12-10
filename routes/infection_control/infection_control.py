"""Route: infection control"""

from flask import Blueprint, request
from pydantic import ValidationError as PydanticValidationError

from decorators.api_endpoint_decorator import api_endpoint
from exception.validation_error import ValidationError
from models.requests.infection_control_request import (
    ExamTriggersListRequest,
    ExamTriggersSaveRequest,
    InfectionControlBackfillRequest,
    InfectionControlListRequest,
    InfectionControlReviewRequest,
    InfectionControlStatusListRequest,
    ReviewExceptionsSaveRequest,
    TimelineExamsSaveRequest,
    TriggerDefaultsSaveRequest,
)
from services.infection_control import (
    infection_control_service,
    recent_cultures_service,
    review_exception_service,
    timeline_exam_service,
    trigger_default_service,
)
from utils import status

app_infection_control = Blueprint("app_infection_control", __name__)


@app_infection_control.route(
    "/infection-control/antimicrobial-timeline/<int:admission_number>", methods=["GET"]
)
@api_endpoint()
def get_timeline(admission_number: int):
    """Patient data, antimicrobial courses and follow-up of an admission"""
    return infection_control_service.get_admission_view(
        admission_number=admission_number
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>", methods=["GET"]
)
@api_endpoint()
def get_admission_state(admission_number: int):
    """Infection control follow-up of an admission"""
    return infection_control_service.get_admission_state(
        admission_number=admission_number
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>/summary", methods=["GET"]
)
@api_endpoint()
def get_admission_summary(admission_number: int):
    """Status and last review of an admission, for the screening"""
    return infection_control_service.get_admission_summary(
        admission_number=admission_number
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>/cultures", methods=["GET"]
)
@api_endpoint()
def get_recent_cultures(admission_number: int):
    """Latest culture of each exam and material of the admission's patient"""
    return recent_cultures_service.get_recent_cultures(
        admission_number=admission_number
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>/cultures/<int:id_culture>",
    methods=["GET"],
)
@api_endpoint()
def get_culture_history(admission_number: int, id_culture: int):
    """Every culture of the patient with the exam and material of one culture,
    each with its antibiogram"""
    return recent_cultures_service.get_culture_history(
        admission_number=admission_number, id_culture=id_culture
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>/follow", methods=["POST"]
)
@api_endpoint()
def follow_admission(admission_number: int):
    """Start following an admission by hand"""
    return infection_control_service.follow_admission(admission_number=admission_number)


@app_infection_control.route("/infection-control/antimicrobials", methods=["GET"])
@api_endpoint()
def search_antimicrobials():
    """Antimicrobials by name, for the substitute of a non-conformity"""
    return infection_control_service.search_antimicrobials(
        term=request.args.get("q", None)
    )


@app_infection_control.route("/infection-control/clinical-note-types", methods=["GET"])
@api_endpoint()
def list_clinical_note_types():
    """The clinical note types a review's note can be given"""
    return infection_control_service.list_clinical_note_types()


@app_infection_control.route("/infection-control/exam-triggers", methods=["GET"])
@api_endpoint()
def list_exam_triggers():
    """The schema's exam trigger rules a review can turn on, and the exams a
    rule can watch; with an admission, its patient's current result of each"""
    request_data = ExamTriggersListRequest(**request.args.to_dict(flat=True))
    return infection_control_service.list_exam_triggers(
        admission_number=request_data.admissionNumber
    )


@app_infection_control.route("/infection-control/exam-triggers", methods=["PUT"])
@api_endpoint()
def save_exam_triggers():
    """Replace the schema's exam trigger rules"""
    try:
        request_data = ExamTriggersSaveRequest(**request.get_json())
    except PydanticValidationError as e:
        # the rule's own checks raise ValueError, which the generic pydantic
        # answer can't serialize: answer with the first message
        raise ValidationError(
            f"Gatilho de exame inválido: {e.errors()[0]['msg']}",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        ) from e

    return infection_control_service.save_exam_triggers(request_data=request_data)


@app_infection_control.route("/infection-control/review-exceptions", methods=["GET"])
@api_endpoint()
def get_review_exceptions():
    """The antimicrobials whose courses need no review"""
    return review_exception_service.get_review_exceptions()


@app_infection_control.route(
    "/infection-control/review-exceptions/options", methods=["GET"]
)
@api_endpoint()
def search_review_exception_options():
    """Substances of antimicrobials and antimicrobial drugs, by name, for the
    review exceptions"""
    return review_exception_service.search_options(term=request.args.get("q", None))


@app_infection_control.route("/infection-control/review-exceptions", methods=["PUT"])
@api_endpoint()
def save_review_exceptions():
    """Replace the antimicrobials whose courses need no review"""
    return review_exception_service.save_review_exceptions(
        request_data=ReviewExceptionsSaveRequest(**request.get_json())
    )


@app_infection_control.route("/infection-control/timeline-exams", methods=["GET"])
@api_endpoint()
def get_timeline_exams():
    """The exams the antimicrobial timeline opens with"""
    return timeline_exam_service.get_timeline_exams()


@app_infection_control.route("/infection-control/timeline-exams", methods=["PUT"])
@api_endpoint()
def save_timeline_exams():
    """Replace the exams the antimicrobial timeline opens with"""
    return timeline_exam_service.save_timeline_exams(
        request_data=TimelineExamsSaveRequest(**request.get_json())
    )


@app_infection_control.route("/infection-control/trigger-defaults", methods=["GET"])
@api_endpoint()
def get_trigger_defaults():
    """Whether each fixed trigger starts on in a new drug evaluation"""
    return trigger_default_service.get_trigger_defaults()


@app_infection_control.route("/infection-control/trigger-defaults", methods=["PUT"])
@api_endpoint()
def save_trigger_defaults():
    """Replace whether each fixed trigger starts on in a new drug evaluation"""
    return trigger_default_service.save_trigger_defaults(
        request_data=TriggerDefaultsSaveRequest.model_validate(request.get_json())
    )


@app_infection_control.route("/infection-control/review", methods=["POST"])
@api_endpoint()
def save_review():
    """Record a review of the patient and its antimicrobial evaluations"""
    return infection_control_service.save_review(
        request_data=InfectionControlReviewRequest(**request.get_json())
    )


@app_infection_control.route(
    "/infection-control/admission/<int:admission_number>/interventions",
    methods=["GET"],
)
@api_endpoint()
def list_interventions(admission_number: int):
    """Interventions infection control registered for an admission"""
    return infection_control_service.list_interventions(
        admission_number=admission_number
    )


@app_infection_control.route("/infection-control/admissions", methods=["POST"])
@api_endpoint()
def list_admissions():
    """Followed admissions for the worklist"""
    return infection_control_service.list_admissions(
        request_data=InfectionControlListRequest(**request.get_json())
    )


@app_infection_control.route("/infection-control/admissions/status", methods=["POST"])
@api_endpoint()
def list_admissions_status():
    """The status of the given worklist admissions (lightweight refresh)"""
    return infection_control_service.list_admissions_status(
        request_data=InfectionControlStatusListRequest(**request.get_json())
    )


@app_infection_control.route("/infection-control/backfill", methods=["POST"])
@api_endpoint()
def backfill():
    """Follow the admissions already on antimicrobials (one batch per call)"""
    return infection_control_service.backfill(
        request_data=InfectionControlBackfillRequest(**request.get_json())
    )


@app_infection_control.route("/infection-control/backfill-summary", methods=["POST"])
@api_endpoint()
def backfill_summary():
    """Fill the report summary of the followed admissions without one (one
    batch per call)"""
    return infection_control_service.backfill_summary(
        request_data=InfectionControlBackfillRequest(**request.get_json())
    )
