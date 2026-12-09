import re
from datetime import date, datetime, timedelta

from sqlalchemy import BigInteger, Integer, and_, cast, desc, func, or_, text
from sqlalchemy.dialects import postgresql

from exception.validation_error import ValidationError
from models.appendix import Department
from models.enums import PatientConciliationStatusEnum, PrescriptionReviewTypeEnum
from models.infection_control import InfectionControlAdmission
from models.main import db
from models.prescription import Patient, Prescription
from models.requests.prioritization_request import PrioritizationRequest
from models.segment import Segment
from utils import status

ICD_GROUPS = {
    "ONCO": [f"C{i:02}" for i in range(98)] + [f"D{i}" for i in range(37, 49)],
    "CARDIOVASCULAR": ["I10%", "I11%", "I20%", "I50%", "J81%"],
    "CEREBROVASCULAR": ["I63%", "I64%", "I65%", "I66%", "I67%", "I69%", "G45%", "G46%"],
    "PULMONAR": ["J40%", "J41%", "J42%", "J43%", "J44%", "J45%", "J46%"],
    "TUBERCULOSE": ["A15%", "A16%", "A17%", "A18%", "A19%"],
    "DIABETES": ["E10%", "E11%", "E12%", "E13%", "E14%"],
}


def _icd_filter(column, codes):
    """Build a SQLAlchemy filter for a list of ICD codes.

    Codes containing '%' are matched with ILIKE (wildcard);
    all other codes are matched with IN (exact match).
    """
    exact = [c for c in codes if "%" not in c]
    wildcards = [c for c in codes if "%" in c]
    conditions = []
    if exact:
        conditions.append(column.in_(exact))
    for wc in wildcards:
        conditions.append(column.ilike(wc))
    return or_(*conditions)


