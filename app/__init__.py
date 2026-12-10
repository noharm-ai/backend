"""Application factory.

This module contains the Flask application factory that creates
and configures the Flask application instance.
"""

import os

from flask import Flask

# Import only extensions and config at module level to avoid circular imports
from .extensions import cors, db, jwt, mail
from .flask_config import app_secrets_config, database_config, get_config

# Set timezone
os.environ["TZ"] = "America/Sao_Paulo"


def create_app(config_name=None):
    """Application factory for creating Flask app instances.

    Args:
        config_name: Optional config name ('development', 'production', 'test').
                    If None, uses environment from Config.ENV.

    Returns:
        Configured Flask application instance
    """
    # Import these inside the function to avoid circular imports
    # (blueprints import routes, routes import decorators, decorators import models)
    from .blueprints import register_blueprints
    from .handlers import register_handlers
    from .logging_config import configure_logging
    from .security import configure_security_headers

    # Create Flask app
    app = Flask(__name__)

    # Load configuration
    config_class = get_config(config_name)
    app.config.from_object(config_class)
    app.config.update(database_config(config_class))
    # before the extensions: JWT and Mail read their secrets on init
    app.config.update(app_secrets_config(config_class))

    # Initialize extensions
    db.init_app(app)
    jwt.init_app(app)
    mail.init_app(app)
    cors.init_app(
        app,
        origins=app.config["CORS_ORIGINS"],
        supports_credentials=app.config["CORS_SUPPORTS_CREDENTIALS"],
        # lets the frontend read how long to wait after a 429
        expose_headers=["Retry-After"],
    )

    # Configure logging
    configure_logging()

    # Register blueprints
    register_blueprints(app)

    # Register handlers (error handlers and utility endpoints)
    register_handlers(app)

    # Configure security headers
    configure_security_headers(app)

    return app
