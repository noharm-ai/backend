"""Service: prescription related operations"""

from datetime import date, datetime

from sqlalchemy import and_, desc, func, literal, nullsfirst, select, text, union_all

from decorators.has_permission_decorator import Permission, has_permission
from exception.validation_error import ValidationError
from models.appendix import Department, SchemaConfig
from models.enums import (
    FeatureEnum,
    PatientAuditTypeEnum,
    PrescriptionAuditTypeEnum,
)
from models.main import User, db
from models.prescription import (
    Patient,
    PatientAudit,
    Prescription,
    PrescriptionAudit,
)
from models.regulation import RegSolicitation
from repository import (
    prescription_presence_repository,
    prescription_view_repository,
    user_activity_repository,
)
from services import (
    data_authorization_service,
    feature_service,
    memory_service,
    patient_service,
    segment_service,
    user_service,
)
from utils import dateutils, status


@has_permission(
    Permission.READ_PRESCRIPTION,
    Permission.READ_DISCHARGE_SUMMARY,
    Permission.READ_REGULATION,
)
def search(search_key: int, user_permissions: list[Permission]):
    """fast search prescriptions, conciliations and regulations"""
    if search_key is None:
        raise ValidationError(
            "Parâmetro inválido",
            "errors.invalidParam",
            status.HTTP_400_BAD_REQUEST,
        )

    result_list = []

    if (
        Permission.READ_PRESCRIPTION in user_permissions
        or Permission.READ_DISCHARGE_SUMMARY in user_permissions
    ):
        candidate_ids = _search_candidate_ids(search_key=search_key)

        q_presc_admission = (
            db.session.query(
                Prescription,
                Patient.birthdate.label("birthdate"),
                Patient.gender.label("gender"),
                Department.name.label("department"),
                Patient.admissionDate.label("admission_date"),
                func.row_number()
                .over(order_by=desc(Prescription.date))
                .label("priority"),
            )
            # the prescription with that id, or the admission's newest in-effect
            # aggregated ones: each arm is looked up apart (see _search_candidate_ids)
            .join(
                candidate_ids,
                candidate_ids.c.id == Prescription.id,
            )
            .outerjoin(Patient, Patient.admissionNumber == Prescription.admissionNumber)
            .outerjoin(
                Department,
                and_(
                    Department.id == Prescription.idDepartment,
                    Department.idHospital == Prescription.idHospital,
                ),
            )
            .order_by(desc(Prescription.date))
            .limit(5)
        )

        q_concilia = (
            db.session.query(
                Prescription,
                Patient.birthdate.label("birthdate"),
                Patient.gender.label("gender"),
                Department.name.label("department"),
                Patient.admissionDate.label("admission_date"),
                literal(1).label("priority"),
            )
            .outerjoin(Patient, Patient.admissionNumber == Prescription.admissionNumber)
            .outerjoin(
                Department,
                and_(
                    Department.id == Prescription.idDepartment,
                    Department.idHospital == Prescription.idHospital,
                ),
            )
            .filter(
                and_(
                    Prescription.admissionNumber == search_key,
                    Prescription.concilia != None,
                ),
            )
            .order_by(desc(Prescription.date))
            .limit(1)
        )

        results = (
            q_presc_admission.union_all(q_concilia)
            .order_by("priority", nullsfirst(Prescription.concilia))
            .all()
        )

        for p in results:
            result_list.append(
                {
                    "idPrescription": str(p[0].id),
                    "admissionNumber": p[0].admissionNumber,
                    "date": p[0].date.isoformat() if p[0].date else None,
                    "status": p[0].status,
                    "agg": p[0].agg,
                    "concilia": p[0].concilia,
                    "birthdate": p[1].isoformat() if p[1] else None,
                    "gender": p[2],
                    "department": p[3],
                    "admissionDate": p[4].isoformat() if p[4] else None,
                    "type": "prescription",
                }
            )

    if Permission.READ_REGULATION in user_permissions and feature_service.has_feature(
        FeatureEnum.REGULATION
    ):
        reg_solicitations = (
            db.session.query(RegSolicitation, Department)
            .outerjoin(Department, RegSolicitation.id_department == Department.id)
            .filter(RegSolicitation.id == search_key)
            .order_by(desc(RegSolicitation.date))
            .all()
        )

        for item in reg_solicitations:
            solicitation: RegSolicitation = item.RegSolicitation
            department: Department = item.Department

            result_list.append(
                {
                    "idPrescription": None,
                    "admissionNumber": solicitation.admission_number,
                    "date": (
                        solicitation.date.isoformat() if solicitation.date else None
                    ),
                    "status": solicitation.stage,
                    "agg": False,
                    "concilia": False,
                    "birthdate": None,
                    "gender": None,
                    "department": department.name if department else None,
                    "admissionDate": None,
                    "type": "regulation",
                    "idRegSolicitation": solicitation.id,
                }
            )

    return result_list


