from enum import Enum


class MemoryEnum(Enum):
    PRESMED_FORM = "presmed-form"
    OAUTH_CONFIG = "oauth-config"
    OAUTH_KEYS = "oauth-keys"
    FEATURES = "features"
    ADMISSION_REPORTS = "admission-reports"
    ADMISSION_REPORTS_INTERNAL = "admission-reports-internal"
    REPORTS = "reports"
    REPORTS_INTERNAL = "reports-internal"
    GETNAME = "getnameurl"
    SUMMARY_CONFIG = "summary-config"
    MAP_TUBE = "map-tube"
    MAP_IV = "map-iv"
    MAP_ROUTES = "map-routes"
    MAP_ORIGIN_DRUG = "map-origin-drug"
    MAP_ORIGIN_SOLUTION = "map-origin-solution"
    MAP_ORIGIN_PROCEDURE = "map-origin-procedure"
    MAP_ORIGIN_DIET = "map-origin-diet"
    MAP_ORIGIN_MATERIAL = "map-origin-material"
    MAP_ORIGIN_CUSTOM = "map-origin-custom"
    MAP_SCHEDULES_FASTING = "map-schedules-fasting"
    MAP_SCHEDULES = "map-schedules"
    CUSTOM_FORMS = "custom-forms"
    TRANSCRIPTION_FIELDS = "transcription-fields"
    TRANSCRIPTION_REMOVE_FIELDS = "transcription-remove-fields"
    # the infection control exam trigger rules (models/infection_control_config.py)
    INFECTION_CONTROL_EXAM_TRIGGERS = "infection-control-exam-triggers"
    # the antimicrobials whose courses need no infection control review
    # (models/infection_control_config.py, ReviewExceptionsData)
    INFECTION_CONTROL_REVIEW_EXCEPTIONS = "infection-control-review-exceptions"
    INFECTION_CONTROL_REVIEW_EXCEPTIONS_PREVIOUS = (
        "infection-control-review-exceptions-previous"
    )
    INFECTION_CONTROL_TIMELINE_EXAMS = "infection-control-timeline-exams"
    INFECTION_CONTROL_TIMELINE_EXAMS_PREVIOUS = (
        "infection-control-timeline-exams-previous"
    )
    # whether each fixed trigger of a drug evaluation (expiry, posology,
    # culture) starts on in a new evaluation (TriggerDefaultsData)
    INFECTION_CONTROL_TRIGGER_DEFAULTS = "infection-control-trigger-defaults"
    INFECTION_CONTROL_TRIGGER_DEFAULTS_PREVIOUS = (
        "infection-control-trigger-defaults-previous"
    )
    # the schema params (models/schema_params.py): written only by admin
    SCHEMA_PARAMS = "schema-params"


class GlobalMemoryEnum(Enum):
    """Enum: global memory kinds"""

    SUMMARY_CONFIG = "summary-config"
    FEATURE_FLAGS = "feature-flags"
    N0_AGENT = "n0-agent"
    USER_KB = "user-kb"
    KB_SEARCH = "kb-search"
    NAV_SOAP_CONFIG = "nav-soap-config"
    NAV_SOAP_CONFIG_V2 = "nav-soap-config-v2"


class NoHarmENV(Enum):
    TEST = "test"
    DEVELOPMENT = "development"
    STAGING = "staging"
    PRODUCTION = "production"


class IntegrationStatusEnum(Enum):
    INTEGRATION = 0
    PRODUCTION = 1
    CANCELED = 2


