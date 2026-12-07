import os
from pathlib import Path
from dotenv import load_dotenv
from flask import Flask
from werkzeug.middleware.proxy_fix import ProxyFix
from .config import load_config
from .extensions import db, migrate, login_manager
from .routes.auth import auth_bp
from .routes.auth import auth_blp
from .routes.conversations import conv_bp
from .routes.provider import provider_bp
from .routes.admin import admin_bp
from .routes.chat_windows import window_bp
from .routes.reports import reports_bp
from .routes.safety_plan import safety_bp
from .routes.media import media_bp
from .routes.participant import participant_bp
from .routes.speakers import speakers_bp
from .routes.guides import guides_bp
from .routes.study_pages import study_pages_bp
from .routes.study import study_bp
from flask_smorest import Api

# The release this code is (CHANGELOG.md; tests/test_version.py keeps the two in step).
__version__ = "0.9.0"

# Load variables from .env - use explicit path to ensure it's found
# Get the project root directory (two levels up from this file)
project_root = Path(__file__).parent.parent
env_path = project_root / '.env'
if not env_path.exists():
    print(f"WARNING: .env file not found at {env_path}")
else:
    load_dotenv(dotenv_path=env_path)
    print(f"✓ Loaded environment variables from {env_path}")

def create_app():
    app = Flask(__name__, template_folder="../templates", static_folder="../static")

    # All environment-driven settings; raises ConfigError if production is misconfigured.
    app.config.update(load_config())
    # Largest request body accepted (image uploads are the biggest, at 10 MB).
    # Video will upload straight to storage, not through the app.
    app.config["MAX_CONTENT_LENGTH"] = 12 * 1024 * 1024

    # Trust X-Forwarded-For/-Proto/-Host from the configured number of proxies,
    # so HTTPS is detected and request.remote_addr is the client, not the proxy.
    hops = app.config["CLOZE_PROXY_HOPS"]
    if hops:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    app.config.update(
        API_TITLE="My API",
        API_VERSION="v1",
        OPENAPI_VERSION="3.0.3",
        # API docs (/docs, /openapi.json) for development only: in production
        # they would list the API to anyone, signed in or not.
        OPENAPI_URL_PREFIX=None if app.config["PRODUCTION"] else "/",
        OPENAPI_SWAGGER_UI_PATH="/docs",
        OPENAPI_SWAGGER_UI_URL="https://cdn.jsdelivr.net/npm/swagger-ui-dist/"
    )
    api = Api(app)

    # CSRF protection for JSON API endpoints
    # Reject state-changing requests without application/json content type.
    # Browsers won't send cross-origin JSON without a CORS preflight,
    # which we don't allow, so this blocks cross-site request forgery.
    @app.before_request
    def csrf_protect():
        from flask import request, abort
        if request.method in ('POST', 'PUT', 'DELETE', 'PATCH'):
            # Skip for non-API routes (form-based pages) and logout
            if request.path.startswith('/api/'):
                # The media type alone, lowercased: matching substrings of the
                # raw header let "MULTIPART/FORM-DATA; x=application/json" through.
                mimetype = request.mimetype
                if mimetype == 'multipart/form-data':
                    # Unlike JSON, another site can submit a multipart form
                    # without a CORS preflight, so these requests must also
                    # carry a header that only our own pages' fetch() calls add.
                    if request.headers.get('X-Requested-With') != 'fetch':
                        abort(415)
                elif mimetype != 'application/json':
                    abort(415)

    # Security headers
    @app.after_request
    def set_security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        if app.config["PRODUCTION"]:
            response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
        return response

    # Init extensions
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"

    # User loader
    from .models.core import User
    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    # Blueprints
    api.register_blueprint(auth_blp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(conv_bp)
    app.register_blueprint(provider_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(window_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(safety_bp)
    app.register_blueprint(media_bp)
    app.register_blueprint(participant_bp)
    app.register_blueprint(speakers_bp)
    app.register_blueprint(guides_bp)
    app.register_blueprint(study_pages_bp)
    app.register_blueprint(study_bp)

    # Error pages. A page's fetch() can't read an error page, so an /api/
    # request gets the reason as JSON ({"error": ...}) instead: a page then
    # says what happened, not just that something failed.
    from flask import jsonify as _json, redirect as _redirect, render_template as _rt, request as _request
    from flask_login import login_url as _login_url

    API_ERRORS = {
        401: "You're signed out. Sign in again, then try once more.",
        403: ("Your account can't do this. If you signed in as someone else in another tab, "
              "sign in again here and reload the page."),
        404: "That wasn't found.",
        405: "That isn't something this address does.",
        413: "That's too large to send.",
        415: "This wasn't sent the way Cloze expects. Reload the page and try again.",
        500: "Something went wrong on Cloze's side. Try again in a moment.",
    }

    def _api_error(status):
        return _json({"error": API_ERRORS[status]}), status

    def _is_api():
        return _request.path.startswith('/api/')

    @app.errorhandler(403)
    def forbidden(e):
        return _api_error(403) if _is_api() else (_rt('403.html'), 403)

    @app.errorhandler(404)
    def not_found(e):
        return _api_error(404) if _is_api() else (_rt('404.html'), 404)

    @app.errorhandler(500)
    def server_error(e):
        return _api_error(500) if _is_api() else (_rt('500.html'), 500)

    for status in (401, 405, 413, 415):
        app.register_error_handler(status, lambda e, status=status: _api_error(status) if _is_api() else e)

    # Signed out: an /api/ request gets a 401 it can read; a page goes to the
    # sign-in page, coming back afterwards (Flask-Login's own behaviour).
    @login_manager.unauthorized_handler
    def unauthorized():
        if _is_api():
            return _api_error(401)
        return _redirect(_login_url(login_manager.login_view, next_url=_request.url))

    # Instance colours as CSS variables (templates/_theme_vars.html), plus the
    # participant pages' tokens built from them (templates/participant/_tokens.html).
    from .theme import css_variables, participant_css, participant_tokens
    theme_css = css_variables(app.config["CLOZE_THEME"])
    participant_theme_css = participant_css(app.config["CLOZE_THEME"])
    participant_token_names = list(participant_tokens(app.config["CLOZE_THEME"])[0])
    # The light tokens as declarations, for previews of participant pages
    # inside researcher pages (Study Design's writing animations).
    participant_light_tokens = " ".join(
        f"--p-{name}: {value};" for name, value in participant_tokens(app.config["CLOZE_THEME"])[0].items())

    @app.context_processor
    def inject_theme():
        return {"theme_css": theme_css, "participant_css": participant_theme_css,
                "participant_token_names": participant_token_names,
                "participant_light_tokens": participant_light_tokens}

    from .utils.icons import icon, status_icon
    app.jinja_env.globals.update(icon=icon, status_icon=status_icon)

    # Load balancer health check. Skips the database, so a DB blip doesn't restart every task.
    @app.get("/healthz")
    def healthz():
        return "ok"

    # Start report scheduler (5-minute interval). Not in the safety checks
    # worker's process (CLOZE_PROCESS=worker): it runs in the web tier.
    from .services.report_scheduler import report_scheduler
    report_scheduler.init_app(app)
    if os.environ.get("CLOZE_PROCESS") != "worker":
        with app.app_context():
            report_scheduler.start()

    # The safety checks worker (services/safety/worker.py), its own process:
    #   CLOZE_PROCESS=worker flask --app llm_chat worker
    import click

    @app.cli.command("worker")
    @click.option("--once", is_flag=True, help="Run the checks that are due now, then stop.")
    def worker_command(once):
        """Run safety checks."""
        from .services.safety import worker
        worker.main(once=once)

    # Initialize LLM provider clients
    from .services.llm_interface import LLMInterface
    LLMInterface.initialize_clients(app.config)

    return app
