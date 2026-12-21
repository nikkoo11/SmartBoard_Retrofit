"""Standalone, opt-in BT4.1 fixtures. Both processes roll back their own writes."""
import multiprocessing
from pathlib import Path
import secrets
import sys
import tempfile

from verify_c2 import HOST, MC, MS, WC, WS, counts, report, request, require, setup


def fixtures(mobile, legacy=None):
    from django.contrib.auth.models import User
    from django.contrib.sessions.models import Session
    from django.test import Client
    from django.utils import timezone
    from apps.core.models import Course, StudentProfile, TeacherProfile

    tag = 'bt41_' + secrets.token_hex(10)
    password = secrets.token_urlsafe(32)
    owner = User.objects.create_user(tag, password=password)
    profile = TeacherProfile.objects.create(user=owner, approval_status='approved')
    other = User.objects.create_user(tag + '_other', password=password)
    second = TeacherProfile.objects.create(user=other, approval_status='approved')
    course = Course.objects.create(assigned_professor=profile, name=tag, code='BT41',
                                   section='B', year_level='2', schedule='not public')
    Course.objects.create(assigned_professor=second, name=tag, code='OTHER')
    Course.objects.create(name=tag, code='FREE')
    fields = {k: getattr(course, k) for k in ('id', 'name', 'code', 'section', 'year_level')}
    session_name, csrf_name = (MS, MC) if mobile else (WS, WC)
    client = Client(enforce_csrf_checks=True)
    path = '/api/my-classes/'
    origin = 'https://' + HOST + ':8443' if mobile else 'http://' + HOST + ':8000'
    addresses = iter(range(5, 200))

    def login():
        status, data, jar = request(mobile, 'csrf')
        require(status == 200, 'csrf')
        status, _, jar = request(mobile, 'login', cookies=csrf_name + '=' + jar[csrf_name],
                                 data={'username': tag, 'password': password}, token=data['csrfToken'],
                                 ip='192.168.137.' + str(next(addresses)))
        require(status == 200, 'teacher login')
        return session_name + '=' + jar[session_name]

    def fetch(cookie, expected=200, suffix=''):
        response = client.get(path + suffix, secure=mobile, HTTP_COOKIE=cookie,
                              HTTP_HOST=origin.split('//')[1], HTTP_ORIGIN=origin)
        require(response.status_code == expected, f'classes expected {expected} got {response.status_code}')
        return response.json()

    valid = login()
    if not mobile:
        require(fetch(valid) == [dict(fields, student_count=0, enrollment_code=None)],
                'website response contract')
        print('PASS existing website class contract and assignment filtering', flush=True)
        return valid

    fetch('', 401)
    fetch(legacy, 403)
    fetch(legacy.replace(WS + '=', MS + '=', 1), 401)
    fetch(valid + 'x', 401)
    fetch(valid, 403, '?teacher_id=' + str(other.pk))
    require(fetch(valid) == {'classes': [fields]}, 'assignment isolation and exact projection')
    Course.objects.filter(pk=course.pk).update(assigned_professor=second)
    require(fetch(valid) == {'classes': []}, 'empty after reassignment')
    Course.objects.filter(pk=course.pk).update(assigned_professor=profile)
    require(fetch(valid) == {'classes': [fields]}, 'current assignment')
    print('PASS own, other, unassigned, empty, refreshed, minimal fields, anonymous, legacy, tamper, query', flush=True)

    for role in ('pending', 'rejected', 'inactive', 'admin', 'student', 'expired', 'revoked'):
        cookie = login()
        key = cookie.split('=', 1)[1].split(':')[0]
        if role in ('pending', 'rejected'):
            TeacherProfile.objects.filter(pk=profile.pk).update(approval_status=role)
        elif role == 'student':
            student = StudentProfile.objects.create(user=owner)
        elif role == 'inactive':
            User.objects.filter(pk=owner.pk).update(is_active=False)
        elif role == 'admin':
            User.objects.filter(pk=owner.pk).update(is_superuser=True)
        elif role == 'expired':
            Session.objects.filter(pk=key).update(expire_date=timezone.now())
        else:
            Session.objects.filter(pk=key).delete()
        fetch(cookie, 401)
        if role == 'student':
            student.delete()
        TeacherProfile.objects.filter(pk=profile.pk).update(approval_status='approved')
        User.objects.filter(pk=owner.pk).update(is_active=True, is_superuser=False)
        fetch(cookie, 401)
        print('PASS denied and no revival:', role, flush=True)


def run_context(tmp, legacy=None):
    mobile = legacy is not None
    setup(tmp, mobile)  # checks configured and actual DB/address/port on every connection
    from django.db import connections, transaction
    before = counts()
    print('baseline', 'mobile' if mobile else 'web', before, flush=True)
    require(not any(before[k] for k in ('auth_user', 'django_session', 'core_course')), 'nonempty fixtures')
    try:
        with transaction.atomic():
            signed = fixtures(mobile, legacy)
            if not mobile:
                worker = multiprocessing.get_context('spawn').Process(target=run_context, args=(tmp, signed))
                worker.start()
                worker.join()
                require(worker.exitcode == 0, 'mobile checks')
            transaction.set_rollback(True)
    finally:
        after = counts()
        connections.close_all()
        require(before == after, 'row count mismatch')
        print('PASS rollback:', len(before), 'table counts unchanged', flush=True)


if __name__ == '__main__':
    require(sys.argv[1:] == ['--disposable-bt41'] and sys.dont_write_bytecode, 'explicit opt-in')
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'SmartBoardPhysical' / 'BT33C'
            root.mkdir(parents=True)
            (root / 'mobile.key').write_text(secrets.token_hex(64), encoding='ascii')
            (root / 'limit.key').write_bytes(secrets.token_bytes(64))
            run_context(tmp)
    except Exception as exc:
        report(exc)
        sys.exit(1)