class FeatureEnum(Enum):
    """System features"""

    PRIMARY_CARE = "PRIMARYCARE"
    OAUTH = "OAUTH"
    LOCK_CHECKED_PRESCRIPTION = "LOCK_CHECKED_PRESCRIPTION"
    DISABLE_SOLUTION_TAB = "DISABLE_SOLUTION_TAB"
    PATIENT_REVISION = "PATIENT_REVISION"
    INTERVENTION_V2 = "INTERVENTION_V2"
    AUTHORIZATION_SEGMENT = "AUTHORIZATION_SEGMENT"
    CONCILIATION = "CONCILIATION"
    CONCILIATION_EDIT = "CONCILIATION_EDIT"
    DISABLE_CPOE = "DISABLE_CPOE"
    STAGING_ACCESS = "STAGING_ACCESS"
    AUTOMATIC_CHECK_IF_NOT_VALIDATED_ITENS = "AUTOMATIC_CHECK_IF_NOT_VALIDATED_ITENS"
    # prescalc checks an individual prescription that only has diets
    AUTOMATIC_CHECK_DIET_ONLY = "AUTOMATIC_CHECK_DIET_ONLY"
    # prescalc checks an individual prescription whose drugs, solutions and
    # procedures are all white list (linhabranca)
    AUTOMATIC_CHECK_WHITELIST_ONLY = "AUTOMATIC_CHECK_WHITELIST_ONLY"
    REGULATION = "REGULATION"
    PATIENT_DAY_OUTPATIENT_FLOW = "PATIENT_DAY_OUTPATIENT_FLOW"
    # when schema is mixed (cpoe and non-cpoe segments), ignore non-cpoe segments in CPOE view
    IGNORE_NON_CPOE_SEGMENTS = "IGNORE_NON_CPOE_SEGMENTS"
    HIDE_NAMES = "HIDE_NAMES"
    DISABLE_GETNAME = "DISABLE_GETNAME"
    DISCHARGE_SUMMARY = "DISCHARGE_SUMMARY"
    # driven by the FEATURE_USER_ONBOARDING env var, not by the schema config
    USER_ONBOARDING = "USER_ONBOARDING"
    MULTI_CLINICAL_NOTES = "MULTI_CLINICAL_NOTES"
    # the culture card and the culture alerts; depends on the antibiogram
    # integration, so it is enabled per schema
    CULTURE = "CULTURE"
    # infection control follow-up pages and reviews (ci_* tables);
    INFECTION_CONTROL = "INFECTION_CONTROL"
    # only what the infection control report's DOT/LOT needs: prescalc follows
    # the admissions and a nightly run keeps their summary, without reasons,
    # reviews or worklist (InfectionControlModeEnum.LITE). INFECTION_CONTROL wins
    INFECTION_CONTROL_LITE = "INFECTION_CONTROL_LITE"
    # maintainers create test case prescriptions (POST /prescriptions/test-case);
    # only in a schema they alone use, never a hospital's
    PRESCRIPTION_TEST_CASE = "PRESCRIPTION_TEST_CASE"


class PrescriptionAuditTypeEnum(Enum):
    """Prescription audit event types"""

    CHECK = 1
    UNCHECK = 2
    REVISION = 3
    UNDO_REVISION = 4
    INTEGRATION_CLINICAL_NOTES = 5
    INTEGRATION_PRESCRIPTION_RELEASE = 6
    UPSERT_CLINICAL_NOTES = 7
    CREATE_AGG = 8
    ERROR_INTEGRATION_PRESCRIPTION_RELEASE = 9
    INTEGRATION_INTERVENTION = 10
    ERROR_INTEGRATION_CLINICAL_NOTES = 11
    INTEGRATION_PRESCRIPTION_RELEASE_STEP2 = 12


class PrescriptionDrugAuditTypeEnum(Enum):
    PROCESSED = 1
    UPSERT = 2
    INTEGRATION_PRESCRIPTION_DRUG_RELEASE = 3


class PrescriptionReviewTypeEnum(Enum):
    PENDING = 0
    REVIEWED = 1


class DrugTypeEnum(Enum):
    DRUG = "Medicamentos"
    SOLUTION = "Soluções"
    PROCEDURE = "Proced/Exames"
    DIET = "Dietas"
    MATERIAL = "Materiais"


class ReportEnum(Enum):
    RPT_BIND = "report"
    RPT_PATIENT_DAY = "PATIENT_DAY"
    RPT_PRESCRIPTION = "PRESCRIPTION"
    RPT_INTERVENTION = "INTERVENTION"
    RPT_PRESCRIPTION_AUDIT = "PRESCRIPTION_AUDIT"
    RPT_ECONOMY = "ECONOMY"


class InterventionEconomyTypeEnum(Enum):
    SUSPENSION = 1
    SUBSTITUTION = 2
    CUSTOM = 3


class InterventionReasonRelationTypeEnum(Enum):
    """Whether an intervention reason relates the drug to others (motivointervencao.tp_relacao)"""

    DO_NOT_APPLY = 0
    OPTIONAL = 1
    REQUIRED = 2


class InterventionOriginEnum(Enum):
    """Where an intervention was registered outside the prescription screening
    (intervencao.tp_origem); null for the screening"""

    INFECTION_CONTROL = 1


class InterventionStatusEnum(Enum):
    PENDING = "s"
    REMOVED = "0"


