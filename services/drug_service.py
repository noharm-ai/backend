import json
from datetime import datetime
from typing import List

from sqlalchemy import and_, asc, func
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import undefer

from decorators.has_permission_decorator import Permission, has_permission
from exception.validation_error import ValidationError
from models.appendix import Frequency, MeasureUnit
from models.enums import (
    DrugAttributesAuditTypeEnum,
    MemoryEnum,
    SegmentTypeEnum,
    SubstanceTagEnum,
)
from models.main import (
    Drug,
    DrugAttributes,
    DrugAttributesAudit,
    Outlier,
    PrescriptionAgg,
    Substance,
    User,
    db,
)
from models.segment import Segment
from repository import drugs_repository, outlier_repository
from services import data_authorization_service, memory_service
from utils import (
    db_utils,
    lambdautils,
    logger,
    numberutils,
    prescriptionutils,
    status,
)

# the drug summary lists the routes and intervals prescribed in these last days
DRUG_SUMMARY_RECENT_DAYS = 5
# the recent routes and intervals stop after this: the request has 30s in all,
# and the summary opens without them (see _get_recent_routes_and_intervals)
DRUG_SUMMARY_STATEMENT_TIMEOUT_MS = 10000


def _get_recent_routes_and_intervals(id_drug: int, id_segment: int) -> list:
    """The drug's recent (route, interval, idFrequency), bounded by
    DRUG_SUMMARY_STATEMENT_TIMEOUT_MS.

    On a large schema the query can take longer than the whole request has
    (30s): running out of time returns nothing, so the summary still opens
    with the map-routes memory and no intervals. The savepoint rolls back the
    cancelled statement, so the rest of the request can keep reading.
    """
    try:
        with db.session.begin_nested():
            with db_utils.statement_timeout(DRUG_SUMMARY_STATEMENT_TIMEOUT_MS):
                return drugs_repository.get_recent_routes_and_intervals(
                    id_drug=id_drug,
                    id_segment=id_segment,
                    days=DRUG_SUMMARY_RECENT_DAYS,
                )
    except OperationalError as e:
        if getattr(e.orig, "pgcode", None) != db_utils.QUERY_CANCELED:
            raise

        logger.backend_logger.warning(
            json.dumps(
                {
                    "event": "drug_summary_recent_items_timeout",
                    "id_drug": id_drug,
                    "id_segment": id_segment,
                    "timeout_ms": DRUG_SUMMARY_STATEMENT_TIMEOUT_MS,
                }
            )
        )
        return []


@has_permission(Permission.READ_PRESCRIPTION)
def get_drug_summary(
    id_drug: int,
    id_segment: int,
    complete=False,
    add_all_units=True,
    add_all_frequencies=True,
):
    drug = Drug.query.get(id_drug)

    prescribedUnits = getPreviouslyPrescribedUnits(id_drug, id_segment)
    allUnits = getUnits() if add_all_units else []

    unitResults = []
    for u in prescribedUnits:
        unitResults.append(
            {"id": u.id, "description": u.description, "amount": u.count}
        )
    for u in allUnits:
        unitResults.append({"id": u.id, "description": u.description, "amount": 0})

    prescribedFrequencies = getPreviouslyPrescribedFrequencies(id_drug, id_segment)
    allFrequencies = getFrequencies() if add_all_frequencies else []

    frequencyResults = []
    for f in prescribedFrequencies:
        frequencyResults.append(
            {"id": f.id, "description": f.description, "amount": f.count}
        )
    for f in allFrequencies:
        frequencyResults.append({"id": f.id, "description": f.description, "amount": 0})

    routeResults = []
    intervalResults = []

    remove_fields = memory_service.get_memory(
        MemoryEnum.TRANSCRIPTION_REMOVE_FIELDS.value
    )
    transcription_fields = memory_service.get_memory(
        MemoryEnum.TRANSCRIPTION_FIELDS.value
    )

    if complete:
        recent_items = _get_recent_routes_and_intervals(
            id_drug=id_drug, id_segment=id_segment
        )

        for route in dict.fromkeys(item.route for item in recent_items):
            routeResults.append({"id": route, "description": route})

        if not routeResults:
            map_routes = memory_service.get_memory(MemoryEnum.MAP_ROUTES.value)
            if map_routes and map_routes.value:
                for r in map_routes.value:
                    if isinstance(r, dict):
                        routeResults.append(
                            {"id": r.get("id"), "description": r.get("value")}
                        )

        has_intervals = True
        if remove_fields and remove_fields.value and "interval" in remove_fields.value:
            has_intervals = False

        if has_intervals:
            intervals = dict.fromkeys(
                (item.interval, item.idFrequency)
                for item in recent_items
                if item.interval is not None
            )

            for interval, id_frequency in intervals:
                intervalResults.append(
                    {
                        "id": interval,
                        "idFrequency": id_frequency,
                        "description": prescriptionutils.timeValue(interval),
                    }
                )

    return {
        "drug": {"id": int(id_drug), "name": drug.name if drug else ""},
        "units": unitResults,
        "frequencies": frequencyResults,
        "routes": routeResults,
        "intervals": intervalResults,
        "extraFields": (transcription_fields.value if transcription_fields else None)
        or [],
        "removeFields": (remove_fields.value if remove_fields else None) or [],
    }


