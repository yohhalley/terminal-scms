import os
from pathlib import Path
from urllib.parse import unquote, urlparse


BASE_DIR = Path(__file__).resolve().parent.parent


def env_bool(name, default=False):
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


def database_config():
    url = os.getenv("DATABASE_URL")
    if not url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3"}
    parsed = urlparse(url)
    return {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": unquote(parsed.path.lstrip("/")),
        "USER": unquote(parsed.username or ""),
        "PASSWORD": unquote(parsed.password or ""),
        "HOST": parsed.hostname or "localhost",
        "PORT": parsed.port or 5432,
        "CONN_MAX_AGE": 60,
    }


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "terminal-oes-local-development-key")
DEBUG = env_bool("DJANGO_DEBUG", True)
ALLOWED_HOSTS = [value.strip() for value in os.getenv(
    "DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1"
).split(",") if value.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "execution",
    "knowledge_graph",
    "uns_explorer",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "terminal_oes.urls"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "django.contrib.auth.context_processors.auth",
        "django.contrib.messages.context_processors.messages",
    ]},
}]
WSGI_APPLICATION = "terminal_oes.wsgi.application"
ASGI_APPLICATION = "terminal_oes.asgi.application"

DATABASES = {"default": database_config()}
AUTH_PASSWORD_VALIDATORS = []
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/equipment/"
LOGOUT_REDIRECT_URL = "/login/"

