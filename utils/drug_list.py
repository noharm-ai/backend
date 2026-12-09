"""Repository: queries related to prescription visualization"""

import math
import re
from difflib import SequenceMatcher

from models.appendix import MeasureUnit
from models.enums import (
    DefaultMeasureUnitEnum,
    DrugTypeEnum,
    FeatureEnum,
    SubstanceTagEnum,
)
from models.main import Drug, DrugAttributes
from models.prescription import PrescriptionDrug
from services import alert_service, drug_service, feature_service
from services.admin import admin_ai_service
from utils import dateutils, numberutils, prescriptionutils, stringutils

CARBOPLATIN_SCTID = 386905002


def _get_legacy_alert(kind):
    config = {
        "it": "int",
        "dt": "dup",
        "dm": "dup",
        "iy": "inc",
        "sl": "isl",
        "rx": "rea",
    }

    return config[kind]


class DrugList:
    def __init__(
        self,
        drugList,
        interventions,
        relations,
        exams,
        agg,
        dialysis,
        alerts,
        admission_number,
        is_cpoe=False,
        allergies=None,
    ):
        self.drugList = drugList
        self.interventions = interventions
        self.relations = relations
        self.alerts = alerts
        self.exams = exams
        self.agg = agg
        self.dialysis = dialysis
        self.is_cpoe = is_cpoe
        self.admission_number = admission_number
        self.allergies = allergies
        self.maxDoseAgg = {}
        self.alertStats = {
            "dup": 0,
            "int": 0,
            "inc": 0,
            "rea": 0,
            "isl": 0,
            "maxTime": 0,
            "maxDose": 0,
            "kidney": 0,
            "liver": 0,
            "elderly": 0,
            "platelets": 0,
            "tube": 0,
            "exams": 0,  # kidney + liver + platelets
            "allergy": 0,  # allergy + rea,
            "interactions": {},
            "total": 0,
            "level": "low",
        }
        self.drug_results = []
        self.hide_names = feature_service.has_user_feature(FeatureEnum.HIDE_NAMES)

        self._process_drugs()

    def sumAlerts(self):
        # relations stats
        if self.relations["stats"]:
            for k, v in self.relations["stats"].items():
                self.alertStats[_get_legacy_alert(k)] = v
                self.alertStats["interactions"][k] = v
                self.alertStats["total"] += v

        # alerts stats
        if self.alerts["stats"]:
            for k, v in self.alerts["stats"].items():
                self.alertStats[k] = v
                self.alertStats["total"] += v

        # keep legacy data
        if (
            "dm" in self.alertStats["interactions"]
            and "dt" in self.alertStats["interactions"]
        ):
            self.alertStats["dup"] = (
                self.alertStats["interactions"]["dm"]
                + self.alertStats["interactions"]["dt"]
            )

        self.alertStats["maxDose"] = self.alerts["stats"].get(
            "maxDose", 0
        ) + self.alerts["stats"].get("maxDosePlus", 0)

        self.alertStats["exams"] = (
            self.alertStats["exams"]
            + self.alertStats["kidney"]
            + self.alertStats["liver"]
            + self.alertStats["platelets"]
        )

        levels = []
        if self.relations["alerts"]:
            for k, v in self.relations["alerts"].items():
                for alert in v:
                    levels.append(alert["level"])

        if self.alerts["alerts"]:
            for k, v in self.alerts["alerts"].items():
                for alert in v:
                    levels.append(alert["level"])

        if "medium" in levels:
            self.alertStats["level"] = "medium"

        if "high" in levels:
            self.alertStats["level"] = "high"

    @staticmethod
    def sortDrugs(d):
        return stringutils.remove_accents(d["drug"]).lower()

    def getPrevIntervention(self, idDrug, idPrescription):
        result = {}
        for i in self.interventions:
            if (
                i["idDrug"] == idDrug
                and i["status"] == "s"
                and int(i["idPrescription"]) < idPrescription
                and i["admissionNumber"] == self.admission_number
            ):
                if "id" in result.keys() and int(result["id"]) > int(i["id"]):
                    continue
                result = i
        return result

    def getExistIntervention(self, idDrug, idPrescription):
        for i in self.interventions:
            if (
                i["idDrug"] == idDrug
                and int(i["idPrescription"]) < idPrescription
                and i["admissionNumber"] == self.admission_number
            ):
                return True

        return False

    def getIntervention(self, idPrescriptionDrug):
        result = {}
        for i in self.interventions:
            if int(i["id"]) == idPrescriptionDrug:
                result = i
        return result

    def get_drugs_by_source(self, source_list: list[str]):
        items = []
        for pd in self.drug_results:
            if pd.get("source") in source_list:
                items.append(pd)

        return items

    def _process_drugs(self):
        """Process drugList and add source information. Save result in drug_results"""

        for pd in self.drugList:
            pd_drug_attributes: DrugAttributes = pd[6]

            if pd[0].source is None:
                pd[0].source = "Medicamentos"
            if pd[0].source not in [
                DrugTypeEnum.DRUG.value,
                DrugTypeEnum.SOLUTION.value,
                DrugTypeEnum.PROCEDURE.value,
                DrugTypeEnum.DIET.value,
            ]:
                continue

            pdUnit = stringutils.strNone(pd[2].id) if pd[2] else ""
            pdWhiteList = bool(pd[6].whiteList) if pd[6] is not None else False
            doseWeightValue = None
            doseWeightDayValue = None
            doseWeightStr = None
            doseWeightDayStr = None
            doseBodySurfaceStr = None

            tubeAlert = False
            alerts = []
            alerts_complete = []

            if self.relations["alerts"] and str(pd[0].id) in self.relations["alerts"]:
                for a in self.relations["alerts"][str(pd[0].id)]:
                    alerts.append(a["text"])
                    alerts_complete.append(a)

            if self.alerts["alerts"] and str(pd[0].id) in self.alerts["alerts"]:
                for a in self.alerts["alerts"][str(pd[0].id)]:
                    alerts.append(a["text"])
                    alerts_complete.append(a)

            if self.exams and pd[6]:
                if pd[6].chemo and pd[0].dose:
                    bs_weight = numberutils.none2zero(self.exams["weight"])
                    bs_height = numberutils.none2zero(self.exams["height"])

                    if bs_weight > 0 and bs_height > 0:
                        body_surface = math.sqrt((bs_weight * bs_height) / 3600)
                        doseBodySurfaceStr = f"""{stringutils.strFormatBR(round(pd[0].dose / body_surface, 2))} {pdUnit}/m²"""

                dose_weight = prescriptionutils.get_dose_per_weight(
                    dose=pd[0].dose,
                    weight=self.exams.get("weight"),
                    frequency=pd[0].frequency,
                    unit=pdUnit,
                    default_unit=pd[6].idMeasureUnit,
                    converted_dose=prescriptionutils.get_converted_dose(
                        dose=pd[0].dose,
                        convert_factor=pd.measure_unit_convert_factor,
                    ),
                    unit_nh=pd[2].measureunit_nh if pd[2] else None,
                    default_unit_nh=pd.default_measure_unit_nh,
                )
                doseWeightStr = dose_weight["doseWeight"]
                doseWeightValue = dose_weight["doseWeightValue"]
                doseWeightDayStr = dose_weight["doseWeightDay"]
                doseWeightDayValue = dose_weight["doseWeightDayValue"]

                if (
                    not bool(pd[0].suspendedDate)
                    and pd[6]
                    and pd[6].tube
                    and pd[0].tube
                ):
                    tubeAlert = True

            period, total_period = prescriptionutils.get_prescription_item_period(
                is_cpoe=self.is_cpoe, item_period=pd[0].period, cpoe_period=pd[12]
            )

            prevNotes = None
            prevNotesUser = None
            if pd[8]:
                prevNotesUser = str(pd[8]).replace("##@", "(").replace("@##", ")")
                prevNotes = re.sub(r"##@(.*)@##", "", str(pd[8]))

            dialyzable = False
            if (
                pd[6] != None
                and pd[6].dialyzable
                and self.dialysis != None
                and self.dialysis != "0"
            ):
                # dialyzable drug and dialysis patient
                dialyzable = True

            auc_value = self.get_auc_value(pd)

            # the same allergy the alert reports (flag confirmed by alergia)
            allergy = alert_service.is_allergic(
                prescription_drug=pd[0],
                drug=pd[1],
                allergies=self.allergies,
                substance=pd[11],
            )
            # why: the maintainers read the flag next to what the records said
            allergy_record = alert_service.get_allergy_record_status(
                prescription_drug=pd[0], drug=pd[1], allergies=self.allergies
            )

            self.drug_results.append(
                {
                    "idPrescription": str(pd[0].idPrescription),
                    "idPrescriptionDrug": str(pd[0].id),
                    "idDrug": str(pd[0].idDrug),
                    "idDepartment": pd.idDepartment,
                    "idSegment": pd[0].idSegment,
                    "drug": (
                        pd[1].name
                        if pd[1] is not None
                        else "Medicamento " + str(pd[0].idDrug)
                    ),
                    "np": pd[6].notdefault if pd[6] is not None else False,
                    "am": pd[6].antimicro if pd[6] is not None else False,
                    "av": pd[6].mav if pd[6] is not None else False,
                    "c": pd[6].controlled if pd[6] is not None else False,
                    "q": pd[6].chemo if pd[6] is not None else False,
                    "dialyzable": dialyzable,
                    "alergy": allergy,
                    "allergy": allergy,
                    # presmed.alergia as it arrived ("S", "N" or None)
                    "allergyFlag": pd[0].allergy,
                    "allergyRecord": (
                        allergy_record.value if allergy_record is not None else None
                    ),
                    # the substance is tagged no_allergy_alert: no allergy,
                    # whatever the flag and the records say
                    "allergyAlertDisabled": (
                        pd[11] is not None
                        and alert_service.is_allergy_alert_disabled(pd[11].tags)
                    ),
                    "whiteList": pdWhiteList,
                    "doseWeight": doseWeightStr,
                    "doseWeightDay": doseWeightDayStr,
                    "doseWeightValue": doseWeightValue,
                    "doseWeightDayValue": doseWeightDayValue,
                    "doseBodySurface": doseBodySurfaceStr,
                    "dose": pd[0].dose,
                    "differentiatedDose": pd[0].differentiated_dose,
                    "measureUnit": (
                        {"value": pd[2].id, "label": pd[2].description}
                        if pd[2]
                        else {
                            "value": stringutils.strNone(pd[0].idMeasureUnit),
                            "label": stringutils.strNone(pd[0].idMeasureUnit),
                        }
                    ),
                    "idMeasureUnitDefault": pd_drug_attributes.idMeasureUnit
                    if pd_drug_attributes
                    else None,
                    "missingConvertFactor": prescriptionutils.is_convert_factor_missing(
                        unit=pd[0].idMeasureUnit,
                        default_unit=pd_drug_attributes.idMeasureUnit
                        if pd_drug_attributes
                        else None,
                        convert_factor=pd.measure_unit_convert_factor,
                        unit_nh=pd[2].measureunit_nh if pd[2] else None,
                        default_unit_nh=pd.default_measure_unit_nh,
                    ),
                    # the dose in the default unit, as the alerts read it
                    # (doseconv below is the score key prescalc computed)
                    "convertedDose": self.get_converted_dose(pd),
                    "useWeight": pd_drug_attributes.useWeight
                    if pd_drug_attributes
                    else None,
                    "doseRange": pd_drug_attributes.division
                    if pd_drug_attributes
                    else None,
                    "frequency": (
                        {"value": pd[3].id, "label": pd[3].description}
                        if pd[3]
                        else {
                            "value": stringutils.strNone(pd[0].idFrequency),
                            "label": stringutils.strNone(pd[0].idFrequency),
                        }
                    ),
                    "dayFrequency": pd[0].frequency,
                    "doseconv": pd[0].doseconv,
                    "time": prescriptionutils.timeValue(pd[0].interval),
                    "interval": pd[0].interval,
                    "recommendation": (
                        pd[0].notes
                        if pd[0].notes and len(pd[0].notes.strip()) > 0
                        else None
                    ),
                    "period": period,
                    "periodFixed": pd[0].period,
                    "totalPeriod": total_period,
                    "periodType": pd[0].tp_period,
                    "periodDayInterval": pd[12],
                    "periodMax": pd[0].period_total,  # max period in days
                    "periodDates": [],
                    "route": pd[0].route,
                    "grp_solution": (
                        pd[0].cpoe_group if self.is_cpoe else pd[0].solutionGroup
                    ),
                    "stage": (
                        "ACM"
                        if pd[0].solutionACM == "S"
                        else stringutils.strNone(pd[0].solutionPhase)
                        + " x "
                        + stringutils.strNone(pd[0].solutionTime)
                        + " ("
                        + stringutils.strNone(pd[0].solutionTotalTime)
                        + ")"
                    ),
                    "infusion": stringutils.strNone(pd[0].solutionDose)
                    + " "
                    + stringutils.strNone(pd[0].solutionUnit),
                    "score": (
                        str(pd[5])
                        if not pdWhiteList and pd[0].source != DrugTypeEnum.DIET.value
                        else "0"
                    ),
                    "source": pd[0].source,
                    "originalSource": pd[0].source,
                    "checked": bool(pd[0].checked or pd[9] == "s"),
                    "suspended": bool(pd[0].suspendedDate),
                    "suspensionDate": dateutils.to_iso(pd[0].suspendedDate),
                    "status": pd[0].status,
                    "near": pd[0].near,
                    "prevIntervention": self.getPrevIntervention(
                        str(pd[0].idDrug), pd[0].idPrescription
                    ),
                    "existIntervention": self.getExistIntervention(
                        str(pd[0].idDrug), pd[0].idPrescription
                    ),
                    "alertsComplete": alerts_complete,
                    "tubeAlert": tubeAlert,
                    "notes": pd[7],
                    "prevNotes": prevNotes,
                    "prevNotesUser": "***" if self.hide_names else prevNotesUser,
                    "drugInfoLink": pd[11].link if pd[11] is not None else None,
                    "idSubstance": pd[11].id if pd[11] is not None else None,
                    "substanceName": pd[11].name if pd[11] is not None else None,
                    "idSubstanceClass": pd[11].idclass if pd[11] is not None else None,
                    # AWaRe group of an antimicrobial (models.enums.AntimicrobialLevelEnum):
                    # the drug list states it beside the drug name, the same tag
                    # the culture card carries (features/culture/awareLevel)
                    "atbLevel": pd[11].atb_level if pd[11] is not None else None,
                    "cpoe_group": pd[0].cpoe_group,
                    "infusionKey": self.getInfusionKey(pd),
                    "formValues": pd[0].form,
                    "drugAttributes": drug_service.to_dict(pd[6]),
                    "prescriptionDate": dateutils.to_iso(pd.prescription_date),
                    "prescriptionExpire": dateutils.to_iso(pd.prescription_expire),
                    "schedule": self.schedule_to_array(pd[0].schedule),
                    "orderNumber": pd[0].order_number,
                    "intravenous": pd[0].intravenous,
                    "feedingTube": pd[0].tube,
                    "auc": auc_value,
                }
            )

        # Normalize source for records with same idPrescription and grp_solution
        # Group drugs by (idPrescription, grp_solution) with their indices
        groups = {}
        for idx, drug in enumerate(self.drug_results):
            # Skip records where grp_solution is null
            if drug["grp_solution"] is None:
                continue
            key = (drug["idPrescription"], drug["grp_solution"])
            if key not in groups:
                groups[key] = []
            groups[key].append(idx)

        # Check each group for different sources and normalize
        for key, indices in groups.items():
            if len(indices) > 1:
                sources = set()

                for idx in indices:
                    drug_item = self.drug_results[idx]
                    drug_item_source = drug_item["source"]
                    drug_item_whitelist = drug_item["whiteList"]

                    if (
                        drug_item_whitelist
                        and drug_item_source == DrugTypeEnum.SOLUTION.value
                    ):
                        # should not be a Solution to avoid the entire group to became a solution too
                        sources.add(DrugTypeEnum.DRUG.value)
                    else:
                        sources.add(drug_item_source)

                # Only normalize if there are different sources
                if len(sources) > 1:
                    # Priority: "Soluções" > Medicamentos
                    if DrugTypeEnum.SOLUTION.value in sources:
                        normalized_source = DrugTypeEnum.SOLUTION.value
                    else:
                        # Keep first source if no priority matches
                        normalized_source = DrugTypeEnum.DRUG.value

                    # Apply normalized source to all drugs in group in self.drug_results list
                    for idx in indices:
                        self.drug_results[idx]["source"] = normalized_source

    def getInfusionKey(self, pd):
        if self.is_cpoe:
            return pd[0].cpoe_group if pd[0].cpoe_group else pd[0].solutionGroup

        return str(pd[0].idPrescription) + str(pd[0].solutionGroup)

    def get_auc_value(self, pd) -> dict | None:
        """Calculate AUC value"""

        prescription_drug: PrescriptionDrug = pd[0]
        drug: Drug = pd[1]
        pd_measure_unit: MeasureUnit = pd[2]
        default_measure_unit_nh: str = pd.default_measure_unit_nh
        pd_attributes: DrugAttributes = pd[6]

        if not drug:
            return None

        if drug.sctid != CARBOPLATIN_SCTID:
            return None

        if not pd_measure_unit:
            return {
                "auc_cg": None,
                "auc_ckd": None,
                "missing_cg": "measure_unit",
                "missing_ckd": "measure_unit",
            }

        if not self.exams:
            return {
                "auc_cg": None,
                "auc_ckd": None,
                "missing_cg": "exams",
                "missing_ckd": "exams",
            }

        dose = None

        exam_cg_value = self.exams["cg"]["value"] if "cg" in self.exams else None
        exam_ckd21_value = (
            self.exams["ckd21"]["value"] if "ckd21" in self.exams else None
        )

        if pd_measure_unit.measureunit_nh == DefaultMeasureUnitEnum.MG.value:
            dose = prescription_drug.dose
        else:
            if default_measure_unit_nh == DefaultMeasureUnitEnum.MG.value:
                if pd_attributes and pd_attributes.useWeight:
                    # need to implement conversion
                    return {
                        "auc_cg": None,
                        "auc_ckd": None,
                        "missing_cg": "weight_conversion",
                        "missing_ckd": "weight_conversion",
                    }

                # computed live: doseconv is the outlier score key, not a dose
                dose = self.get_converted_dose(pd)

        if not dose:
            return {
                "auc_cg": None,
                "auc_ckd": None,
                "missing_cg": "dose",
                "missing_ckd": "dose",
            }

        missing_cg = None
        missing_ckd = None
        auc_cg = None
        auc_ckd = None

        if exam_cg_value:
            auc_cg = round(dose / (exam_cg_value + 25), 2)
        else:
            missing_cg = "no_cg_exam"

        if exam_ckd21_value:
            bs_weight = numberutils.none2zero(self.exams.get("weight"))
            bs_height = numberutils.none2zero(self.exams.get("height"))

            if bs_weight > 0 and bs_height > 0:
                body_surface = math.sqrt((bs_weight * bs_height) / 3600)
                auc_ckd = round(dose / (exam_ckd21_value * body_surface / 1.73 + 25), 2)
            else:
                missing_ckd = "weight_height"
        else:
            missing_ckd = "no_ckd21_exam"

        return {
            "auc_cg": auc_cg,
            "auc_ckd": auc_ckd,
            "missing_cg": missing_cg,
            "missing_ckd": missing_ckd,
        }

    @staticmethod
    def get_converted_dose(pd):
        """The item's dose in the drug's default unit
        (prescriptionutils.get_converted_dose), None without a factor for a
        unit other than the default one. Prescribed in the default unit (the
        same id or unidademedida_nh) it needs no factor: unidadeconverte may
        have no row for it."""
        prescription_drug = pd[0]
        drug_attributes = pd[6]
        convert_factor = pd.measure_unit_convert_factor
        if not convert_factor and prescriptionutils.is_same_unit(
            unit=prescription_drug.idMeasureUnit,
            default_unit=drug_attributes.idMeasureUnit if drug_attributes else None,
            unit_nh=pd.MeasureUnit.measureunit_nh if pd.MeasureUnit else None,
            default_unit_nh=pd.default_measure_unit_nh,
        ):
            convert_factor = 1

        return prescriptionutils.get_converted_dose(
            dose=prescription_drug.dose,
            convert_factor=convert_factor,
            doseconv=prescription_drug.doseconv,
            has_dose_ranges=bool(drug_attributes.division)
            if drug_attributes
            else False,
        )

    def get_solution_dose(self, pd):
        """Get solution dose for infusion calculations (always in ml)"""

        solution_unit = "ml"

        prescribed_unit = pd.MeasureUnit.measureunit_nh if pd.MeasureUnit else None
        default_unit = pd.default_measure_unit_nh
        dose = pd[0].dose
        # in the default unit; 0 without a factor: the total can't be told
        dose_conv = numberutils.none2zero(self.get_converted_dose(pd))
        measure_unit_solution_convert_factor = pd.measure_unit_solution_convert_factor

        if prescribed_unit == solution_unit:
            # dose is already in ml
            return dose

        if default_unit == solution_unit:
            # doseconv is in ml
            return dose_conv

        if measure_unit_solution_convert_factor and dose_conv:
            # need to convert dose to ml
            return dose_conv / measure_unit_solution_convert_factor

        return 0

    @staticmethod
    def is_excluded_from_total_volume(pd) -> bool:
        """Whether the item's substance (pd[11], None without one) is tagged
        no_unitconversion: the item is left out of the solution total volume"""
        substance = pd[11]
        return bool(
            substance
            and substance.tags
            and SubstanceTagEnum.NO_UNITCONVERSION.value in substance.tags
        )

    def getInfusionList(self):
        """Infusion info for total volume calculation. Keyed by solution group. Used in Solution Calculator.
        Items whose substance is tagged no_unitconversion neither add to totalVol
        nor disable it (is_excluded_from_total_volume), but a group with no
        other active item has no total to show: disableTotal"""
        result = {}
        priority_set = {}  # True once a "000"-suffix id item has set vol/amount for this key
        has_counted = {}  # an active item not tagged no_unitconversion is in totalVol
        has_excluded = {}  # an active item tagged no_unitconversion was left out

        for pd in self.drugList:
            if pd[0].solutionGroup or pd[0].cpoe_group:
                key = self.getInfusionKey(pd)

                if key not in result:
                    result[key] = {
                        "totalVol": 0,
                        "amount": 0,
                        "vol": 0,
                        "speed": 0,
                        "speedUnit": None,
                        "unit": "ml",
                        "disableTotal": False,
                    }
                    priority_set[key] = False
                    has_counted[key] = False
                    has_excluded[key] = False

                excluded_from_total = self.is_excluded_from_total_volume(pd)
                pd_dose = self.get_solution_dose(pd)

                if not pd_dose and not excluded_from_total:
                    # unable to calculate total volume due to dose unit conversion
                    # (or missing dose/doseconv, in which case pd_dose is None)
                    result[key]["disableTotal"] = True

                if not bool(pd[0].suspendedDate):
                    # ids ending in "000" are the main component of the solution
                    is_priority = str(pd[0].id).endswith("000")
                    should_update = is_priority or not priority_set[key]

                    if pd[6] and pd[6].amount and pd[6].amountUnit:
                        item_vol = pd_dose

                        if (
                            pd[2]
                            and pd[2].id.lower() != "ml"
                            and pd[2].id.lower() == pd[6].amountUnit.lower()
                        ):
                            if pd[0].dose is None:
                                # volume cannot be derived without a dose: leave it
                                # unknown and flag the total instead of guessing
                                if not excluded_from_total:
                                    result[key]["disableTotal"] = True
                                item_vol = 0
                            else:
                                item_vol = round(pd[0].dose / pd[6].amount, 5)

                        # a tagged item without a volume leaves the concentration
                        # to the other items: nothing would flag a vol of 0
                        if should_update and (item_vol or not excluded_from_total):
                            result[key]["vol"] = item_vol
                            result[key]["amount"] = pd[6].amount
                            result[key]["unit"] = pd[6].amountUnit
                            if is_priority:
                                priority_set[key] = True

                        pd_dose = item_vol  # always update for totalVol

                    if pd[6] and pd[6].amount and pd[6].amountUnit is None:
                        if should_update:
                            result[key]["vol"] = pd[6].amount
                            if is_priority:
                                priority_set[key] = True
                        pd_dose = pd[6].amount  # always update for totalVol

                    if pd[0].solutionDose and should_update:
                        result[key]["speed"] = pd[0].solutionDose

                    if pd[0].solutionUnit and should_update:
                        result[key]["speedUnit"] = pd[0].solutionUnit

                    if excluded_from_total:
                        has_excluded[key] = True
                        continue

                    has_counted[key] = True
                    result[key]["totalVol"] += pd_dose if pd_dose else 0
                    result[key]["totalVol"] = round(result[key]["totalVol"], 3)

        for key, infusion in result.items():
            if has_excluded[key] and not has_counted[key]:
                # every active item was left out: 0 ml would read as a total
                infusion["disableTotal"] = True

        return result

    # troca nome do medicamento do paciente
    @staticmethod
    def changeDrugName(pDrugs):
        result = []
        for p in pDrugs:
            if p["idDrug"] == "0":
                p["drug"] = p["time"]
            result.append(p)

        return result

    @staticmethod
    def infer_substance_ml(pDrugs):
        names = []
        for p in pDrugs:
            if p["idDrug"] == "0":
                names.append(p["drug"])

        substances = admin_ai_service.get_substance_by_drug_name(drug_names=names)

        result = []
        for p in pDrugs:
            if p["idDrug"] == "0":
                if p["drug"] in substances:
                    p["sctid_infer"] = substances[p["drug"]]

                result.append(p)
            else:
                result.append(p)

        return result

    @staticmethod
    def infer_substance_fuzzy(
        concilia_drugs, prescription_drugs, min_similarity_threshold=0.7
    ):
        """
        Match each drug in concilia_drugs with the best matching drug in prescription_drugs by name.
        Uses fuzzy string matching to find the most similar drug name.

        Args:
            concilia_drugs: List of dictionaries from conciliaList (pDrugs parameter)
            prescription_drugs: List of dictionaries from current prescription (current_prescription_drugs parameter)

        Returns:
            Updated concilia_drugs list with matched sctid from prescription_drugs
        """

        def get_similarity(name1, name2):
            """Calculate similarity ratio between two drug names (case-insensitive)"""
            if not name1 or not name2:
                return 0.0

            # Normalize strings: lowercase and strip whitespace
            name1_norm = stringutils.prepare_drug_name(name1)
            name2_norm = stringutils.prepare_drug_name(name2)

            return SequenceMatcher(None, name1_norm, name2_norm).ratio()

        # For each drug in concilia_drugs, find the best match in prescription_drugs
        for concilia_drug in concilia_drugs:
            if not concilia_drug.get("drug"):
                continue

            if concilia_drug.get("idDrug") != "0":
                concilia_drug["sctid_infer"] = (
                    str(concilia_drug["idSubstance"])
                    if concilia_drug.get("idSubstance", None)
                    else None
                )
                continue

            best_match = None
            best_similarity = 0.0

            # Find the best matching prescription drug by name
            for prescription_drug in prescription_drugs:
                if not prescription_drug.get("drug"):
                    continue

                similarity = get_similarity(
                    concilia_drug["drug"], prescription_drug["drug"]
                )

                if similarity > best_similarity:
                    best_similarity = similarity
                    best_match = prescription_drug

                similarity = get_similarity(
                    concilia_drug["drug"], prescription_drug["substance"]
                )

                if similarity > best_similarity:
                    best_similarity = similarity
                    best_match = prescription_drug

            # If a good match is found, copy the sctid (substance identifier)
            if best_match and best_similarity >= min_similarity_threshold:
                if best_match.get("sctid"):
                    concilia_drug["sctid_infer"] = best_match["sctid"]
                    concilia_drug["matched_drug"] = best_match["drug"]
                    concilia_drug["match_score"] = round(best_similarity, 2)

        return concilia_drugs

    @staticmethod
    def conciliaList(pDrugs, result=[]):
        for pd in pDrugs:
            existsDrug = next(
                (
                    d
                    for d in result
                    if d["idDrug"] == str(pd[0].idDrug)
                    and d["recommendation"] == pd[0].notes
                    and d["dose"] == pd[0].dose
                    and d["frequencyday"] == pd[0].frequency
                    and d["timeRaw"] == pd[0].interval
                ),
                False,
            )
            valid_sources = [
                DrugTypeEnum.DRUG.value,
                DrugTypeEnum.PROCEDURE.value,
                DrugTypeEnum.SOLUTION.value,
            ]
            if (
                not existsDrug
                and not bool(pd[0].suspendedDate)
                and pd[0].source in valid_sources
            ):
                idmeasureunit = pd[0].idMeasureUnit if pd[0].idMeasureUnit else ""
                idfrequency = pd[0].idFrequency if pd[0].idFrequency else ""

                result.append(
                    {
                        "idPrescription": str(pd[0].idPrescription),
                        "idPrescriptionDrug": str(pd[0].id),
                        "idDrug": str(pd[0].idDrug),
                        "drug": (
                            pd[1].name
                            if pd[1] is not None
                            else "Medicamento " + str(pd[0].idDrug)
                        ),
                        "dose": pd[0].dose,
                        "measureUnit": (
                            {"value": pd[2].id, "label": pd[2].description}
                            if pd[2]
                            else {"value": idmeasureunit, "label": idmeasureunit}
                        ),
                        "frequency": (
                            {"value": pd[3].id, "label": pd[3].description}
                            if pd[3]
                            else {"value": idfrequency, "label": idfrequency}
                        ),
                        "frequencyday": pd[0].frequency,
                        "time": prescriptionutils.timeValue(pd[0].interval),
                        "timeRaw": pd[0].interval,
                        "recommendation": pd[0].notes,
                        "sctid": str(pd.Substance.id) if pd.Substance else None,
                        "substance": pd.Substance.name if pd.Substance else None,
                        "idSubstanceClass": pd.Substance.idclass
                        if pd.Substance
                        else None,
                    }
                )

        return result

    @staticmethod
    def cpoeDrugs(drugs, idPrescription):
        for d in drugs:
            drugs[drugs.index(d)]["cpoe"] = d["idPrescription"]
            drugs[drugs.index(d)]["idPrescription"] = idPrescription

        return drugs

    @staticmethod
    def schedule_to_array(schedule):
        results = []

        if not schedule:
            return []

        for i in schedule:
            results.append([dateutils.to_iso(i[0]), dateutils.to_iso(i[1])])

        return sorted(
            results, key=lambda d: d[0] if d[0] != None else None, reverse=True
        )[:10]
