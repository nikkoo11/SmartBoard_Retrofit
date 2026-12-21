"""Opt-in BT4.2B integration checks; never create/flush a DB or run migrations."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest.mock import patch
from uuid import uuid4

from verify_c2 import HOST, MC, MS, TARGET, counts, owned, report, require, setup

PREFIX = '/api/controller/association/'
ORIGIN = 'https://' + HOST + ':8443'
TAG = 'bt42b_' + secrets.token_hex(10)
DB = TARGET + ('public',)


def test_seal(root):
    """Exercise the DPAPI payload in a disposable directory, not physical administration."""
    from apps.core.management.commands.provision_controller_board import SEAL
    exe = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    raw = secrets.token_urlsafe(32)
    script = "$ErrorActionPreference='Stop';$root=$env:WB_TEST_ROOT\n" + SEAL + """
$bytes=[IO.File]::ReadAllBytes((Join-Path $root $env:WB_OUTPUT))
$plain=[Security.Cryptography.ProtectedData]::Unprotect($bytes,$null,'CurrentUser')
if ([Convert]::ToBase64String($plain) -cne [Convert]::ToBase64String($raw)) {exit 2}
"""
    def run():
        return subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command', script],
                              env={**os.environ, 'WB_TEST_ROOT': str(root), 'WB_OUTPUT': 'synthetic.dpapi'},
                              input=(raw + '\n').encode(), capture_output=True, timeout=15)
    result = run()
    require(result.returncode == 0 and not result.stdout and not result.stderr
            and raw.encode() not in (root / 'synthetic.dpapi').read_bytes(), 'DPAPI roundtrip')
    require(run().returncode != 0, 'no overwrite')
    print('PASS synthetic DPAPI roundtrip, no plaintext output, exclusive creation')


async def send(app, action, body=None, cookies=None, auth=None, csrf=True, path=None):
    from asgiref.testing import ApplicationCommunicator
    path = path or PREFIX + action + '/'
    raw = json.dumps(body).encode() if body is not None else b''
    headers = [(b'host', (HOST + ':8443').encode()), (b'content-type', b'application/json'),
               (b'content-length', str(len(raw)).encode())]
    if cookies:
        headers.extend([(b'cookie', '; '.join(k + '=' + v for k, v in cookies.items()).encode()),
                        (b'origin', ORIGIN.encode())])
        if csrf:
            headers.append((b'x-csrftoken', cookies[MC].encode()))
    if auth:
        headers.append((b'authorization', auth.encode()))
    scope = dict(type='http', asgi={'version': '3.0'}, http_version='1.1', scheme='https',
                 method='POST' if raw else 'GET', path=path, raw_path=path.encode(),
                 query_string=b'', client=('192.168.137.102', 1234), server=(HOST, 8443),
                 headers=headers)
    client = ApplicationCommunicator(app, scope)
    await client.send_input({'type': 'http.request', 'body': raw})
    response = await client.receive_output(timeout=10)
    data = b''
    while True:
        event = await client.receive_output(timeout=10)
        data += event['body']
        if not event.get('more_body'):
            break
    await client.wait()
    require((b'cache-control', b'no-store') in [(k.lower(), v) for k, v in response['headers']], 'cache')
    return response['status'], json.loads(data)


def suite(boards, cameras):
    from django.conf import settings
    from django.contrib.auth.models import User
    from django.contrib.sessions.models import Session
    from django.core.management.base import CommandError
    from django.urls import resolve, Resolver404
    from django.utils import timezone
    from apps.core import board_association as assoc
    from apps.core.management.commands.provision_controller_board import administer, PHYSICAL
    from apps.core.models import CameraState, ControllerBoard, ControllerTicket, Course, TeacherProfile
    from apps.core.mobile_session import envelope
    from config.asgi import application
    from run_mobile_https import restricted
    from verify_c2 import request

    settings.BOARD_IDENTITY_ENABLED = True
    settings.DEVICE_TOKEN = secrets.token_urlsafe(32)
    app = restricted(application)
    password = secrets.token_urlsafe(32)
    users = [User.objects.create_user(TAG + str(i), password=password) for i in range(2)]
    profiles = [TeacherProfile.objects.create(user=u, approval_status='approved') for u in users]
    courses = [Course.objects.create(assigned_professor=p, name=TAG, code=TAG) for p in profiles]
    state = CameraState.objects.create(pk=1, last_seen=timezone.now())
    cameras.append(state.last_seen)
    secrets_by_id = {}

    def admin(action, pk=None):
        def deliver(filename, raw):
            require(len(raw) == 43 and raw not in filename, 'sealed handoff input')
            secrets_by_id[filename[6:42]] = raw
        result = administer(action, pk, DB, deliver)
        boards.add(result)
        return result

    def refused(fn):
        try:
            fn()
        except CommandError:
            return
        raise RuntimeError('admin guard')

    refused(lambda: administer('register', None, PHYSICAL, None))
    with patch('apps.core.management.commands.provision_controller_board.ProcessingTask.objects.filter') as busy:
        busy.return_value.exists.return_value = True
        refused(lambda: admin('register'))
    board = admin('register')
    key = secrets_by_id[str(board)]
    saved = ControllerBoard.objects.get(pk=board)
    require(not saved.enabled and saved.credential_digest == assoc.digest(key), 'disabled digest only')
    refused(lambda: admin('enable', board))

    addresses = iter(range(110, 160))

    def login(index=0):
        status, token, initial = request(True, 'csrf')
        require(status == 200, 'csrf')
        status, result, jar = request(True, 'login', cookies=MC + '=' + initial[MC],
                                      data={'username': users[index].username, 'password': password},
                                      token=token['csrfToken'], ip=f'192.168.137.{next(addresses)}')
        require(status == 200, f'login HTTP {status}')
        require(status == 200 and result['authenticated'] and jar[MC] != initial[MC], 'login rotation')
        return jar

    a, other, second = login(), login(1), login()

    def call(*args, expected=200, **kw):
        status, data = asyncio.run(send(app, *args, **kw))
        require(status == expected, f'{args[0]} expected {expected} got {status}')
        if args[0] != 'prove' and status == 200:
            require('code' not in data and 'receipt' not in data, 'no board material')
        return data

    def race(*args):
        async def pair():
            return await asyncio.gather(send(app, *args), send(app, *args))
        results = asyncio.run(pair())
        require(sorted(s for s, _ in results) == [200, 403], 'one winner')
        return next(d for s, d in results if s == 200)

    for action in assoc.METHODS:
        try:
            resolve(PREFIX + action + '/', urlconf='config.urls')
        except Resolver404:
            continue
        raise RuntimeError('legacy route')
    call('blocked', None, a, path='/api/controller/lessons/1/status/', expected=403)
    for path in ('/api/controller/tickets/', '/api/controller/redeem/', '/api/sessions/'):
        call('blocked', {}, a, path=path, expected=403)
    for i, jar in enumerate([a, other]):
        data = call('classes', None, jar, path='/api/my-classes/')
        require(data == {'classes': [dict(id=courses[i].pk, code=TAG, name=TAG, section='', year_level='')]},
                'BT41 projection and authorization')
    print('PASS mobile login/CSRF rotation, assigned classes, legacy and operational route isolation')
    call('challenge', {}, a, expected=403)
    admin('bind', board)
    call('challenge', {}, a, expected=403)
    admin('enable', board)
    auth = 'Board ' + key
    call('challenge', {}, expected=403)
    call('challenge', {}, a, csrf=False, expected=403)
    call('challenge', {}, a, auth, expected=403)
    call('challenge', {'teacher': 'unexpected'}, a, expected=403)
    call('status', None, {MS: a[MS] + 'x', MC: a[MC]}, expected=401)
    require(not call('status', None, a)['recent_contact'], 'no prior contact')

    def challenge(jar=a):
        data = call('challenge', {}, jar)
        require(set(data) == {'board_id', 'challenge', 'expires_in'} and data.pop('expires_in') == 60,
                'challenge shape')
        return data

    def proof(ch):
        return call('prove', ch, None, auth)

    ch = challenge()
    call('prove', ch, a, auth, expected=403)
    call('prove', ch, a, expected=403)
    for bad in ('Token ' + settings.DEVICE_TOKEN, 'Board ' + settings.DEVICE_TOKEN, 'Board invalid'):
        call('prove', ch, None, bad, expected=403)
    call('prove', dict(ch, board_id=str(uuid4())), None, auth, expected=403)
    next_ch = challenge()
    call('prove', ch, None, auth, expected=403)
    with patch.object(assoc, 'monotonic', return_value=assoc.monotonic() + 61):
        call('prove', next_ch, None, auth, expected=403)
    print('PASS provisioning guards, unbound/disabled/unknown, wrong authority, CSRF, expired/superseded')
    ch = challenge()
    receipt = race('prove', ch, None, auth)
    require(set(receipt) == {'receipt', 'code'} and len(receipt['code']) == 6, 'receipt shape')
    call('prove', ch, None, auth, expected=403)
    status = call('status', None, a)
    require(status['recent_contact'] and not status['associated'] and not ControllerTicket.objects.exists(),
            'contact before association and without ticket')
    for jar in [other, second]:
        call('confirm', receipt, jar, expected=403)
    call('confirm', receipt, a, csrf=False, expected=403)
    require(race('confirm', receipt, a)['associated'], 'concurrent confirm')
    call('confirm', receipt, a, expected=403)
    with patch.object(assoc, 'monotonic', return_value=assoc.monotonic() + 31):
        status = call('status', None, a)
        require(not status['recent_contact'] and status['associated'], 'independent contact TTL')
    with patch.object(assoc, 'monotonic', return_value=assoc.monotonic() + 121):
        require(not call('status', None, a)['associated'], 'lease expiry')
    print('PASS competing ASGI proof/confirm, replay, teacher/session isolation, independent contact, lease')
    receipt = proof(challenge())
    wrong = dict(receipt, code=f"{(int(receipt['code'])+1)%1000000:06d}")
    for _ in range(2):
        call('confirm', wrong, a, expected=403)
    require(call('confirm', receipt, a)['associated'], 'third attempt allowed')
    receipt = proof(challenge())
    wrong = dict(receipt, code=f"{(int(receipt['code'])+1)%1000000:06d}")
    for _ in range(3):
        call('confirm', wrong, a, expected=403)
    call('confirm', receipt, a, expected=403)
    receipt = proof(challenge())
    with patch.object(assoc, 'monotonic', return_value=assoc.monotonic() + 61):
        call('confirm', receipt, a, expected=403)
    with patch.object(assoc, 'registry', assoc.Registry(capacity=1)):
        receipt = proof(challenge())
        challenge(other)
        call('confirm', receipt, a, expected=403)
    receipt = proof(challenge())
    assoc.registry = assoc.Registry()
    call('confirm', receipt, a, expected=403)
    call('confirm', proof(challenge()), a)
    call('release', {}, a, csrf=False, expected=403)
    call('release', {}, a)
    require(not call('status', None, a)['associated'], 'release')
    print('PASS attempt cap, receipt expiry, eviction, empty restart, CSRF release')

    abandoned = login()
    ch = challenge(abandoned)
    call('logout', {}, abandoned, path='/api/auth/logout/')
    call('prove', ch, None, auth, expected=403)
    pending = login()
    ch = challenge(pending)
    Session.objects.filter(pk=envelope().unsign(pending[MS])).update(expire_date=timezone.now())
    call('prove', ch, None, auth, expected=403)
    print('PASS board callback after logout or server session expiry denied')

    for mode in ('logout', 'password', 'inactive', 'approval', 'expired'):
        jar = login()
        sid = envelope().unsign(jar[MS])
        receipt = proof(challenge(jar))
        user = users[0]
        if mode == 'logout':
            call('logout', {}, jar, path='/api/auth/logout/')
            require(not Session.objects.filter(pk=sid).exists() and sid not in assoc.registry.entries, 'logout')
        elif mode == 'password':
            User.objects.filter(pk=user.pk).update(password='!')
        elif mode == 'inactive':
            User.objects.filter(pk=user.pk).update(is_active=False)
        elif mode == 'approval':
            TeacherProfile.objects.filter(pk=profiles[0].pk).update(approval_status='rejected')
        else:
            Session.objects.filter(pk=sid).update(expire_date=timezone.now())
        result = asyncio.run(send(app, 'confirm', receipt, jar))
        require(result[0] in (401, 403), mode)
        if mode != 'expired':
            require(sid not in assoc.registry.entries, 'invalidated registry')
        User.objects.filter(pk=user.pk).update(password=user.password, is_active=True)
        TeacherProfile.objects.filter(pk=profiles[0].pk).update(approval_status='approved')
        print('PASS invalidated:', mode)

    call('confirm', proof(challenge()), a)
    ControllerBoard.objects.filter(pk=board).update(enabled=False)
    call('status', None, a, expected=403)
    admin('enable', board)
    require(not call('status', None, a)['associated'], 'disable')
    receipt = proof(challenge())
    admin('rotate', board)
    admin('enable', board)
    call('confirm', receipt, a, expected=403)
    ch = challenge()
    call('prove', ch, None, auth, expected=403)
    auth = 'Board ' + secrets_by_id[str(board)]
    call('confirm', proof(ch), a)
    admin('revoke', board)
    refused(lambda: admin('enable', board))
    replacement = admin('register')
    admin('bind', replacement)
    admin('enable', replacement)
    status = call('status', None, a)
    require(not status['associated'] and not status['recent_contact'], 'replacement')
    call('prove', challenge(), None, auth, expected=403)
    state.refresh_from_db()
    require(not state.armed_session_id and not state.arm_generation and not ControllerTicket.objects.exists(),
            'no operations')
    print('PASS disable, rotate, revoke, replace, no ticket or arming')


def run(tmp):
    root = Path(tmp) / 'SmartBoardPhysical' / 'BT33C'
    root.mkdir(parents=True)
    (root / 'mobile.key').write_text(secrets.token_hex(64), encoding='ascii')
    (root / 'limit.key').write_bytes(secrets.token_bytes(64))
    setup(tmp, True)  # connection_created guard covers every ASGI thread too
    from apps.core import login_throttle
    from apps.core.models import CameraState, ControllerBoard, Course
    from django.contrib.auth.models import User
    from django.contrib.sessions.models import Session
    from django.db import connections, transaction
    login_throttle.initialize(root)
    test_seal(root)
    before = counts()
    print('baseline', before, flush=True)
    require(not any(n for k, n in before.items() if k not in
                    ('auth_permission', 'django_content_type', 'django_migrations')), 'expected empty fixtures')
    boards = set()
    cameras = []
    try:
        suite(boards, cameras)
    finally:
        with transaction.atomic():
            Session.objects.filter(pk__in=owned).delete()
            Course.objects.filter(name=TAG, code=TAG).delete()
            User.objects.filter(username__in=[TAG + '0', TAG + '1']).delete()
            CameraState.objects.filter(pk=1, last_seen__in=cameras).delete()
            ControllerBoard.objects.filter(pk__in=boards).delete()
        after = counts()
        connections.close_all()
        diff = {k: (before.get(k), after.get(k)) for k in before.keys() | after.keys()
                if before.get(k) != after.get(k)}
        print('post-cleanup tables', len(after), 'differences', diff)
        require(not diff, 'baseline mismatch')


if __name__ == '__main__':
    require(sys.argv[1:] == ['--disposable-bt42b'] and sys.dont_write_bytecode
            and os.environ.get('PYTHONDONTWRITEBYTECODE') == '1', 'explicit opt-in')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run(tmp)
    except Exception as exc:
        report(exc)
        sys.exit(1)