REST_FRAMEWORK = {
    "DEFAULT_PERMISSION_CLASSES": ["execution.permissions.HasOESServiceToken"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}

OES_API_TOKEN = os.getenv("OES_API_TOKEN", "")
SIMULATOR_RUNNER_TOKEN = os.getenv("SIMULATOR_RUNNER_TOKEN", "")
SIMULATOR_OES_URL = os.getenv("SIMULATOR_OES_URL", "http://terminal-oes:8000")
SIMULATION_BOOTSTRAP_TOKEN_TTL_SECONDS = int(
    os.getenv("SIMULATION_BOOTSTRAP_TOKEN_TTL_SECONDS", "300")
)
MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USERNAME = os.getenv("MQTT_USERNAME", "")
MQTT_PASSWORD = os.getenv("MQTT_PASSWORD", "")
MQTT_CLIENT_ID = os.getenv("MQTT_CLIENT_ID", "terminal-oes")
MQTT_TLS = env_bool("MQTT_TLS", False)
SPARKPLUG_HOST_ID = os.getenv("SPARKPLUG_HOST_ID", "TERMINAL-OES")
# Plan 1 UNS Explorer (design v0.2 376afa8 §3.1-§3.6): read-only subscriber
# service `oes-uns-explorer` (run_uns_explorer_subscriber) and its caps.
UNS_EXPLORER_MESSAGES_PER_TOPIC = int(os.getenv("UNS_EXPLORER_MESSAGES_PER_TOPIC", "20"))
UNS_EXPLORER_MAX_TOPICS = int(os.getenv("UNS_EXPLORER_MAX_TOPICS", "5000"))
UNS_EXPLORER_MAX_PAYLOAD_BYTES = int(os.getenv("UNS_EXPLORER_MAX_PAYLOAD_BYTES", str(64 * 1024)))
UNS_EXPLORER_SCAN_SETTLE_SECONDS = float(os.getenv("UNS_EXPLORER_SCAN_SETTLE_SECONDS", "1.5"))
UNS_EXPLORER_SCAN_INTERVAL_SECONDS = float(os.getenv("UNS_EXPLORER_SCAN_INTERVAL_SECONDS", "7.5"))
UNS_EXPLORER_SCAN_SUBACK_TIMEOUT_SECONDS = float(os.getenv("UNS_EXPLORER_SCAN_SUBACK_TIMEOUT_SECONDS", "5"))
UNS_EXPLORER_HEARTBEAT_INTERVAL_SECONDS = float(os.getenv("UNS_EXPLORER_HEARTBEAT_INTERVAL_SECONDS", "2"))
UNS_EXPLORER_HEARTBEAT_STALE_SECONDS = float(os.getenv("UNS_EXPLORER_HEARTBEAT_STALE_SECONDS", "10"))
SITE_UNS_ROOT = os.getenv("SITE_UNS_ROOT", "scms/v2").strip("/")
MINITOS_URL = os.getenv("MINITOS_URL", "http://localhost:8000")
MINITOS_OES_TOKEN = os.getenv("MINITOS_OES_TOKEN", OES_API_TOKEN)
MINITOS_HTTP_TIMEOUT_SECONDS = float(os.getenv("MINITOS_HTTP_TIMEOUT_SECONDS", "10"))
EQUIPMENT_STALE_SECONDS = int(os.getenv("EQUIPMENT_STALE_SECONDS", "60"))

# D-134 Slice 2: read-only PostgreSQL/TimescaleDB URL for the Historian database.
# Empty when the Historian profile is disabled; /analytics/api/* returns 503.
HISTORIAN_DATABASE_URL = os.getenv("HISTORIAN_DATABASE_URL", "").strip()
HISTORIAN_CONNECT_TIMEOUT_SECONDS = int(os.getenv("HISTORIAN_CONNECT_TIMEOUT_SECONDS", "3"))
HISTORIAN_STATEMENT_TIMEOUT_MS = int(os.getenv("HISTORIAN_STATEMENT_TIMEOUT_MS", "5000"))
# D-138: Coalesce burst order releases / CHE events on the MQTT consumer into
# a single background auto-dispatch sweep so paho's network loop never stalls.
AUTO_DISPATCH_COALESCE_DELAY_SECONDS = float(
    os.getenv("AUTO_DISPATCH_COALESCE_DELAY_SECONDS", "0.05")
)
AUTO_DISPATCH_COALESCE_MAX_DELAY_SECONDS = float(
    os.getenv("AUTO_DISPATCH_COALESCE_MAX_DELAY_SECONDS", "0.25")
)
# D-138 Track 2 (SME look-ahead spec): OES dispatch window in simulated
# seconds. 0 (default) = off, today's sweep. With W > 0 auto-dispatch starts a
# released order only when its estimated dispatch time is within W simulated
# seconds (e.g. 900 = 15 min). Explicit operator dispatch is never limited.
try:
    OES_DISPATCH_WINDOW_SECONDS = float(os.getenv("OES_DISPATCH_WINDOW_SECONDS", "0"))
except ValueError:
    OES_DISPATCH_WINDOW_SECONDS = 0.0
# QC cycle estimate used only for the look-ahead EDT (until D-139 settles).
try:
    OES_QC_CYCLE_ESTIMATE_SECONDS = float(os.getenv("OES_QC_CYCLE_ESTIMATE_SECONDS", "60"))
except ValueError:
    OES_QC_CYCLE_ESTIMATE_SECONDS = 60.0
# OT-1 (b): read-only "No result" operator hint. A dispatched leg with no
# command result for this many seconds of *simulator* time (Sim/TimeMs) shows
# the hint. Default 180 s = 3 x the 60 s crane cycle (D-054 / D-102). 0 or
# less switches the hint off. Not the same thing as EQUIPMENT_STALE_SECONDS
# (telemetry), the 300 s no-show or the 600 s stall skip. See
# execution/services/stalled_leg.py.
# Primary config is one limit per CHE kind. STALLED_LEG_HINT_SECONDS is only
# the fallback for a kind that is not listed. A kind set to 0 is off.
STALLED_LEG_HINT_SECONDS = int(os.getenv("STALLED_LEG_HINT_SECONDS", "180"))
def _seconds_by_kind(raw):
    """``"QC=120,TT=240"`` -> ``{"QC": 120, "TT": 240}``; bad parts are skipped."""
    result = {}
    for part in raw.split(","):
        kind, _, seconds = part.partition("=")
        try:
            result[kind.strip().upper()] = int(seconds)
        except ValueError:
            continue
    result.pop("", None)
    return result


STALLED_LEG_HINT_SECONDS_BY_KIND = _seconds_by_kind(
    os.getenv("STALLED_LEG_HINT_SECONDS_BY_KIND", "QC=180,TT=180,RTG=180")
)
# Also hint on a machine whose current action is Waiting (hand-off wait).
# Default on (6 Dec product answer). Set false to leave those lines to the
# 300 s no-show and the stall skip.
STALLED_LEG_HINT_ON_WAITING = env_bool("STALLED_LEG_HINT_ON_WAITING", True)
# D-124: CHE markers on the OES equipment console map glide between the 2 s polls.
# On unless the environment says false; off gives the old instant jumps.
OES_MAP_SMOOTH_MOVEMENT_ENABLED = env_bool("OES_MAP_SMOOTH_MOVEMENT_ENABLED", True)
# D-119 / D-125: React live equipment console. On by default since D-125 (Yael,
# 14 Dec 2026): the console shows the React fleet list and detail panel. Kill
# switch: set OES_REACT_CONSOLE_SPIKE_ENABLED=false to get the page as it was
# before the spike; GET /equipment/<id>/live.json then returns 404.
OES_REACT_CONSOLE_SPIKE_ENABLED = env_bool("OES_REACT_CONSOLE_SPIKE_ENABLED", True)
# TCL-028: command expiry is measured on the simulator clock (Sim/TimeMs), not wall time.
# Fallback only: the simulator's NBIRTH Sim/Timing/CommandTtlS wins when present.
EQUIPMENT_COMMAND_TTL_SIM_SECONDS = int(os.getenv("EQUIPMENT_COMMAND_TTL_SIM_SECONDS", "600"))
# TCL-028: deterministic simulator settings forwarded in the runner claim
# environment when set on OES (non-secret tuning values only). Must stay a
# subset of apps/simulator-runner/runner.py ALLOWED_ENVIRONMENT and match the
# tuning keys the Godot simulator reads (test_handoffs.ClaimEnvironmentTests).
SIMULATOR_SIM_SETTING_NAMES = (
    "SIMULATOR_SEED",
    "SIMULATOR_RUN_ID",
    "SIMULATOR_FIXED_STEP_MS",
    "SIMULATOR_START_EPOCH_MS",
    "SIMULATOR_DEVICE_ID_MODE",
    "SIMULATOR_QC_WAIT_MIN_S",
    "SIMULATOR_QC_WAIT_MAX_S",
    "SIMULATOR_QC_HOLD_WAIT_MIN_S",
    "SIMULATOR_QC_HOLD_WAIT_MAX_S",
    "SIMULATOR_RTG_WAIT_MIN_S",
    "SIMULATOR_RTG_WAIT_MAX_S",
    "SIMULATOR_RTG_HOLD_WAIT_MIN_S",
    "SIMULATOR_RTG_HOLD_WAIT_MAX_S",
    "SIMULATOR_TT_NO_SHOW_TIMEOUT_S",
    # TCL-034 (TCL-011 hand-off design §6.1/§6.2).
    "SIMULATOR_TIMING_PROFILE",
    "SIMULATOR_QC_NO_SHOW_TIMEOUT_S",
    "SIMULATOR_RTG_NO_SHOW_TIMEOUT_S",
    "SIMULATOR_LEG_STALL_TIMEOUT_S",
    # TCL-034e (D-053): one global no-show on/off switch (default true in Godot).
    "SIMULATOR_NO_SHOW_TIMEOUT_ENABLED",
    "SIMULATOR_COMMAND_TTL_S",
    "SIMULATOR_DEFAULT_SPEED_MPS",
    # D-056 GD-3: test-only fault injection, so QA-1 can pass it through OES.
    # Godot and the runner refuse it unless SIMULATOR_TIMING_PROFILE=fast.
    # D-101 / D-102: AUTO (auto-dispatch) is never a simulator setting.
    "SIMULATOR_FAULT_INJECT",
)
SIMULATOR_SIM_SETTINGS = {
    name: os.environ[name].strip()
    for name in SIMULATOR_SIM_SETTING_NAMES
    if os.environ.get(name, "").strip()
}

# QA M2: every MiniTOS message ignored as stale after scenario-reset is logged
# at INFO, so drops show up in consumer and CI logs. Other loggers keep
# Django's defaults.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
    },
    "loggers": {
        "execution.services.reset_epoch": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}

# D-134 Slice 3 (D-133): internal read-only Neo4j Knowledge Graph service.
KG_SERVICE_URL = os.getenv("KG_SERVICE_URL", "http://knowledge-graph:8000").rstrip("/")
KG_HTTP_TIMEOUT_SECONDS = float(os.getenv("KG_HTTP_TIMEOUT_SECONDS", "5"))