@has_permission(Permission.READ_PRESCRIPTION)
def getPreviouslyPrescribedUnits(idDrug, idSegment):
    u = db.aliased(MeasureUnit)
    agg = db.aliased(PrescriptionAgg)

    return (
        db.session.query(
            u.id, u.description, func.sum(func.coalesce(agg.countNum, 0)).label("count")
        )
        .select_from(u)
        .outerjoin(
            agg,
            and_(
                agg.idMeasureUnit == u.id,
                agg.idDrug == idDrug,
                agg.idSegment == idSegment,
            ),
        )
        .filter(agg.idSegment == idSegment)
        .group_by(u.id, u.description, agg.idMeasureUnit)
        .order_by(asc(u.description))
        .all()
    )


@has_permission(Permission.READ_PRESCRIPTION)
def getUnits():
    return db.session.query(MeasureUnit).order_by(asc(MeasureUnit.description)).all()


@has_permission(Permission.READ_PRESCRIPTION)
def getPreviouslyPrescribedFrequencies(idDrug, idSegment):
    agg = db.aliased(PrescriptionAgg)
    f = db.aliased(Frequency)

    return (
        db.session.query(
            f.id, f.description, func.sum(func.coalesce(agg.countNum, 0)).label("count")
        )
        .select_from(f)
        .outerjoin(
            agg,
            and_(
                agg.idFrequency == f.id,
                agg.idDrug == idDrug,
                agg.idSegment == idSegment,
            ),
        )
        .filter(agg.idSegment == idSegment)
        .group_by(f.id, f.description, agg.idFrequency)
        .order_by(asc(f.description))
        .all()
    )


@has_permission(Permission.READ_PRESCRIPTION)
def getFrequencies():
    return db.session.query(Frequency).order_by(asc(Frequency.description)).all()


@has_permission(Permission.READ_PRESCRIPTION)
def get_all_frequencies():
    return (
        db.session.query(Frequency.id, Frequency.description)
        .select_from(Frequency)
        .distinct()
        .order_by(asc(Frequency.description))
        .all()
    )


