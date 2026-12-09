from datetime import date
from typing import Optional

from pydantic import BaseModel


class PatientDayReportRequest(BaseModel):
    year: int
    id_department: Optional[list[int]] = None
    segment: Optional[list[str]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    global_score_start: Optional[int] = None
    global_score_end: Optional[int] = None
    weekdays_only: Optional[bool] = None


class PrescriptionReportRequest(BaseModel):
    year: int
    id_department: Optional[list[int]] = None
    segment: Optional[list[str]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    global_score_start: Optional[int] = None
    global_score_end: Optional[int] = None
    weekdays_only: Optional[bool] = None
    consider_empty_prescriptions: bool = False
    remove_prescription_at_discharge_date: Optional[str] = None


class EconomyReportRequest(BaseModel):
    year: int
    department: Optional[list[str]] = None
    segment: Optional[list[str]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    economy_type: Optional[list[int]] = None
    status: Optional[list[str]] = None
    responsible: Optional[list[str]] = None
    economy_value_type: Optional[str] = None


class InterventionReportRequest(BaseModel):
    year: int
    department: Optional[list[str]] = None
    segment: Optional[list[str]] = None
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    status: Optional[list[str]] = None
    responsible: Optional[list[str]] = None
    prescriber: Optional[list[str]] = None
    insurance: Optional[list[str]] = None
    reason: Optional[list[str]] = None
    # true: only the interventions registered by infection control, false: only
    # the others, null: all
    infection_control: Optional[bool] = None


class InfectionControlReportRequest(BaseModel):
    """Filters of the infection control report: a period, one day (day view), the
    admissions of a department in the period or the courses of an admission"""

    year: int
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    id_department: Optional[list[int]] = None
    segment: Optional[list[str]] = None
    substance: Optional[list[int]] = None
    aware_level: Optional[list[int]] = None
    reviewer: Optional[list[int]] = None
    # the indication of the evaluations (AntimicrobialTreatmentTypeEnum,
    # InfectionFocusEnum codes)
    treatment_type: Optional[list[int]] = None
    infection_focus: Optional[list[int]] = None
    day: Optional[date] = None
    admissions_of: Optional[int] = None
    courses_of: Optional[int] = None