def _build_base_query(request: PrioritizationRequest, infection_control: bool = False):
    """Build the filtered query without SELECT columns, ORDER BY, or LIMIT.

    Returns a base SQLAlchemy query on the Prescription/Patient/Department/Segment
    join with all WHERE filters applied. Callers add their own column projection,
    ordering, and limiting on top via with_entities() / order_by() / limit().

    With ``infection_control`` the infection control record of the admission
    (ci_atendimento, by its primary key) is outer joined and the
    ``infection_control_status`` filter applies; without it that filter is
    ignored (a schema without the feature may not have the table).
    """
    q = (
        db.session.query(Prescription)
        .outerjoin(Patient, Patient.admissionNumber == Prescription.admissionNumber)
        .outerjoin(
            Department,
            and_(
                Department.id == Prescription.idDepartment,
                Department.idHospital == Prescription.idHospital,
            ),
        )
        .outerjoin(Segment, Prescription.idSegment == Segment.id)
    )

    currentDepartment = request.currentDepartment and (len(request.idDept) > 0)

    if request.idSegment is not None:
        q = q.filter(Prescription.idSegment == request.idSegment)

    if len(request.idSegmentList) > 0:
        # refactor
        segments = []
        for s in request.idSegmentList:
            if s is not None and s != "null":
                segments.append(s)

        if len(segments) > 0:
            q = q.filter(Prescription.idSegment.in_(segments))
    else:
        q = q.filter(Prescription.idSegment != None)

    if len(request.idDept) > 0:
        idDept = list(map(int, request.idDept))
        if currentDepartment or request.concilia:
            q = q.filter(Prescription.idDepartment.in_(idDept))
        else:
            q = q.filter(postgresql.array(idDept).overlap(Prescription.aggDeps))

    if len(request.idDrug) > 0:
        idDrug = list(map(int, request.idDrug))
        if request.allDrugs:
            q = q.filter(
                cast(idDrug, postgresql.ARRAY(BigInteger)).contained_by(
                    Prescription.aggDrugs
                )
            )
        else:
            q = q.filter(
                cast(idDrug, postgresql.ARRAY(BigInteger)).overlap(
                    Prescription.aggDrugs
                )
            )

    if request.pending:
        q = q.filter(Prescription.status == "0")

    if request.patientStatus == "DISCHARGED":
        q = q.filter(Patient.dischargeDate != None)

    if request.patientStatus == "ACTIVE":
        q = q.filter(Patient.dischargeDate == None)

    if request.agg and request.patientReviewType is not None:
        if int(request.patientReviewType) == PrescriptionReviewTypeEnum.PENDING.value:
            q = q.filter(
                Prescription.reviewType == PrescriptionReviewTypeEnum.PENDING.value
            )

        if int(request.patientReviewType) == PrescriptionReviewTypeEnum.REVIEWED.value:
            q = q.filter(
                Prescription.reviewType == PrescriptionReviewTypeEnum.REVIEWED.value
            )

    if infection_control:
        q = q.outerjoin(
            InfectionControlAdmission,
            InfectionControlAdmission.admission_number == Prescription.admissionNumber,
        )

        if request.infection_control_status:
            statuses = [s for s in request.infection_control_status if s != 0]
            conditions = []
            if statuses:
                conditions.append(InfectionControlAdmission.status.in_(statuses))
            if 0 in request.infection_control_status:
                # not followed: no record
                conditions.append(InfectionControlAdmission.admission_number == None)
            q = q.filter(or_(*conditions))

    if request.agg:
        q = q.filter(Prescription.agg == True)

        # only cpoe segments must hide prescriptions dated after discharge
        q = q.filter(
            or_(
                func.coalesce(Segment.cpoe, False) == False,
                Prescription.date
                <= func.coalesce(Patient.dischargeDate, Prescription.date),
            )
        )
    else:
        q = q.filter(or_(Prescription.agg == None, Prescription.agg == False))

        if not request.concilia:
            q = q.filter(Segment.cpoe == False)

    if request.concilia:
        q = q.filter(Prescription.concilia != None)
    else:
        q = q.filter(Prescription.concilia == None)

    if request.insurance is not None and len(request.insurance.strip()) > 0:
        q = q.filter(Prescription.insurance.ilike("%" + str(request.insurance) + "%"))

    if len(request.indicators) > 0:
        ind_filters = []
        for i in request.indicators:
            interactions = ["it", "dt", "dm", "iy", "sl", "rx"]
            if i in interactions:
                ind_filters.append(
                    Prescription.features["alertStats"]["interactions"][i].as_integer()
                    > 0
                )
            else:
                ind_filters.append(
                    Prescription.features["alertStats"][i].as_integer() > 0
                )

        q = q.filter(or_(*ind_filters))

    if len(request.drugAttributes) > 0:
        attr_filters = []
        for a in request.drugAttributes:
            attr_filters.append(
                Prescription.features["drugAttributes"][a].as_integer() > 0
            )

        q = q.filter(or_(*attr_filters))

    if len(request.frequencies) > 0:
        q = q.filter(
            cast(Prescription.features["frequencies"], db.String).op("~*")(
                "|".join(map(re.escape, request.frequencies))
            )
        )

    if len(request.substances) > 0:
        q = q.filter(
            or_(
                *[
                    cast(Prescription.features["substanceIDs"], postgresql.JSONB).op(
                        "@>"
                    )(func.cast(func.json_build_array(s), postgresql.JSONB))
                    for s in request.substances
                ]
            )
        )

    if len(request.substanceClasses) > 0:
        q = q.filter(
            or_(
                *[
                    cast(
                        Prescription.features["substanceClassIDs"], postgresql.JSONB
                    ).op("@>")(func.cast(func.json_build_array(s), postgresql.JSONB))
                    for s in request.substanceClasses
                ]
            )
        )

    if len(request.idPatient) > 0:
        patient_ids = []
        for i in request.idPatient:
            try:
                patient_ids.append(int(i))
            except (ValueError, TypeError):
                pass
        if patient_ids:
            q = q.filter(Prescription.idPatient.in_(patient_ids))
        else:
            q = q.filter(Prescription.idPatient == None)

    if request.id_patient_by_name_list and len(request.id_patient_by_name_list) > 0:
        try:
            q = q.filter(
                Prescription.idPatient.in_(
                    [int(i) for i in request.id_patient_by_name_list]
                )
            )
        except ValueError:
            pass

    if request.id_icd_list and len(request.id_icd_list) > 0:
        q = q.filter(_icd_filter(Patient.id_icd, request.id_icd_list))

    if request.id_icd_group_list and len(request.id_icd_group_list) > 0:
        query_icds = []
        for group in request.id_icd_group_list:
            icds = ICD_GROUPS.get(group, None)

            if icds:
                query_icds += icds

        if query_icds:
            q = q.filter(_icd_filter(Patient.id_icd, query_icds))

    if len(request.intervals) > 0:
        q = q.filter(
            cast(Prescription.features["intervals"], db.String).op("~*")(
                "|".join(map(re.escape, request.intervals))
            )
        )

    if len(request.first_administration_hour) > 0:
        q = q.filter(
            cast(Prescription.features["intervals"][0], db.String).op("~*")(
                "|".join(map(re.escape, request.first_administration_hour))
            )
        )

    if request.diff is not None:
        if request.diff:
            q = q.filter(Prescription.features["diff"].astext.cast(Integer) > 0)
        else:
            q = q.filter(Prescription.features["diff"].astext.cast(Integer) == 0)

    if request.alert_level is not None:
        q = q.filter(Prescription.features["alertLevel"].astext == request.alert_level)

    if request.has_conciliation is not None:
        if request.has_conciliation:
            q = q.filter(
                Patient.st_conciliation == PatientConciliationStatusEnum.CREATED.value
            )
        else:
            q = q.filter(
                Patient.st_conciliation == PatientConciliationStatusEnum.PENDING.value
            )

    if request.has_clinical_notes is not None:
        if request.has_clinical_notes:
            q = q.filter(Prescription.notes != None)
        else:
            q = q.filter(Prescription.notes == None)

    if request.pending_interventions is not None:
        if request.pending_interventions:
            q = q.filter(
                Prescription.features["interventions"].astext.cast(Integer) > 0
            )
        else:
            q = q.filter(
                Prescription.features["interventions"].astext.cast(Integer) == 0
            )

    if request.global_score_min is not None:
        q = q.filter(
            (Prescription.features["globalScore"].astext.cast(Integer))
            >= request.global_score_min
        )

    if request.global_score_max is not None:
        q = q.filter(
            (Prescription.features["globalScore"].astext.cast(Integer))
            <= request.global_score_max
        )

    if request.age_min is not None:
        q = q.filter(
            Patient.birthdate
            <= (date.today() - timedelta(days=365 * int(request.age_min)))
        )

    if request.age_max is not None:
        q = q.filter(
            Patient.birthdate
            >= (date.today() - timedelta(days=365 * int(request.age_max)))
        )

    if request.prescriber is not None:
        q = q.filter(Prescription.prescriber.ilike(f"%{request.prescriber}%"))

    if request.tags:
        q = q.filter(
            cast(request.tags, postgresql.ARRAY(db.String)).overlap(Patient.tags)
        )

    if request.protocols:
        q = q.filter(
            or_(
                *[
                    cast(Prescription.features["protocolAlerts"], postgresql.JSONB).op(
                        "@>"
                    )(func.cast(func.json_build_array(p), postgresql.JSONB))
                    for p in request.protocols
                ]
            )
        )

    if request.city is not None and len(request.city.strip()) > 0:
        q = q.filter(Patient.city.ilike(f"%{request.city}%"))

    if request.medical_record is not None:
        q = q.filter(Prescription.record == request.medical_record)

    if request.medical_record_list and len(request.medical_record_list) > 0:
        q = q.filter(Prescription.record.in_(request.medical_record_list))

    if request.bed_list and len(request.bed_list) > 0:
        bed_filters = []
        for b in request.bed_list:
            if b and b.strip():
                bed_filters.append(Prescription.bed.ilike(f"%{b.strip()}%"))
        if bed_filters:
            q = q.filter(or_(*bed_filters))

    if request.specialty_list and len(request.specialty_list) > 0:
        specialty_filters = []
        for s in request.specialty_list:
            if s and s.strip():
                specialty_filters.append(Prescription.specialty.ilike(f"%{s.strip()}%"))
        if specialty_filters:
            q = q.filter(or_(*specialty_filters))

    if (
        request.responsible_physician_list
        and len(request.responsible_physician_list) > 0
    ):
        physician_filters = []
        for p in request.responsible_physician_list:
            if p and p.strip():
                physician_filters.append(
                    Patient.responsiblePhysician.ilike(f"%{p.strip()}%")
                )
        if physician_filters:
            q = q.filter(or_(*physician_filters))

    if request.endDate is None:
        endDate = request.startDate
    else:
        endDate = request.endDate

    start = datetime.combine(request.startDate, datetime.min.time())
    end = datetime.combine(endDate, datetime.min.time()) + timedelta(
        hours=23, minutes=59
    )
    days_between = (end - start).days
    max_days = 120

    if days_between > max_days:
        raise ValidationError(
            "O intervalo de datas não pode ser maior que 120 dias",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    q = q.filter(Prescription.date >= start)
    q = q.filter(Prescription.date <= end)

    return q


def sample_prescription_ids(request: PrioritizationRequest, limit: int) -> list[int]:
    """Ids of the most recent prescriptions matching the request filters"""

    results = (
        _build_base_query(request)
        .with_entities(Prescription.id)
        .order_by(desc(Prescription.date))
        .limit(limit)
        .all()
    )

    return [r[0] for r in results]


def get_prioritization_list(
    request: PrioritizationRequest,
    run_count: bool = True,
    infection_control: bool = False,
):
    """List prescriptions for prioritization with an optional total count.

    Returns a tuple (results, total_records) where results is capped at 500 rows
    ordered by globalScore descending. total_records is len(results) when run_count=False.

    With ``infection_control`` each row also brings the infection control
    status of its admission (``infectionControlStatus``, ci_atendimento by its
    primary key; None when the admission is not followed) and the
    ``infection_control_status`` filter applies. Only ask for it in a schema
    with the feature: a schema without it may not have the table.
    """
    base_q = _build_base_query(request, infection_control=infection_control)

    # SET LOCAL lasts until the request transaction ends; keeps this query below
    # the 30s API Gateway limit and stops abandoned queries from loading the db
    db.session.execute(text("SET LOCAL statement_timeout = '25s'"))

    entities = [
        Prescription,
        Patient,
        Department.name.label("department"),
        (Prescription.features["globalScore"].astext.cast(Integer)).label(
            "globalScore"
        ),
        # the service truncates to 300 chars; fetch 301 to detect overflow
        func.left(Patient.observation, 301).label("observation"),
    ]
    if infection_control:
        entities.append(
            InfectionControlAdmission.status.label("infectionControlStatus")
        )

    results = (
        base_q.with_entities(*entities).order_by(desc("globalScore")).limit(500).all()
    )

    total_records = (
        base_q.with_entities(func.count(Prescription.id)).scalar()
        if run_count
        else len(results)
    )

    return results, total_records
