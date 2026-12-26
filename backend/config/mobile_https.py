"""Native mobile listener. No operational routes."""
from smartboard_physical_settings import *  # noqa: F403
from apps.core.login_throttle import directory

LOGIN_LIMIT_DIRECTORY = directory()
_mobile_key = (LOGIN_LIMIT_DIRECTORY / "mobile.key").read_text("ascii")
if len(_mobile_key) != 128 or _mobile_key == SECRET_KEY or _mobile_key in globals().get("SECRET_KEY_FALLBACKS", ()):
    raise RuntimeError("Invalid mobile signing configuration")
SECRET_KEY = _mobile_key
SECRET_KEY_FALLBACKS = []
SESSION_ENGINE = "django.contrib.sessions.backends.db"
SESSION_COOKIE_AGE = 28800
SESSION_SAVE_EVERY_REQUEST = False
CSRF_FAILURE_VIEW = "apps.core.mobile_auth.csrf_failure"
DATA_UPLOAD_MAX_MEMORY_SIZE = 16384

DEBUG = False
ALLOWED_HOSTS = ["192.168.137.1"]
CSRF_TRUSTED_ORIGINS = ["https://192.168.137.1:8443"]
SECURE_PROXY_SSL_HEADER = None
USE_X_FORWARDED_HOST = False
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
SESSION_COOKIE_HTTPONLY = CSRF_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = CSRF_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_NAME = "__Host-wb-session"
CSRF_COOKIE_NAME = "__Host-wb-csrf"
SESSION_COOKIE_DOMAIN = CSRF_COOKIE_DOMAIN = None
SESSION_COOKIE_PATH = CSRF_COOKIE_PATH = "/"
MOBILE_CONTROLLER_ENABLED = False
BOARD_IDENTITY_ENABLED = False  # Separate deployment decision; single worker only.
QR_ASSOCIATION_ENABLED = False  # Requires 0027 and separate deployment approval.
ROOT_URLCONF = "config.mobile_urls"
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "apps.core.mobile_session.MobileSessions",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
]
# Authentication views use Django middleware; DRF health stays anonymous.
REST_FRAMEWORK = {
    **REST_FRAMEWORK,
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_THROTTLE_CLASSES": [],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                      "LOCATION": "mobile-https"}}
LOGGING_CONFIG = None