@has_permission(Permission.WRITE_DRUG_ATTRIBUTES)
def drug_config_to_generate_score(
    id_drug: int,
    id_segment: int,
    division: float | str | None,
    use_weight: bool | None,
    user_context: User,
):
    """Set a drug's division range and weight usage before generating its scores (persisted by backend-private)"""

    # the screen sends the division as a string, and 0 (or nothing) for "no ranges"
    try:
        division = float(division) if division not in (None, "") else None
    except (TypeError, ValueError):
        raise ValidationError(
            "Divisor de faixas inválido",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )
    division = division if division else None
    use_weight = bool(use_weight)

    if division is not None and (division <= 0 or division == 1):
        raise ValidationError(
            "Divisor de faixas deve ser maior que zero e diferente de 1",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    if use_weight and division is None:
        raise ValidationError(
            "Divisor de faixas deve ser informado quando o peso é utilizado",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    if not data_authorization_service.has_segment_authorization(
        id_segment=id_segment, user=user_context
    ):
        raise ValidationError(
            "Usuário não autorizado neste segmento",
            "errors.businessRules",
            status.HTTP_401_UNAUTHORIZED,
        )

    if db.session.query(Drug.id).filter(Drug.id == id_drug).first() is None:
        raise ValidationError(
            "Registro inexistente", "errors.invalidRecord", status.HTTP_400_BAD_REQUEST
        )

    # backend-private creates the medatributos row when missing and recalculates the max dose
    lambdautils.invoke_backend_function(
        payload={
            "command": "lambda_scores.set_division_range",
            "schema": user_context.schema,
            "id_drug": id_drug,
            "id_segment": id_segment,
            "id_user": user_context.id,
            "division_range": division,
            "use_weight": use_weight,
            # the client generates the scores afterwards (prepare + single)
            "process_scores": False,
        },
        error_message="Ocorreu um erro ao salvar a configuração do medicamento. Consulte o administrador do sistema.",
    )


@has_permission(Permission.READ_PRESCRIPTION)
def get_attributes(id_segment, id_drug, user_permissions: List[Permission]):
    drug = Drug.query.get(id_drug)

    if drug == None:
        raise ValidationError(
            "Parâmetro inválido",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    attr = DrugAttributes.query.get((id_drug, id_segment))
    drug_ref = None
    if drug.sctid != None and Permission.ADMIN_DRUGS in user_permissions:
        subst = (
            db.session.query(Substance)
            .filter(Substance.id == drug.sctid)
            .options(undefer(Substance.admin_text))
            .first()
        )

        if subst != None:
            drug_ref = subst.admin_text

    if attr == None:
        return {"drugRef": drug_ref}

    result = to_dict(attr)
    result["sctid"] = str(drug.sctid)
    result["drugRef"] = drug_ref

    return result


@has_permission(Permission.WRITE_DRUG_ATTRIBUTES)
def save_attributes(id_segment, id_drug, data, user_context: User):
    if id_drug == None or id_segment == None:
        raise ValidationError(
            "Parâmetro inválido",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    if not data_authorization_service.has_segment_authorization(
        id_segment=id_segment, user=user_context
    ):
        raise ValidationError(
            "Usuário não autorizado neste segmento",
            "errors.businessRules",
            status.HTTP_401_UNAUTHORIZED,
        )

    attr = DrugAttributes.query.get((id_drug, id_segment))
    add = False
    if attr is None:
        add = True
        attr = DrugAttributes()
        attr.idDrug = id_drug
        attr.idSegment = id_segment

    if "antimicro" in data.keys():
        attr.antimicro = bool(data.get("antimicro", 0))
    if "mav" in data.keys():
        attr.mav = bool(data.get("mav", 0))
    if "controlled" in data.keys():
        attr.controlled = bool(data.get("controlled", 0))
    if "idMeasureUnit" in data.keys():
        attr.idMeasureUnit = data.get("idMeasureUnit", None)
    if "notdefault" in data.keys():
        attr.notdefault = data.get("notdefault", 0)
    if "maxDose" in data.keys():
        attr.maxDose = data.get("maxDose", None)
        if attr.maxDose == "":
            attr.maxDose = None
    if "kidney" in data.keys():
        attr.kidney = data.get("kidney", None)
        if attr.kidney == "":
            attr.kidney = None
    if "liver" in data.keys():
        attr.liver = data.get("liver", None)
        if attr.liver == "":
            attr.liver = None
    if "platelets" in data.keys():
        attr.platelets = data.get("platelets", None)
        if attr.platelets == "":
            attr.platelets = None
    if "elderly" in data.keys():
        attr.elderly = data.get("elderly", 0)
    if "chemo" in data.keys():
        attr.chemo = data.get("chemo", 0)
    if "tube" in data.keys():
        attr.tube = data.get("tube", 0)
    if "division" in data.keys():
        attr.division = data.get("division", None)
    if "price" in data.keys():
        attr.price = data.get("price", None)
        if attr.price == "":
            attr.price = None
    if "maxTime" in data.keys():
        attr.maxTime = data.get("maxTime", None)
    if "fallRisk" in data.keys():
        attr.fallRisk = data.get("fallRisk", None)
    if "useWeight" in data.keys():
        attr.useWeight = data.get("useWeight", 0)
    if "amount" in data.keys():
        attr.amount = data.get("amount", None)
        if attr.amount == "":
            attr.amount = None
    if "amountUnit" in data.keys():
        attr.amountUnit = data.get("amountUnit", None)
    if "whiteList" in data.keys():
        attr.whiteList = data.get("whiteList", None)
        if not attr.whiteList:
            attr.whiteList = None
    if "dialyzable" in data.keys():
        attr.dialyzable = bool(data.get("dialyzable", 0))
    if "pregnant" in data.keys():
        attr.pregnant = data.get("pregnant", None)
    if "lactating" in data.keys():
        attr.lactating = data.get("lactating", None)
    if "fasting" in data.keys():
        attr.fasting = data.get("fasting", None)

    attr.update = datetime.today()
    attr.user = user_context.id

    if add:
        db.session.add(attr)

    _audit(
        drug_attributes=attr,
        audit_type=DrugAttributesAuditTypeEnum.UPSERT,
        user=user_context,
    )

    db.session.flush()


@has_permission(Permission.WRITE_DRUG_ATTRIBUTES)
def update_substance(id_drug, sctid, user_context: User):
    """Set a drug's substance (backend-private copies its attributes and recalculates the max dose)"""
    # column queries: an ORM Drug in the identity map would hide the lambda's update
    drug_exists = db.session.query(Drug.id).filter(Drug.id == id_drug).first()

    if drug_exists is None:
        raise ValidationError(
            "Registro inexistente", "errors.invalidRecord", status.HTTP_400_BAD_REQUEST
        )

    if sctid is None:
        raise ValidationError(
            "Substância inválida", "errors.businessRules", status.HTTP_400_BAD_REQUEST
        )

    substance_active = (
        db.session.query(Substance.active).filter(Substance.id == sctid).scalar()
    )
    if not substance_active:
        raise ValidationError(
            "Substância inválida", "errors.businessRules", status.HTTP_400_BAD_REQUEST
        )

    lambdautils.invoke_backend_function(
        payload={
            "command": "lambda_substances.update_substance",
            "schema": user_context.schema,
            "id_user": user_context.id,
            "id_drug": id_drug,
            "sctid": sctid,
        },
        error_message="Ocorreu um erro ao atualizar a substância. Consulte o administrador do sistema.",
    )

    updated_sctid = db.session.query(Drug.sctid).filter(Drug.id == id_drug).scalar()

    return {
        "idDrug": str(id_drug),
        "sctid": str(updated_sctid) if updated_sctid else None,
    }


def copy_substance_default_attributes(id_drug, sctid, user: User, overwrite=True):
    reference = db.session.query(Substance).filter(Substance.id == sctid).first()

    if reference != None:
        segments = db.session.query(Segment).all()

        for s in segments:
            add = False
            da = (
                db.session.query(DrugAttributes)
                .filter(DrugAttributes.idDrug == id_drug)
                .filter(DrugAttributes.idSegment == s.id)
                .first()
            )
            if da == None:
                add = True
                da = DrugAttributes()

                # pk
                da.idDrug = id_drug
                da.idSegment = s.id
            elif not overwrite:
                continue

            # set attrs from reference
            da = _fill_drug_attributes_from_ref(
                reference=reference, drug_attributes=da, segment=s
            )

            # controls
            da.update = datetime.today()
            da.user = user.id

            if add:
                db.session.add(da)
            else:
                db.session.flush()

            _audit(
                drug_attributes=da,
                audit_type=DrugAttributesAuditTypeEnum.UPSERT_UPDATE_SUBSTANCE,
                user=user,
            )


def create_attributes_from_reference(id_drug, id_segment, user):
    da = (
        db.session.query(DrugAttributes)
        .filter(DrugAttributes.idDrug == id_drug)
        .filter(DrugAttributes.idSegment == id_segment)
        .first()
    )
    drug = db.session.query(Drug).filter(Drug.id == id_drug).first()
    if drug == None:
        raise ValidationError(
            "Registro inexistente", "errors.invalidRecord", status.HTTP_400_BAD_REQUEST
        )

    reference = db.session.query(Substance).filter(Substance.id == drug.sctid).first()
    segment = db.session.query(Segment).filter(Segment.id == id_segment).first()

    if da == None:
        da = DrugAttributes()

        # pk
        da.idDrug = id_drug
        da.idSegment = id_segment

        if reference != None:
            # set attrs from reference
            da = _fill_drug_attributes_from_ref(
                reference=reference, drug_attributes=da, segment=segment
            )

        # controls
        da.update = datetime.today()
        da.user = user.id

        db.session.add(da)
        db.session.flush()

        _audit(
            drug_attributes=da,
            audit_type=DrugAttributesAuditTypeEnum.INSERT_FROM_REFERENCE,
            user=user,
        )

        return da

    return None


def _fill_drug_attributes_from_ref(
    reference: Substance, drug_attributes: DrugAttributes, segment: Segment
):
    def has_tag(tag: str):
        return True if reference.tags and tag in reference.tags else False

    drug_attributes.antimicro = has_tag(SubstanceTagEnum.ANTIMICRO.value)
    drug_attributes.mav = has_tag(SubstanceTagEnum.SURVEILLANCE.value)
    drug_attributes.controlled = has_tag(SubstanceTagEnum.CONTROLLED.value)
    drug_attributes.tube = has_tag(SubstanceTagEnum.TUBE.value)
    drug_attributes.chemo = has_tag(SubstanceTagEnum.CHEMOTERAPY.value)
    drug_attributes.elderly = has_tag(SubstanceTagEnum.PIM.value)
    drug_attributes.whiteList = has_tag(SubstanceTagEnum.NOT_VALIDATED.value)
    drug_attributes.dialyzable = has_tag(SubstanceTagEnum.DIALYZABLE.value)
    drug_attributes.fasting = has_tag(SubstanceTagEnum.FASTING.value)

    if segment.segment_type == SegmentTypeEnum.PEDIATRIC.value:
        drug_attributes.kidney = reference.kidney_pediatric
        drug_attributes.liver = reference.liver_pediatric
    else:
        drug_attributes.kidney = reference.kidney_adult
        drug_attributes.liver = reference.liver_adult

    drug_attributes.platelets = reference.platelets
    drug_attributes.fallRisk = reference.fall_risk
    drug_attributes.lactating = reference.lactating
    drug_attributes.pregnant = reference.pregnant

    return drug_attributes


def to_dict(attr: DrugAttributes):
    if attr == None:
        return None

    return {
        "antimicro": attr.antimicro,
        "mav": attr.mav,
        "controlled": attr.controlled,
        "notdefault": attr.notdefault,
        "maxDose": attr.maxDose,
        "kidney": attr.kidney,
        "liver": attr.liver,
        "platelets": attr.platelets,
        "elderly": attr.elderly,
        "tube": attr.tube,
        "division": attr.division,
        "useWeight": attr.useWeight,
        "idMeasureUnit": attr.idMeasureUnit,
        "idMeasureUnitPrice": attr.idMeasureUnitPrice,
        "amount": attr.amount,
        "amountUnit": attr.amountUnit,
        "price": attr.price,
        "maxTime": attr.maxTime,
        "fallRisk": attr.fallRisk,
        "whiteList": attr.whiteList,
        "chemo": attr.chemo,
        "dialyzable": attr.dialyzable,
        "pregnant": attr.pregnant,
        "lactating": attr.lactating,
        "fasting": attr.fasting,
    }


def _audit(
    drug_attributes: DrugAttributes, audit_type: DrugAttributesAuditTypeEnum, user: User
):
    audit = DrugAttributesAudit()
    audit.idDrug = drug_attributes.idDrug
    audit.idSegment = drug_attributes.idSegment
    audit.auditType = audit_type.value
    audit.extra = to_dict(drug_attributes)
    audit.createdAt = datetime.today()
    audit.createdBy = user.id

    db.session.add(audit)


@has_permission(Permission.READ_PRESCRIPTION)
def get_drug_dashboard(
    id_drug: int, id_segment: int, user_context: User = None, dose=None, frequency=None
):
    """Get drug data for dashboard"""
    dose = round(float(dose), 2) if numberutils.is_float(dose) else None
    frequency = float(frequency) if numberutils.is_float(frequency) else None

    result = drugs_repository.get_single_drug(id_drug=id_drug, id_segment=id_segment)

    if result is None:
        raise ValidationError(
            "Registro inexistente", "errors.invalidRecord", status.HTTP_400_BAD_REQUEST
        )

    drug, attributes, substance = result

    if drug is None:
        raise ValidationError(
            "Registro inexistente", "errors.invalidRecord", status.HTTP_400_BAD_REQUEST
        )

    if substance is None:
        # substance not found: user must config
        return {
            "drug": {"idDrug": drug.id, "name": drug.name},
            "substance": None,
        }

    outliers = outlier_repository.list_drug_outliers(
        id_drug=id_drug, id_segment=id_segment
    )

    selected_found = False
    outlier_list = []
    for o in outliers:
        selected = (
            dose is not None
            and frequency is not None
            and dose == o.Outlier.dose
            and frequency == o.Outlier.frequency
        )
        if selected:
            selected_found = True
        outlier_list.append(
            {
                "idOutlier": o.Outlier.id,
                "idDrug": o.Outlier.idDrug,
                "countNum": o.Outlier.countNum,
                "dose": o.Outlier.dose,
                "unit": attributes.idMeasureUnit if attributes else None,
                "frequency": prescriptionutils.freqValue(o.Outlier.frequency),
                "score": o.Outlier.score,
                "manualScore": o.Outlier.manualScore,
                "obs": o.Notes.notes if o.Notes is not None else "",
                "divisionRange": attributes.division if attributes else None,
                "useWeight": attributes.useWeight if attributes else False,
                "updatedAt": o.Outlier.update.isoformat() if o.Outlier.update else None,
                "selected": selected,
            }
        )

    if dose is not None and frequency is not None and not selected_found:
        new_outlier = Outlier()
        new_outlier.idDrug = id_drug
        new_outlier.idSegment = id_segment
        new_outlier.countNum = 1
        new_outlier.dose = dose
        new_outlier.frequency = frequency
        new_outlier.score = 4
        new_outlier.manualScore = None
        new_outlier.update = datetime.today()
        new_outlier.user = user_context.id

        db.session.add(new_outlier)
        db.session.flush()

        outlier_list.append(
            {
                "idOutlier": new_outlier.id,
                "idDrug": id_drug,
                "countNum": 1,
                "dose": dose,
                "unit": attributes.idMeasureUnit if attributes else None,
                "frequency": prescriptionutils.freqValue(frequency),
                "score": 4,
                "manualScore": None,
                "obs": "",
                "divisionRange": attributes.division if attributes else None,
                "useWeight": attributes.useWeight if attributes else False,
                "updatedAt": new_outlier.update.isoformat(),
                "selected": True,
            }
        )

    conversions = drugs_repository.get_conversions(id_drug=id_drug)

    conversions_list = []
    for c in conversions:
        if c.MeasureUnitConvert.idSegment != id_segment:
            continue

        conversions_list.append(
            {
                "idMeasureUnit": c.MeasureUnitConvert.idMeasureUnit,
                "name": c.MeasureUnit.description,
                "factor": c.MeasureUnitConvert.factor,
            }
        )

    return {
        "drug": {
            "idDrug": drug.id,
            "name": drug.name,
        },
        "substance": {
            "name": substance.name,
            "sctid": str(substance.id),
            "idMeasureUnit": substance.default_measureunit,
            "divisionRange": substance.division_range,
        },
        "attributes": {
            "divisionRange": attributes.division if attributes else None,
            "idMeasureUnit": attributes.idMeasureUnit if attributes else None,
            "useWeight": attributes.useWeight if attributes else False,
        },
        "outliers": outlier_list,
        "conversions": conversions_list,
    }


@has_permission(Permission.READ_BASIC_FEATURES)
def find_protocol_drugs(term):
    if term == "" or term == None:
        raise ValidationError(
            "Busca inválida",
            "errors.invalidParams",
            status.HTTP_400_BAD_REQUEST,
        )

    # Only drugs referenced in the outlier table (any segment) are searchable.
    outlier_drugs = (
        db.session.query(Outlier.idDrug).group_by(Outlier.idDrug).scalar_subquery()
    )

    drugs = (
        db.session.query(Drug)
        .filter(Drug.id.in_(outlier_drugs))
        .filter(Drug.name.ilike(f"%{term}%"))
        .order_by(asc(Drug.name))
        .all()
    )

    return [{"idDrug": str(d.id), "name": d.name} for d in drugs]


@has_permission(Permission.READ_BASIC_FEATURES)
def find_drugs_by_ids(ids):
    if not ids:
        return []

    # fkmedicamento is a BigInteger column, so only numeric ids can match.
    numeric_ids = [int(i) for i in ids if str(i).lstrip("-").isdigit()]

    if not numeric_ids:
        return []

    drugs = (
        db.session.query(Drug)
        .filter(Drug.id.in_(numeric_ids))
        .order_by(asc(Drug.name))
        .all()
    )

    return [{"idDrug": str(d.id), "name": d.name} for d in drugs]
