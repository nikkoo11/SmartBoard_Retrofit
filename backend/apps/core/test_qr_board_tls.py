"""Real TLS socket -> Uvicorn -> production restricted wrapper -> Django -> PostgreSQL."""
import http.client
import ipaddress
import json
import secrets
from contextlib import contextmanager
from http.cookies import SimpleCookie
import socket
import ssl
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.test import TransactionTestCase, override_settings

import run_mobile_https as listener
from .models import BoardAssociation
from .qr_views import CLAIM, PREFIX
from .mobile_session import COOKIE, CSRF
from .test_qr_claim import TEACHER, principal
from .test_qr_board_api import Fixture, MOBILE


def certificate(directory):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'QR isolated test')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(minutes=10))
            .add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), critical=False)
            .sign(key, hashes.SHA256()))
    pem = Path(directory) / 'test.pem'
    private = Path(directory) / 'test.key'
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    return pem, private


@override_settings(**{**MOBILE, 'ALLOWED_HOSTS': ['127.0.0.1']})
class LoopbackTLS(Fixture, TransactionTestCase):
    @contextmanager
    def listener(self):
        host = '127.0.0.1'
        pem, private = certificate(self.enterContext(tempfile.TemporaryDirectory()))
        context = ssl.create_default_context(cafile=str(pem))
        sock = self.enterContext(socket.socket())
        sock.bind((host, 0))
        port = sock.getsockname()[1]
        self.enterContext(patch.multiple(listener, HOST=host, PORT=port,
                                         NETWORK=ipaddress.ip_network('127.0.0.1/32')))
        config = uvicorn.Config(self.boundary, host=host, port=port, proxy_headers=False,
                                ws='none', lifespan='off', access_log=False, log_config=None,
                                ssl_keyfile=str(private), ssl_certfile=str(pem))
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started or not thread.is_alive():
                    break
                time.sleep(0.025)
            self.assertTrue(server.started)
            yield host, port, context
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            self.assertFalse(thread.is_alive())

    def test_verified_socket(self):
        with self.listener() as (host, port, context):
            for action, extra, expected in (
                    ('issue', {'X-Forwarded-Proto': 'https'}, 403),
                    ('issue', {'Cookie': 'sessionid=synthetic'}, 403),
                    ('issue', {}, 201), ('status', {}, 200)):
                client = http.client.HTTPSConnection(host, port, context=context, timeout=6)
                try:
                    client.request('POST', PREFIX + action + '/', json.dumps(self.data),
                                   headers={'Authorization': 'Board ' + self.secret,
                                            'Content-Type': 'application/json', **extra})
                    response = client.getresponse()
                    self.assertEqual(response.status, expected)
                    self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                    value = json.loads(response.read())
                    if expected == 201:
                        self.assertTrue(value['payload'].startswith('WB1:'))
                    elif expected == 200:
                        self.assertEqual(set(value), {'state', 'expires_at'})
                        self.assertEqual(value['state'], 'issued')
                finally:
                    client.close()
            self.assertEqual(BoardAssociation.objects.count(), 1)

    @override_settings(**{**TEACHER, 'ALLOWED_HOSTS': ['127.0.0.1']})
    def test_teacher_claim_socket(self):
        user, course = principal('loopback')
        password = secrets.token_urlsafe()
        user.set_password(password)
        user.save(update_fields=['password'])
        cookies = SimpleCookie()
        # The handler captures middleware at construction. Build under mobile settings.
        from django.core.handlers.asgi import ASGIHandler
        self.boundary = listener.restricted(ASGIHandler())
        with self.listener() as (host, port, context):
            def request(path, data=None, expected=200, **extra):
                headers = {'Content-Type': 'application/json'}
                if path != PREFIX + 'issue/':
                    headers['Origin'] = f'https://{host}:{port}'
                    if cookies:
                        headers['Cookie'] = cookies.output(header='', sep=';').strip()
                        headers['X-CSRFToken'] = cookies[CSRF].value
                headers.update(extra)
                client = http.client.HTTPSConnection(host, port, context=context, timeout=8)
                try:
                    client.request('POST' if data else 'GET', path,
                                   json.dumps(data) if data else None, headers)
                    response = client.getresponse()
                    self.assertEqual(response.status, expected)
                    self.assertEqual(response.getheader('Cache-Control'), 'no-store')
                    for name, value in response.getheaders():
                        if name.lower() == 'set-cookie':
                            cookies.load(value)
                    return json.loads(response.read())
                finally:
                    client.close()

            request('/api/csrf-token/')
            request('/api/auth/login/', dict(username=user.username, password=password))
            self.assertTrue(cookies[COOKIE]['secure'])
            self.assertTrue(cookies[CSRF]['secure'])
            offer = request(PREFIX + 'issue/', self.data, 201, Authorization='Board ' + self.secret)
            data = dict(payload=offer['payload'], course_id=course.pk)
            request(CLAIM, data, 403, **{'X-CSRFToken': 'x'*32})
            request(CLAIM, data, 403, **{'X-Forwarded-Proto': 'https'})
            self.assertEqual(BoardAssociation.objects.get().state, 'issued')
            receipt = request(CLAIM, data)
            self.assertEqual(receipt['state'], 'pending_confirmation')
            self.assertEqual(request(CLAIM, data), receipt)
            self.assertEqual(BoardAssociation.objects.get().teacher_id, user.pk)