def _search_candidate_ids(search_key: int):
    """Ids the fast search may list: the prescription with that id, and the
    admission's 5 newest aggregated prescriptions already in effect.

    Each arm is its own index lookup (the primary key, the admission index).
    Written as one OR, no index serves both, and the planner walks the date
    index backwards filtering row by row until it finds 5 matches: seconds on
    a long admission. The admission arm leaves out the id of the first arm, so
    a prescription matching both (its id is its own admission number) comes
    once; the caller still orders by date and keeps 5."""
    by_id = select(Prescription.id).where(Prescription.id == search_key)

    by_admission = (
        select(Prescription.id)
        .where(Prescription.admissionNumber == search_key)
        .where(func.date(Prescription.date) <= date.today())
        .where(Prescription.agg == True)
        .where(Prescription.id != search_key)
        .order_by(desc(Prescription.date))
        .limit(5)
    )

    return union_all(by_id, by_admission).subquery("search_candidate")


@has_permission(Permission.READ_PRESCRIPTION)
def start_evaluation(
    id_prescription, user_context: User, user_permissions: list[Permission]
):
    """Return every user currently viewing id_prescription. Also records a
    heartbeat for the caller if they have write access to the prescription"""
    p = (
        db.session.query(Prescription)
        .filter(Prescription.id == id_prescription)
        .first()
    )
    if p is None:
        raise ValidationError(
            "Prescrição inexistente",
            "errors.invalidRegister",
            status.HTTP_400_BAD_REQUEST,
        )

    if Permission.WRITE_PRESCRIPTION in user_permissions:
        current_user = db.session.query(User).filter(User.id == user_context.id).first()
        prescription_presence_repository.record_heartbeat(
            schema=user_context.schema,
            id_prescription=id_prescription,
            user_id=user_context.id,
            user_name=current_user.name,
        )

    viewers = prescription_presence_repository.get_active_viewers(
        schema=user_context.schema, id_prescription=id_prescription
    )

    return [
        {
            "userId": int(v["userId"]),
            "userName": v.get("userName"),
            "startDate": v.get("startDate"),
        }
        for v in viewers
    ]


@has_permission(Permission.READ_PRESCRIPTION)
def get_prescriptions_status(id_prescription_list: list):
    if not id_prescription_list:
        return []

    results = (
        db.session.query(Prescription.id, Prescription.status, Prescription.reviewType)
        .filter(Prescription.id.in_(id_prescription_list))
        .all()
    )

    return [
        {
            "idPrescription": str(r.id),
            "status": r.status,
            "reviewType": r.reviewType,
        }
        for r in results
    ]


def is_being_evaluated(features):
    """Deprecated: using dynamodb to track evaluation data."""
    # TODO: remove
    max_evaluation_minutes = 5

    if (
        features != None
        and "evaluation" in features
        and "startDate" in features["evaluation"]
    ):
        evaluation_date = features["evaluation"]["startDate"]
        current_evaluation_minutes = (
            datetime.today() - datetime.fromisoformat(evaluation_date)
        ).total_seconds() / 60

        return current_evaluation_minutes <= max_evaluation_minutes

    return False