class UserAuditTypeEnum(Enum):
    LOGIN = 1
    CREATE = 2
    UPDATE = 3
    FORGOT_PASSWORD = 4
    UPDATE_PASSWORD = 5
    REMOVE_CLINICAL_NOTE_ANNOTATION = 6


class UserAttributeEnum(Enum):
    # the presence of an ONBOARDING row also marks the user as a "new user", which
    # is what TrainingAudienceEnum.NEW_USERS targets (usuario has no created_at)
    ONBOARDING = "onboarding"


class UserOnboardingStatusEnum(Enum):
    # users without the onboarding attribute row are exempt
    PENDING = "pending"
    ONBOARDED = "onboarded"


class TrainingScopeEnum(Enum):
    """Which schemas a training module applies to"""

    GLOBAL = "global"
    # only schemas with a treinamento_esquema row: no rows means no schema, so
    # removing the last one hides the module instead of promoting it to global
    SCHEMAS = "schemas"


class TrainingAudienceEnum(Enum):
    """Which users a mandatory training module is mandatory for"""

    ALL = "all"
    NEW_USERS = "new_users"


class DrugAlertTypeEnum(Enum):
    KIDNEY = "kidney"
    LIVER = "liver"
    PLATELETS = "platelets"
    ELDERLY = "elderly"
    TUBE = "tube"
    ALLERGY = "allergy"
    MAX_TIME = "maxTime"
    MAX_DOSE = "maxDose"
    MAX_DOSE_PLUS = "maxDosePlus"
    IRA = "ira"
    PREGNANT = "pregnant"
    LACTATING = "lactating"
    FASTING = "fasting"
    PROTOCOL = "protocol"
    CULTURE_RESISTANT = "cultureResistant"
    CULTURE_RESISTANT_CLASS = "cultureResistantClass"


