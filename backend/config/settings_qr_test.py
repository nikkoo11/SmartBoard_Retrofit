"""Only for a fresh loopback QR.4.2 cluster. Run tests serially with --keepdb:
Django checks postgres for TEST.NAME, migrates it and leaves cluster disposal
to the fixture. The runner role cannot create or drop databases.
"""
import os
import re
import secrets
import tempfile

import psycopg
from django.core.exceptions import ImproperlyConfigured

for _key in list(os.environ):
    if _key.startswith(('PG', 'GEMINI_', 'GROQ_', 'GOOGLE_', 'DB_', 'DEVICE_')):
        del os.environ[_key]
os.environ.update(PYTHON_DOTENV_DISABLED='1', DJANGO_SECRET_KEY=secrets.token_hex(48), DJANGO_DEBUG='False',
                  OCR_UPLOAD_TRIGGER_ENABLED='False')
from .settings import *  # noqa: E402,F403

_media = tempfile.TemporaryDirectory(prefix='qr42-media-')
MEDIA_ROOT = _media.name
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'
# In-process Django test clients exercise both secure and rejected HTTP requests.
# Do not redirect those requests before the endpoint's own transport checks.
SECURE_SSL_REDIRECT = False
MOBILE_CONTROLLER_ENABLED = BOARD_IDENTITY_ENABLED = GOOGLE_AUTH_ENABLED = False
OCR_UPLOAD_TRIGGER_ENABLED = False
DEVICE_TOKEN = ''
GEMINI_API_KEY = GROQ_API_KEY = ''

_name = 'smartboard_qr42_test'
_role = 'qr42_runner'
_marker = os.environ['QR42_CLUSTER']
_port = int(os.environ['QR42_PORT'])
_password = os.environ['QR42_PASSWORD']
if not re.fullmatch(r'qr42_[0-9a-f]{32}', _marker) or not 1024 < _port <= 65535 or _port == 5432:
    raise ImproperlyConfigured('Expected disposable QR cluster')
for _db in ('postgres', _name):
    with psycopg.connect(host='127.0.0.1', port=_port, dbname=_db, user=_role,
                         password=_password, connect_timeout=3) as _conn:
        _identity = _conn.execute("""
            SELECT current_setting('cluster_name'), current_database(), current_user,
                   inet_server_port(), rolsuper OR rolcreatedb OR rolcreaterole OR
                   rolreplication OR rolbypassrls OR EXISTS (
                       SELECT FROM pg_auth_members WHERE member = r.oid),
                   (SELECT array_agg(datname::text ORDER BY datname)
                    FROM pg_database WHERE NOT datistemplate),
                   EXISTS (SELECT FROM pg_tables WHERE schemaname NOT IN
                           ('pg_catalog','information_schema'))
            FROM pg_roles r WHERE rolname = current_user
        """).fetchone()
        if _identity != (_marker, _db, _role, _port, False, ['postgres', _name], False):
            raise ImproperlyConfigured('Unsafe or nonempty QR database')

DATABASES = {'default': {
    'ENGINE': 'django.db.backends.postgresql', 'HOST': 'localhost',
    'OPTIONS': {'hostaddr': '127.0.0.1', 'connect_timeout': 3},
    'PORT': _port, 'NAME': _name, 'USER': _role, 'PASSWORD': _password,
    'TEST': {'NAME': _name},
}}
