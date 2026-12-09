"""Repository: antimicrobial related queries"""

from sqlalchemy import and_, func, or_

from models.appendix import Department, Frequency, MeasureUnit, MeasureUnitConvert
from models.main import DrugAttributes, Drug, Substance, db
from models.prescription import Prescription, PrescriptionDrug
from models.segment import Segment


def get_admission_antimicrobials(admission_number: int):
    """Every antimicrobial prescribed for an admission, oldest prescription first.

    Aggregated (prescription-day) and conciliation prescriptions are left out:
    the first repeats the real prescriptions and the second is not a treatment.
    A drug counts as antimicrobial when its attributes for the item's segment
    are flagged ``antimicro``.

    The items are read from the admission's prescriptions, never from the
    antimicrobial drugs (see the joins).
    """
    # the measure units (prescribed and the drug's default) may be registered
    # for another hospital only
    measure_unit_any = db.aliased(MeasureUnit)
    default_measure_unit = db.aliased(MeasureUnit)
    measure_unit_hospital = (
        db.session.query(func.min(measure_unit_any.idHospital))
        .filter(measure_unit_any.id == PrescriptionDrug.idMeasureUnit)
        .scalar_subquery()
    )
    default_measure_unit_any = db.aliased(MeasureUnit)
    default_measure_unit_hospital = (
        db.session.query(func.min(default_measure_unit_any.idHospital))
        .filter(default_measure_unit_any.id == DrugAttributes.idMeasureUnit)
        .scalar_subquery()
    )

    return (
        db.session.query(
            PrescriptionDrug.id.label("id_prescription_drug"),
            PrescriptionDrug.idDrug.label("id_drug"),
            PrescriptionDrug.dose,
            PrescriptionDrug.doseconv,
            PrescriptionDrug.frequency.label("daily_frequency"),
            PrescriptionDrug.route,
            PrescriptionDrug.suspendedDate.label("suspended_date"),
            PrescriptionDrug.period_total,
            PrescriptionDrug.notes,
            Prescription.id.label("id_prescription"),
            Prescription.date,
            Prescription.expire,
            Prescription.idSegment.label("id_segment"),
            Segment.cpoe,
            Drug.name.label("drug"),
            Drug.sctid.label("id_substance"),
            Substance.name.label("substance"),
            Substance.atb_level,
            MeasureUnit.description.label("measure_unit"),
            Frequency.description.label("frequency"),
            # to tell the dose per weight in the drug's default unit
            PrescriptionDrug.idMeasureUnit.label("id_measure_unit"),
            DrugAttributes.idMeasureUnit.label("default_measure_unit"),
            MeasureUnitConvert.factor.label("convert_factor"),
            # normalized names: two ids of the same unit need no conversion
            MeasureUnit.measureunit_nh.label("measure_unit_nh"),
            default_measure_unit.measureunit_nh.label("default_measure_unit_nh"),
        )
        .join(Prescription, Prescription.id == PrescriptionDrug.idPrescription)
        # "+ 0" (same value) keeps presmed reachable only through the
        # admission's prescriptions: joined by the bare indexed column, the
        # planner may start from the antimicrobial drugs instead and read every
        # item of them in the schema's history (seconds on a long admission)
        .join(
            DrugAttributes,
            and_(
                DrugAttributes.idDrug == PrescriptionDrug.idDrug + 0,
                DrugAttributes.idSegment
                == func.coalesce(PrescriptionDrug.idSegment, Prescription.idSegment),
            ),
        )
        .join(Drug, Drug.id == PrescriptionDrug.idDrug + 0)
        .outerjoin(Substance, Substance.id == Drug.sctid)
        .outerjoin(Segment, Segment.id == Prescription.idSegment)
        .outerjoin(
            MeasureUnit,
            and_(
                MeasureUnit.id == PrescriptionDrug.idMeasureUnit,
                MeasureUnit.idHospital == measure_unit_hospital,
            ),
        )
        .outerjoin(
            Frequency,
            and_(
                Frequency.id == PrescriptionDrug.idFrequency,
                Frequency.idHospital == Prescription.idHospital,
            ),
        )
        .outerjoin(
            MeasureUnitConvert,
            and_(
                MeasureUnitConvert.idSegment
                == func.coalesce(PrescriptionDrug.idSegment, Prescription.idSegment),
                MeasureUnitConvert.idDrug == PrescriptionDrug.idDrug,
                MeasureUnitConvert.idMeasureUnit == PrescriptionDrug.idMeasureUnit,
            ),
        )
        .outerjoin(
            default_measure_unit,
            and_(
                default_measure_unit.id == DrugAttributes.idMeasureUnit,
                default_measure_unit.idHospital == default_measure_unit_hospital,
            ),
        )
        .filter(Prescription.admissionNumber == admission_number)
        .filter(or_(Prescription.agg == None, Prescription.agg == False))
        .filter(Prescription.concilia == None)
        .filter(DrugAttributes.antimicro == True)
        .order_by(Prescription.date, PrescriptionDrug.id)
        .all()
    )


def get_last_prescription(admission_number: int):
    """The latest real prescription of an admission with its department and
    segment names, or None when the admission has no prescription"""
    return (
        db.session.query(
            Prescription,
            Department.name.label("department"),
            Segment.description.label("segment"),
        )
        .outerjoin(
            Department,
            and_(
                Department.id == Prescription.idDepartment,
                Department.idHospital == Prescription.idHospital,
            ),
        )
        .outerjoin(Segment, Segment.id == Prescription.idSegment)
        .filter(Prescription.admissionNumber == admission_number)
        .filter(or_(Prescription.agg == None, Prescription.agg == False))
        .filter(Prescription.concilia == None)
        .order_by(Prescription.date.desc())
        .first()
    )


def get_last_agg_prescription(admission_number: int):
    """The latest aggregated prescription (prescription-day) of an admission,
    or None when the admission has none"""
    return (
        db.session.query(Prescription)
        .filter(Prescription.admissionNumber == admission_number)
        .filter(Prescription.agg == True)
        .filter(Prescription.concilia == None)
        .filter(Prescription.idSegment != None)
        .order_by(Prescription.date.desc())
        .first()
    )


def get_segment(id_segment: int | None) -> Segment | None:
    """A segment by id, or None"""
    if id_segment is None:
        return None

    return db.session.query(Segment).filter(Segment.id == id_segment).first()
