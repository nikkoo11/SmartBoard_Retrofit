import os
from pathlib import Path
from dotenv import load_dotenv
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env')


DEBUG = os.environ.get('DJANGO_DEBUG', 'False') == 'True'

def _positive_int(name, default):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        raise ImproperlyConfigured(f'{name} must be a positive integer.') from None
    if value < 1:
        raise ImproperlyConfigured(f'{name} must be a positive integer.')
    return value


OCR_UPLOAD_TRIGGER_ENABLED = os.environ.get('OCR_UPLOAD_TRIGGER_ENABLED', '').strip().lower() in (
    'true', '1', 'yes', 'on',
)
OCR_STALE_TASK_TIMEOUT_SECONDS = _positive_int('OCR_STALE_TASK_TIMEOUT_SECONDS', 150)
OCR_MAX_ATTEMPTS = _positive_int('OCR_MAX_ATTEMPTS', 3)
MOBILE_CONTROLLER_ENABLED = False


def _assistant_limit(name, default, maximum):
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        raise ImproperlyConfigured(f'{name} must be an integer.') from None
    if not 1 <= value <= maximum:
        raise ImproperlyConfigured(f'{name} must be between 1 and {maximum}.')
    return value


ASSISTANT_QUESTION_CHARS = _assistant_limit('ASSISTANT_QUESTION_CHARS', 1500, 4000)
ASSISTANT_PDF_BYTES = _assistant_limit('ASSISTANT_PDF_BYTES', 8 * 1024**2, 12 * 1024**2)
# Shared budget for GPT-OSS reasoning and final answer tokens.
ASSISTANT_OUTPUT_TOKENS = _assistant_limit('ASSISTANT_OUTPUT_TOKENS', 4096, 4096)
GROQ_API_KEY = os.environ.get('GROQ_API_KEY', '').strip()
GROQ_MODEL = os.environ.get('GROQ_MODEL', 'openai/gpt-oss-120b').strip()
ASSISTANT_TIMEOUT_MS = _assistant_limit('ASSISTANT_TIMEOUT_MS', 30000, 60000)
ASSISTANT_REQUESTS_PER_MINUTE = _assistant_limit('ASSISTANT_REQUESTS_PER_MINUTE', 5, 30)

_secret_key = os.environ.get('DJANGO_SECRET_KEY', '')
if _secret_key is None or not _secret_key.strip():
    raise ImproperlyConfigured(
        'DJANGO_SECRET_KEY must be set to a non-empty value in the environment. '
        'Configure backend/.env or set the DJANGO_SECRET_KEY environment variable.'
    )
SECRET_KEY = _secret_key.strip()
ALLOWED_HOSTS = os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')

# Trusted HTTPS proxy: set DJANGO_TRUSTED_PROXY=true when Django sits behind a
# reverse proxy that terminates HTTPS (e.g., nginx). When true, Django uses
# X-Forwarded-Proto to determine the request scheme and does not perform its
# own HTTP->HTTPS redirect, avoiding redirect loops. Only enable this when the
# proxy is trusted to strip/rewrite X-Forwarded-Proto from untrusted clients.
_TRUSTED_PROXY = os.environ.get('DJANGO_TRUSTED_PROXY', 'False') == 'True'

# Secure cookies are required in production (DEBUG=False). Local HTTP
# development (DEBUG=True) keeps them False so the dev server works over HTTP.
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = True

if _TRUSTED_PROXY:
    # Proxy terminates HTTPS; Django sees internal HTTP. Trust the proxy's
    # X-Forwarded-Proto header and do not redirect (proxy handles HTTPS).
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SECURE_SSL_REDIRECT = False
elif not DEBUG:
    # No trusted proxy: Django handles HTTPS termination directly.
    SECURE_SSL_REDIRECT = True
else:
    SECURE_SSL_REDIRECT = False

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'apps.documents',
    'apps.capture',
    'apps.assistant',
    'apps.core',
    'corsheaders',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# Only the physical deployment shares the Windows login ledger. Do not
# import mobile signing material in the website process.
if os.environ.get('DJANGO_SETTINGS_MODULE') == 'smartboard_physical_settings':
    LOGIN_LIMIT_DIRECTORY = Path(os.environ['LOCALAPPDATA']) / 'SmartBoardPhysical' / 'BT33C'
    MIDDLEWARE.insert(0, 'apps.core.mobile_session.LegacyBoundary')