class DrugAlertLevelEnum(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class DrugAttributesAuditTypeEnum(Enum):
    UPSERT = 1
    UPSERT_BEFORE_GEN_SCORE = 2
    UPSERT_UPDATE_SUBSTANCE = 3
    INSERT_FROM_REFERENCE = 4
    COPY_FROM_REFERENCE = 5
    SET_DIVISION_RANGE = 6
    DOSE_MAX_UPDATE = 7


class PatientAuditTypeEnum(Enum):
    UPSERT = 1
    OBSERVATION_RECORD = 2
    NAVIGATION_IA_ELEGIBILITY = 3


class PatientConciliationStatusEnum(Enum):
    PENDING = 0
    CREATED = 1


class AppFeatureFlagEnum(Enum):
    REDIS_CACHE = "redisCache"
    REDIS_CACHE_EXAMS = "redisCacheExams"
    REDIS_CACHE_EXAMS_HYBRID = "redisCacheExamsHybrid"


class FrequencyEnum(Enum):
    SN = 33
    ACM = 44
    CONT = 55
    NOW = 66
    UNDEFINED = 99


class RegulationAction(Enum):
    UPDATE_STAGE = 1
    SCHEDULE = 2
    SCHEDULE_TRANSPORT = 3
    SCHEDULE_EXTERNAL = 4
    UPDATE_TYPE = 5
    UPDATE_RISK = 6
    UNDO_SCHEDULE = 7
    UNDO_TRANSPORTATION_SCHEDULE = 8


class SegmentTypeEnum(Enum):
    ADULT = 1
    PEDIATRIC = 2


class DefaultMeasureUnitEnum(Enum):
    MG = "mg"
    ML = "ml"
    MCG = "mcg"
    UI = "UI"
    UN = "un"


class SubstanceTagEnum(Enum):
    ANTIMICRO = "antimicro"
    SURVEILLANCE = "surveillance"
    CONTROLLED = "controlled"
    DIALYZABLE = "dialyzable"
    FASTING = "fasting"
    PIM = "pim"
    NOT_STANDARDIZED = "not_standardized"
    CHEMOTERAPY = "chemoterapy"
    NOT_VALIDATED = "not_validated"
    TUBE = "tube"
    NO_DOSEMAX = "no_dosemax"
    # never raises the allergy alert nor the cross reactivity alert, for every
    # client (alert_service.is_allergy_alert_disabled)
    NO_ALLERGY_ALERT = "no_allergy_alert"
    # left out of the solution total volume (DrugList.getInfusionList): its dose
    # is not converted to ml, so it neither adds to the total nor disables it.
    # Only the total volume: missingConvertFactor and the dose alerts are as before
    NO_UNITCONVERSION = "no_unitconversion"


class TagTypeEnum(Enum):
    """Enum: tag types"""

    PATIENT = 1
    PATIENT_NAVIGATION = 2  # exclusive for navigator role


class ProtocolTypeEnum(Enum):
    """Enum: protocol types"""

    PRESCRIPTION_AGG = 1
    PRESCRIPTION_INDIVIDUAL = 2
    PRESCRIPTION_ALL = 3
    PRESCRIPTION_ITEM = 4


class ProtocolStatusTypeEnum(Enum):
    """Enum: protocol status types"""

    INACTIVE = 0
    ACTIVE = 1
    STAGING = 2


class ProtocolVariableFieldEnum(Enum):
    """Enum: protocol fields"""

    SUBSTANCE = "substance"
    ID_DRUG = "idDrug"
    DRUG_CLASS = "class"
    ROUTE = "route"
    EXAM = "exam"
    EXAM_REF = "exam_ref"
    AGE = "age"
    WEIGHT = "weight"
    IMC = "imc"
    ID_DEPARTMENT = "idDepartment"
    ID_SEGMENT = "idSegment"
    COMBINATION = "combination"
    ADMISSION_TIME = "admissionTime"
    ST_CONCILIA = "stConcilia"
    CN_STATS = "cn_stats"
    ID_ICD = "idIcd"
    DISCHARGE_REASON = "dischargeReason"
    SEGMENT_TYPE = "segmentType"
    INSURANCE = "insurance"
    TAGS = "tags"
    ADMISSION_NUMBER = "admissionNumber"
    CULTURE_RELEASE_TIME = "cultureReleaseTime"


class SchemaConfigAuditTypeEnum(Enum):
    """Enum: schema_config audit records type"""

    CREATE = 1
    UPDATE = 2
    GETNAME_DNS = 3
    SECURITY_GROUP = 4
    USER_SECURITY_GROUP = 5
    # 6-11 are written by the admin project (same table): keep in step with its
    # SchemaConfigAuditTypeEnum so a code is never reused for something else
    CENTRAL_SECRETS = 6
    CENTRAL_VPN = 7
    AWS_ACCESS_KEY = 8
    NOHARM_DB_USER = 9
    # the schema params (memoria `schema-params`; noharm-store until the move,
    # hence the name) of the schema (extra.section names the section changed)
    STORE_SCHEMA_PARAMS = 10
    # written by the admin project (Gerar Scores): a segment's items linked to
    # its new scores
    SCORE_LINK = 11
    # the getname validation link (the admin writes the link row) and the runs
    # of the public validation page (written here: getname_validation_service);
    # see docs/agents/getname-validation.md
    GETNAME_VALIDATION = 12
    # the segment draft link (the admin writes the link row and applies or
    # discards a draft) and the drafts the public page saves (written here:
    # segment_draft_service); see docs/agents/segment-draft.md
    SEGMENT_DRAFT = 13


class InterventionAuditEnum(Enum):
    """Enum: intervencao_audit records type"""

    UPDATE = 1
    CREATE = 2
    INTEGRATION_INTERVENTION = 3


class PrescriptionDrugPeriodTypeEnum(Enum):
    """Enum: PrescriptionDrug.tp_period"""

    CALCULATED = 1
    FROM_ORIGIN = 2


class RegulationIndicatorReportEnum(Enum):
    """Enum: RegulationIndicatorReport"""

    HPV_VACCINE = "HPV_VACCINE"
    HPV_EXAM = "HPV_EXAM"
    SEXUAL_ATTENTION_APPOINTMENT = "SEXUAL_ATTENTION_APPOINTMENT"
    MAMMOGRAM_EXAM = "MAMMOGRAM_EXAM"
    GESTATIONAL_APPOINTMENT = "GESTATIONAL_APPOINTMENT"
    SEVEN_GESTATIONAL_APPOINTMENTS = "SEVEN_GESTATIONAL_APPOINTMENTS"
    GESTATIONAL_PRESSURE_MEASUREMENTS = "GESTATIONAL_PRESSURE_MEASUREMENTS"
    GESTATIONAL_WEIGHT_HEIGHT_MEASUREMENTS = "GESTATIONAL_WEIGHT_HEIGHT_MEASUREMENTS"


class ReportStatusEnum(Enum):
    """Enum: Report.tp_status"""

    NOT_PROCESSED = 0
    PROCESSED = 1
    PROCESSING = 2
    ERROR = 3
    EMPTY = 4


class ReportTypeEnum(Enum):
    """Enum: Report.tp_relatorio"""

    CUSTOM = 1


class TpPepEnum(Enum):
    """Enum: PEP types"""

    AGHU = "AGHU"
    AGHUSE = "AGHUSE"
    ARS_VITAE = "ARS_VITAE"
    DGS = "DGS"
    ERP_SMART_HEALTH = "ERP_SMART_HEALTH"
    GESTHOS = "GESTHOS"
    G_HOSP = "G_HOSP"
    IW = "IW"
    JME = "JME"
    NAVEGACAO = "NAVEGACAO"
    MICROMED = "MICROMED"
    MV = "MV"
    PEC = "PEC"
    PROPRIO = "PROPRIO"
    SALUX = "SALUX"
    SIHO = "SIHO"
    SYSTEMA = "SYSTEMA"
    TASY = "TASY"
    TASY_CPOE = "TASY_CPOE"
    VITAI = "VITAI"
    WARELINE = "WARELINE"


class CultureResultTypeEnum(Enum):
    """Enum: antibiogram result type (culture)"""

    RESISTANT = "R"
    SUSCEPTIBLE = "S"
    UNKNOWN = "U"


class AntimicrobialLevelEnum(Enum):
    """Enum: AWaRe classification of an antimicrobial (substancia.tp_nivel_atb)

    How aggressive the antimicrobial is, from the WHO AWaRe groups. The culture
    card states it next to the drug (features/culture): Access is the least
    aggressive, Reserve the one kept for last resort. Not recommended is a
    group apart: the antimicrobials whose use WHO advises against.
    """

    ACCESS = 1
    WATCH = 2
    RESERVE = 3
    NOT_RECOMMENDED = 4


class AllergyRecordStatusEnum(Enum):
    """Enum: what the patient's allergy records (alergia) say of a prescribed
    item (alert_service.get_allergy_record_status)

    Active when an active record of the item exists, inactive when its records
    were all inactivated. No record of the item has no status: the item's flag
    (presmed.alergia) stands.
    """

    ACTIVE = "active"
    INACTIVE = "inactive"


class PrescriptionClinicalNoteStatusEnum(Enum):
    PENDING = 0
    SENT = 1
    ERROR = 2


class InfectionControlStatusEnum(Enum):
    """Enum: infection control status of an admission (ci_atendimento.tp_status)

    Pending while it has at least one open reason (ci_pendencia), revised when
    none is left, closed when no antimicrobial is running anymore.
    """

    PENDING = 1
    REVISED = 2
    CLOSED = 3


class InfectionControlModeEnum(Enum):
    """Enum: how far the infection control runs in a schema (its features)

    FULL (INFECTION_CONTROL) is the follow-up with reasons, reviews and the
    worklist; LITE (INFECTION_CONTROL_LITE alone) keeps only the records and
    their summary, which the report's DOT/LOT reads.
    """

    FULL = "full"
    LITE = "lite"


class InfectionControlOriginEnum(Enum):
    """Enum: what created an infection control record (tp_origem)"""

    PRESCALC = 1
    JOB = 2
    BACKFILL = 3
    REVIEW = 4
    # started by hand from the infection control page
    MANUAL = 5


class InfectionControlPendingTypeEnum(Enum):
    """Enum: why an admission is pending (ci_pendencia.tp_pendencia)"""

    NEVER_REVIEWED = 1
    # an antimicrobial course without an active evaluation
    NO_EVALUATION = 2
    # the evaluation of a course reached its valid-until date (a trigger the
    # evaluation opts into)
    EXPIRED = 3
    # the infectologist's scheduled review date arrived
    SCHEDULED_DATE = 4
    ALERT_FIRED = 5
    # the posology of a course changed from the one its evaluation judged (a
    # trigger the evaluation opts into)
    POSOLOGY_CHANGED = 6
    # an exam result met an exam trigger rule the evaluation turned on
    # (models/infection_control_config.py)
    EXAM_RESULT = 7
    # a culture result was released after the evaluation (a trigger the
    # evaluation opts into, culture_trigger_service)
    CULTURE_RESULT = 8


class InfectionControlResolutionEnum(Enum):
    """Enum: how a pending reason was resolved (ci_pendencia.tp_resolucao)"""

    EVALUATED = 1
    REVIEW_SAVED = 2
    DISMISSED = 3
    DRUG_NO_LONGER_ACTIVE = 4
    DISCHARGE = 5
    # the drug was put on the schema's review exceptions while the reason was
    # open (or every running drug is exempt, for the admission's own reasons)
    NOT_REQUIRED = 6


class AntimicrobialEvaluationStatusEnum(Enum):
    """Enum: status of an antimicrobial evaluation (ci_avaliacao_atm.tp_status)"""

    ACTIVE = 1
    SUPERSEDED = 2
    CLOSED = 3


class AntimicrobialEvaluationClosingEnum(Enum):
    """Enum: why an antimicrobial evaluation stopped being active (ci_avaliacao_atm.tp_encerramento)"""

    SUPERSEDED = 1
    COURSE_ENDED = 2
    DISCHARGE = 3
    # recorded for a period over before the evaluation in force started: it
    # goes straight to the history and leaves that one in force
    RETROACTIVE = 4


class AntimicrobialTreatmentTypeEnum(Enum):
    """Enum: why an antimicrobial is given, as judged in an evaluation (ci_avaliacao_atm.tp_tratamento)"""

    # before the agent is known, by the likely ones of the infection
    EMPIRICAL = 1
    # directed by a culture result (agent and antibiogram)
    CULTURE_GUIDED = 2
    # to prevent the infection of a surgery
    SURGICAL_PROPHYLAXIS = 3
    # to prevent an infection outside surgery (e.g. neutropenia, exposure)
    MEDICAL_PROPHYLAXIS = 4
    # directed at the known or most likely agent of the infection
    DIRECTED = 5

    @classmethod
    def prophylaxis(cls) -> set[int]:
        """Treatment types given to prevent an infection: no focus is required"""
        return {cls.SURGICAL_PROPHYLAXIS.value, cls.MEDICAL_PROPHYLAXIS.value}


class InfectionFocusEnum(Enum):
    """Enum: an infection focus an antimicrobial is given for, as judged in an evaluation (ci_avaliacao_atm.tp_focos_infeccao, one or more)"""

    # lower respiratory tract: pneumonia, tracheobronchitis
    RESPIRATORY = 1
    # upper respiratory tract: sinusitis, otitis, pharyngitis
    UPPER_RESPIRATORY = 2
    URINARY = 3
    # intra-abdominal: peritonitis, abscess, biliary tract
    ABDOMINAL = 4
    # gastrointestinal: infectious diarrhea, C. difficile
    GASTROINTESTINAL = 5
    SKIN_SOFT_TISSUE = 6
    BONE_JOINT = 7
    # primary or catheter-related bloodstream infection
    BLOODSTREAM = 8
    CENTRAL_NERVOUS_SYSTEM = 9
    # endocarditis, vascular graft or device
    CARDIOVASCULAR = 10
    SURGICAL_SITE = 11
    GYNECOLOGIC_OBSTETRIC = 12
    FEBRILE_NEUTROPENIA = 13
    # sepsis whose focus is not known
    UNKNOWN = 14
    OTHER = 15


class AdmissionQueueEnum(Enum):
    """Enum: the consumer of an admission queue (fila_atendimento.tp_fila), see
    admission_queue_service"""

    # the light infection control run (infection_control_job_service)
    INFECTION_CONTROL = 1


class AdmissionQueueReasonEnum(Enum):
    """Enum: what queued an admission (fila_atendimento.motivos)"""

    PRESCALC = "prescalc"
    # new results of an exam an evaluation watches, cached by the exams cache
    # job of backend-private (which writes the queue itself)
    EXAMS_CACHE = "exams_cache"
    # new culture results of a patient whose evaluation watches cultures, fed
    # to the DynamoDB culture summary by the culture cache job of
    # backend-private (which writes the queue itself)
    CULTURE_CACHE = "culture_cache"
    # the schema's review exceptions changed a drug the admission is running
    REVIEW_EXCEPTIONS = "review_exceptions"


class RateLimitBudgetEnum(Enum):
    """Enum: the request budget a route counts against (rate_limit_service).

    Each budget has its own limit of requests per user per minute, and a route
    counts against exactly one of them.
    """

    # every route that names no other budget
    DEFAULT = "default"
    # frontend actions that send one request per item of a list
    BULK = "bulk"
    # routes called by the integration of a hospital system, not by a person
    INTEGRATION = "integration"
    # the /names routes: the frontend resolves the patient names of a list
    # with one request per patient (or per batch), apart from the other routes
    NAMES = "names"
