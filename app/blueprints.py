"""Blueprint registration.

This module imports and registers all Flask blueprints for the application.
"""

# Core routes
# Admin routes
from routes.admin.admin_drug import app_admin_drug
from routes.admin.admin_exam import app_admin_exam
from routes.admin.admin_integration import app_admin_integration
from routes.admin.admin_protocol import app_admin_protocol
from routes.admin.admin_report import app_admin_report
from routes.admin.admin_substance import app_admin_subs
from routes.admin.admin_tag import app_admin_tag
from routes.infection_control.infection_control import app_infection_control
from routes.authentication import app_auth
from routes.conciliation import app_conciliation
from routes.drugs import app_drugs
from routes.exams import app_exams
from routes.help_text import app_help_text
from routes.intervention import app_itrv
from routes.knowledge_base import app_knowledge_base
from routes.news import app_news
from routes.lists import app_lists
from routes.memory import app_mem
from routes.names import app_names
from routes.navigation import app_navigation
from routes.notes import app_note
from routes.outlier import app_out
from routes.outlier_generate import app_gen
from routes.patient import app_pat
from routes.prescription import app_pres
from routes.prescription_clinical_note import app_pres_clinical_note
from routes.prescription_crud import app_pres_crud
from routes.prescription_test_case import app_pres_test_case
from routes.protocol import app_protocol
from routes.public.certificate import app_certificate
from routes.public.getname_validation import app_getname_validation
from routes.public.segment_draft import app_segment_draft
from routes.queue import app_queue
from routes.schema_params import app_schema_params

# Regulation routes
from routes.regulation.regulation import app_regulation
from routes.reports.reports_config_rpt import app_rpt_config
from routes.reports.reports_consolidated import app_rpt_consolidated
from routes.reports.reports_culture import app_rpt_culture
from routes.reports.reports_custom import app_rpt_custom

# Report routes
from routes.reports.reports_drug_attributes import app_rpt_drug_attributes
from routes.reports.reports_exams import app_rpt_exams
from routes.reports.reports_general import app_rpt_general
from routes.reports.reports_integration import app_rpt_integration
from routes.reports.reports_prescription_history import app_rpt_prescription_history
from routes.reports.reports_regulation import app_rpt_regulation
from routes.segment import app_seg
from routes.static import app_stc
from routes.substance import app_sub
from routes.summary import app_summary
from routes.support import app_support
from routes.tag import app_tag
from routes.training import app_training
from routes.user import app_usr
from routes.user_admin import app_user_admin


def register_blueprints(app):
    """Register all application blueprints.

    Args:
        app: Flask application instance
    """
    # Core blueprints
    app.register_blueprint(app_auth)
    app.register_blueprint(app_out)
    app.register_blueprint(app_pres)
    app.register_blueprint(app_schema_params)
    app.register_blueprint(app_seg)
    app.register_blueprint(app_gen)
    app.register_blueprint(app_itrv)
    app.register_blueprint(app_stc)
    app.register_blueprint(app_sub)
    app.register_blueprint(app_mem)
    app.register_blueprint(app_pat)
    app.register_blueprint(app_usr)
    app.register_blueprint(app_note)
    app.register_blueprint(app_drugs)
    app.register_blueprint(app_names)
    app.register_blueprint(app_summary)
    app.register_blueprint(app_support)
    app.register_blueprint(app_conciliation)
    app.register_blueprint(app_tag)
    app.register_blueprint(app_protocol)
    app.register_blueprint(app_training)

    # Public blueprints: no login (routes/public/, @public_endpoint, /public/)
    app.register_blueprint(app_certificate)
    app.register_blueprint(app_getname_validation)
    app.register_blueprint(app_segment_draft)
    app.register_blueprint(app_knowledge_base)
    app.register_blueprint(app_news)
    app.register_blueprint(app_exams)
    app.register_blueprint(app_lists)
    app.register_blueprint(app_queue)
    app.register_blueprint(app_navigation)
    app.register_blueprint(app_user_admin)
    app.register_blueprint(app_pres_crud)
    app.register_blueprint(app_pres_test_case)
    app.register_blueprint(app_pres_clinical_note)
    app.register_blueprint(app_help_text)
    app.register_blueprint(app_infection_control)

    # Admin blueprints
    app.register_blueprint(app_admin_drug)
    app.register_blueprint(app_admin_integration)
    app.register_blueprint(app_admin_exam)
    app.register_blueprint(app_admin_subs)
    app.register_blueprint(app_admin_tag)
    app.register_blueprint(app_admin_protocol)
    app.register_blueprint(app_admin_report)

    # Report blueprints
    app.register_blueprint(app_rpt_general)
    app.register_blueprint(app_rpt_culture)
    app.register_blueprint(app_rpt_drug_attributes)
    app.register_blueprint(app_rpt_config)
    app.register_blueprint(app_rpt_prescription_history)
    app.register_blueprint(app_rpt_exams)
    app.register_blueprint(app_rpt_integration)
    app.register_blueprint(app_rpt_regulation)
    app.register_blueprint(app_rpt_custom)
    app.register_blueprint(app_rpt_consolidated)

    # Regulation blueprints
    app.register_blueprint(app_regulation)