ROOT_URLCONF = 'config.urls'

TEMPLATES = [{
    'BACKEND': 'django.template.backends.django.DjangoTemplates',
    'DIRS': [],
    'APP_DIRS': True,
    'OPTIONS': {'context_processors': [
        'django.template.context_processors.debug',
        'django.template.context_processors.request',
        'django.contrib.auth.context_processors.auth',
        'django.contrib.messages.context_processors.messages',
    ]},
}]

WSGI_APPLICATION = 'config.wsgi.application'

import os
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.environ.get('DB_NAME', 'smartboard_db'),
        'USER': os.environ.get('DB_USER', 'postgres'),
        'PASSWORD': os.environ.get('DB_PASSWORD', ''),
        'HOST': os.environ.get('DB_HOST', 'localhost'),
        'PORT': os.environ.get('DB_PORT', '5432'),
    }
}


LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Manila'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# Device (ESP32-CAM) shared token. Read from env; never hardcode or log it.
DEVICE_TOKEN = os.environ.get('DEVICE_TOKEN', '')
# How long an armed session stays armed without renewal (minutes).
DEVICE_SESSION_TIMEOUT_MINUTES = int(os.environ.get('DEVICE_SESSION_TIMEOUT_MINUTES', '120'))
# Max accepted camera upload size in bytes.
DEVICE_UPLOAD_MAX_BYTES = int(os.environ.get('DEVICE_UPLOAD_MAX_BYTES', str(10 * 1024 * 1024)))

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


CORS_ALLOWED_ORIGINS = os.environ.get(
    'CORS_ALLOWED_ORIGINS', 'http://localhost:5173,http://127.0.0.1:5173'
).split(',')
CORS_ALLOW_CREDENTIALS = True

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get(
        'CSRF_TRUSTED_ORIGINS',
        'http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174',
    ).split(',')
    if origin.strip()
]

INSTALLED_APPS += ['rest_framework','django_filters']

REST_FRAMEWORK = {
    'DEFAULT_FILTER_BACKENDS': ['django_filters.rest_framework.DjangoFilterBackend'],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 20,
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '5/min',
        'user': '10/min',
        # ESP32 device API rate limits (protective, configurable).
        'device_status': '60/min',
        'device_processing': '60/min',
        'device_capture_request': '10/min',
        'device_capture_upload': '30/min',
        'device_end_session': '5/min',
        'device_finalize': '5/min',
        'device_retry': '5/min',
        'device_info': '10/min',
    },
}

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
     'OPTIONS': {'min_length': 8}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

GOOGLE_AUTH_ENABLED = os.environ.get('GOOGLE_AUTH_ENABLED', '').lower() == 'true'
GOOGLE_CLIENT_ID = os.environ.get('GOOGLE_CLIENT_ID', '')
GOOGLE_CLIENT_SECRET = os.environ.get('GOOGLE_CLIENT_SECRET', '')
GOOGLE_CALLBACK_URI = os.environ.get('GOOGLE_CALLBACK_URI', 'http://localhost:8000/api/auth/google/callback/')
GOOGLE_FRONTEND_ORIGIN = os.environ.get('GOOGLE_FRONTEND_ORIGIN', 'http://localhost:5173')
GOOGLE_TRANSACTION_SECONDS = os.environ.get('GOOGLE_TRANSACTION_SECONDS', '300')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {'omit_google_auth': {'()': 'config.oidc_logging.OmitGoogleAuth'}},
    'handlers': {
        'logging_null': {'class': 'logging.NullHandler'},
        'local_server_console': {
            'class': 'logging.StreamHandler', 'filters': ['omit_google_auth'],
        },
        'gemini_ocr_console': {
            'class': 'logging.StreamHandler',
            'level': 'INFO',
            'stream': 'ext://sys.stderr',
        },
    },
    'loggers': {
        'django.server': {'handlers': ['local_server_console'], 'level': 'INFO', 'propagate': False},
        'authlib': {'handlers': ['logging_null'], 'propagate': False},
        'smartboard.gemini_ocr': {
            'handlers': ['gemini_ocr_console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}