@has_permission(Permission.WRITE_PRESCRIPTION, Permission.WRITE_DRUG_SCORE)
def recalculate_prescription(id_prescription: int, user_context: User):
    p = (
        db.session.query(Prescription)
        .filter(Prescription.id == id_prescription)
        .first()
    )

    if p is None:
        raise ValidationError(
            "Prescrição inexistente.",
            "errors.invalidRegister",
            status.HTTP_400_BAD_REQUEST,
        )

    _update_patient_weight(
        admission_number=p.admissionNumber, user_context=user_context
    )

    is_cpoe = segment_service.is_cpoe(id_segment=p.idSegment)

    if p.agg:
        if is_cpoe:
            is_pmc = memory_service.has_feature_nouser(FeatureEnum.PRIMARY_CARE.value)
            prescription_results = (
                prescription_view_repository.get_query_prescriptions_by_agg(
                    agg_prescription=p,
                    is_cpoe=is_cpoe,
                    only_id=True,
                    is_pmc=is_pmc,
                    ignore_segments=segment_service.get_ignored_segments(
                        is_cpoe_flag=is_cpoe
                    ),
                ).all()
            )

            prescription_ids = []
            for item in prescription_results:
                prescription_ids.append(item.id)

            db.session.query(Prescription).filter(
                Prescription.id.in_(prescription_ids)
            ).filter(Prescription.idSegment == None).update(
                {
                    "idHospital": p.idHospital,
                    "idDepartment": p.idDepartment,
                    "idSegment": p.idSegment,
                },
                synchronize_session="fetch",
            )

            db.session.flush()

            # first update idoutlier to force recalculation
            updt_stmt = text(
                f"""UPDATE {user_context.schema}.presmed
                    SET
                        idoutlier = 99999
                    WHERE
                        fkprescricao = ANY(:prescriptionIds)
                """
            )
            db.session.execute(updt_stmt, {"prescriptionIds": prescription_ids})

            query = text(
                f"""INSERT INTO {user_context.schema}.presmed
                    SELECT
                        pm.*
                    FROM
                        {user_context.schema}.presmed pm
                    WHERE
                        fkprescricao = ANY(:prescriptionIds)
                """
            )
            db.session.execute(query, {"prescriptionIds": prescription_ids})
        else:
            subquery = f"""
                SELECT
                    fkprescricao
                FROM
                    {user_context.schema}.prescricao p
                WHERE
                    p.nratendimento = :admissionNumber
                    AND p.idsegmento IS NOT NULL
                    AND (
                        p.dtprescricao::date = date(:prescDate)
                        OR p.dtvigencia::date = date(:prescDate)
                    )
            """

            # first update idoutlier to force recalculation
            updt_stmt = text(
                f"""
                    UPDATE {user_context.schema}.presmed
                    SET
                        idoutlier = 99999
                    WHERE
                        fkprescricao IN ({subquery})
                """
            )
            db.session.execute(
                updt_stmt, {"admissionNumber": p.admissionNumber, "prescDate": p.date}
            )

            query = text(
                f"""
                    INSERT INTO {user_context.schema}.presmed
                    SELECT
                        pm.*
                    FROM
                        {user_context.schema}.presmed pm
                    WHERE
                        fkprescricao IN ({subquery})
                """
            )
            db.session.execute(
                query, {"admissionNumber": p.admissionNumber, "prescDate": p.date}
            )
    else:
        query = text(
            f"""
                INSERT INTO {user_context.schema}.prescricao
                SELECT
                    p.*
                FROM
                    {user_context.schema}.prescricao p
                WHERE
                    fkprescricao = :idPrescription
            """
        )
        db.session.execute(query, {"idPrescription": p.id})

        # first update idoutlier to force recalculation
        updt_stmt = text(
            f"""
                UPDATE {user_context.schema}.presmed
                SET
                    idoutlier = 99999
                WHERE
                    fkprescricao = :idPrescription
            """
        )
        db.session.execute(updt_stmt, {"idPrescription": p.id})

        query = text(
            f"""
                INSERT INTO {user_context.schema}.presmed
                SELECT
                    pm.*
                FROM
                    {user_context.schema}.presmed pm
                WHERE
                    fkprescricao = :idPrescription
            """
        )
        db.session.execute(query, {"idPrescription": p.id})


@has_permission(Permission.WRITE_PRESCRIPTION)
def update_prescription_data(
    id_prescription: int,
    data: dict,
    user_context: User,
    user_permissions: list[Permission],
):
    """Update prescription data"""

    p = (
        db.session.query(Prescription)
        .filter(Prescription.id == id_prescription)
        .first()
    )
    if p is None:
        raise ValidationError(
            "Prescrição inexistente.",
            "errors.invalidRegister",
            status.HTTP_400_BAD_REQUEST,
        )

    if not data_authorization_service.has_segment_authorization(
        id_segment=p.idSegment, user=user_context
    ):
        raise ValidationError(
            "Usuário não autorizado neste segmento",
            "errors.invalidRegister",
            status.HTTP_401_UNAUTHORIZED,
        )

    if "notes" in data.keys():
        p.notes = data.get("notes", None)
        p.id_clinical_notes_type = data.get("notesType", None)
        p.notes_at = datetime.today()

        if data.get("notes", None):
            user_activity_repository.increment_evolutions(user_context.id)

        has_integration_event = (
            db.session.query(PrescriptionAudit)
            .filter(
                PrescriptionAudit.idPrescription == id_prescription,
                PrescriptionAudit.auditType
                == PrescriptionAuditTypeEnum.INTEGRATION_CLINICAL_NOTES.value,
            )
            .first()
        )

        if has_integration_event:
            raise ValidationError(
                "Esta evolução não pode ser alterada, pois já foi integrada.",
                "errors.businessRules",
                status.HTTP_400_BAD_REQUEST,
            )

        user_service.validate_return_integration(
            user_context=user_context, user_permissions=user_permissions
        )

        audit = PrescriptionAudit()
        audit.auditType = PrescriptionAuditTypeEnum.UPSERT_CLINICAL_NOTES.value
        audit.admissionNumber = p.admissionNumber
        audit.idPrescription = p.id
        audit.prescriptionDate = p.date
        audit.idDepartment = p.idDepartment
        audit.idSegment = p.idSegment
        audit.totalItens = 0
        audit.agg = p.agg
        audit.concilia = p.concilia
        audit.bed = p.bed
        audit.extra = {
            "text": data.get("notes", None),
            "clinicalNotesType": p.id_clinical_notes_type,
        }
        audit.createdAt = datetime.today()
        audit.createdBy = user_context.id
        db.session.add(audit)

    if "concilia" in data.keys():
        concilia = data.get("concilia", "s")
        p.concilia = str(concilia)[:1]

    p.user = user_context.id

    return p


def _update_patient_weight(admission_number: int, user_context: User):
    patient = (
        db.session.query(Patient)
        .filter(Patient.admissionNumber == admission_number)
        .first()
    )
    if patient and not patient.weight and not patient.weightDate:
        # try to update patient weight based on previous admissions
        patient_previous_data = patient_service.get_patient_weight(patient.idPatient)
        if patient_previous_data != None:
            patient.weight = (
                patient_previous_data.weight if patient_previous_data.weight else None
            )
            patient.weightDate = (
                patient_previous_data.weightDate
                if patient_previous_data.weightDate
                else None
            )
            db.session.flush()

            audit = PatientAudit()
            audit.admissionNumber = patient.admissionNumber
            audit.auditType = PatientAuditTypeEnum.UPSERT.value
            audit.extra = {
                "weight": patient.weight,
                "weightDate": dateutils.to_iso(patient.weightDate),
                "source": "recalculate_prescription",
            }
            audit.createdAt = datetime.today()
            audit.createdBy = user_context.id
            db.session.add(audit)


@has_permission(Permission.READ_PRESCRIPTION)
def get_pep_link(id_prescription: int, user_context: User):
    """Get the link to user local PEP"""

    prescription = (
        db.session.query(Prescription)
        .filter(Prescription.id == id_prescription)
        .first()
    )
    if prescription is None:
        raise ValidationError(
            "Prescrição inexistente.",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    user = db.session.query(User).filter(User.id == user_context.id).first()
    if user is None or user.external is None:
        raise ValidationError(
            "Usuário externo não configurado.",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    schema_config = (
        db.session.query(SchemaConfig)
        .filter(SchemaConfig.schemaName == user_context.schema)
        .first()
    )

    if schema_config is None or schema_config.config.get("pepLink", None) is None:
        raise ValidationError(
            "Schema não configurado.",
            "errors.businessRules",
            status.HTTP_400_BAD_REQUEST,
        )

    link = schema_config.config.get("pepLink", None)

    link = link.replace("{USER_EXTERNAL_ID}", user.external)
    link = link.replace("{ADMISSION_NUMBER}", str(prescription.admissionNumber))
    link = link.replace("{FKHOSPITAL}", str(prescription.idHospital))

    return {"pepLink": link}
