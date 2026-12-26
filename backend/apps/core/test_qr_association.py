import hashlib
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase, TestCase, TransactionTestCase
from django.utils import timezone

from . import qr_association as qr
from .mobile_controller import camera_ready_until
from .mobile_session import SessionStore
from .models import (
    BoardAssociation, BoardAssociationEvent, CameraState, Capture, CaptureCommand,
    ControllerBoard, ControllerTicket, Course, LessonSession, PdfDocument, ProcessingTask,
    TeacherProfile,
)


class PayloadTests(SimpleTestCase):
    def test_random_format(self):
        with patch.object(qr.secrets, 'token_urlsafe', wraps=qr.secrets.token_urlsafe) as generate:
            payload = qr.generate_payload()
            generate.assert_called_once_with(24)
        self.assertRegex(payload, r'\AWB1:[A-Za-z0-9_-]{32}\Z')
        self.assertEqual(len(payload.encode('ascii')), 36)
        self.assertNotEqual(payload, qr.generate_payload())
        self.assertEqual(qr.token_digest(payload), hashlib.sha256(payload[4:].encode()).hexdigest())

    def test_invalid(self):
        value = 'WB1:' + 'A' * 32
        for bad in (None, 1, {}, value.encode(), value[4:], value.lower(), value[:-1],
                    value + 'A', value + '=', value + '\n', ' ' + value, 'https://' + value,
                    value[:-1] + '/', value[:-1] + '+', value[:-1] + 'Ａ'):
            with self.assertRaisesRegex(ValueError, '^Invalid QR payload$'):
                qr.token_digest(bad)
        with self.assertRaises(ValueError):
            qr.login_digest('a' * 32)


class FoundationTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.enterContext(patch.object(timezone, 'now', return_value=self.now))
        self.board = ControllerBoard.objects.create(
            enabled=True, credential_digest='a' * 64, last_authenticated_at=self.now)
        self.station, _ = CameraState.objects.update_or_create(
            pk=1, defaults={'controller_board': self.board, 'last_seen': self.now})
        self.teacher = get_user_model().objects.create_user(username='qr-test')
        profile = TeacherProfile.objects.create(user=self.teacher, approval_status='approved')
        self.course = Course.objects.create(code='QR', name='Test', assigned_professor=profile)
        self.login = SessionStore()
        self.login.create()
        self.row, self.payload = qr.reserve_offer(self.board.pk)

    def claim(self, active=False):
        fields = dict(state='pending', teacher=self.teacher, course=self.course,
                      login_digest=qr.login_digest(self.login.session_key),
                      login_expires_at=self.now + timedelta(hours=8), claimed_at=self.now,
                      confirmation_digest='c' * 64,
                      confirmation_expires_at=self.now + qr.CONFIRMATION_WINDOW)
        if active:
            fields.update(state='active', confirmed_at=self.now, confirmation_digest=None,
                          lease_expires_at=self.now + qr.LEASE_TTL)
        BoardAssociation.objects.filter(pk=self.row.pk).update(**fields)
        self.row.refresh_from_db()

    def invalid(self, **changes):
        with self.subTest(fields=list(changes)), self.assertRaises(IntegrityError), transaction.atomic():
            BoardAssociation.objects.filter(pk=self.row.pk).update(**changes)

    def test_digest_and_audit_only(self):
        self.assertEqual(self.row.token_digest, qr.token_digest(self.payload))
        self.assertEqual(self.row.token_expires_at, self.now + timedelta(seconds=60))
        self.assertNotIn(self.payload[4:], str(BoardAssociation.objects.values().get()))
        event = BoardAssociationEvent.objects.values().get()
        self.assertEqual(set(event), {'id', 'association_id', 'board_id', 'station_id',
                                      'teacher_id', 'state', 'occurred_at'})
        self.assertEqual(event['state'], 'issued')
        with self.assertRaises(IntegrityError), transaction.atomic():
            BoardAssociationEvent.objects.update(state='secret')

    def test_invalid_issuance_and_closure(self):
        for fields in (dict(state='bogus'), dict(state='expired'), dict(closed_at=self.now),
                       dict(state='cancelled', closed_at=self.now - timedelta(seconds=1)),
                       dict(state='released', closed_at=self.now), dict(state='pending'),
                       dict(state='active'), dict(teacher=self.teacher), dict(token_digest='x' * 64),
                       dict(token_expires_at=self.now), dict(identity_generation=0),
                       dict(token_expires_at=self.now + timedelta(seconds=61))):
            self.invalid(**fields)

    def test_claim_constraints(self):
        self.claim()
        for field in ('teacher', 'course', 'login_digest', 'login_expires_at', 'claimed_at',
                      'confirmation_digest', 'confirmation_expires_at'):
            self.invalid(**{field: None})
        self.invalid(confirmation_expires_at=self.now)
        self.invalid(confirmation_expires_at=self.now + timedelta(seconds=16))
        self.invalid(claimed_at=self.row.token_expires_at)
        self.invalid(login_digest='bad')
        self.invalid(state='active', confirmation_digest=None)

    def test_active_constraints(self):
        self.claim(active=True)
        for field in ('lease_expires_at', 'confirmed_at', 'login_digest', 'teacher', 'course'):
            self.invalid(**{field: None})
        self.invalid(lease_expires_at=self.now)
        self.invalid(lease_expires_at=self.now + timedelta(seconds=121))
        self.invalid(confirmed_at=self.row.confirmation_expires_at)
        self.invalid(confirmation_digest='c' * 64)
        self.invalid(last_renewed_at=self.row.lease_expires_at)

    def test_unique_indexes(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT indexname,indexdef FROM pg_indexes WHERE tablename=%s",
                           [BoardAssociation._meta.db_table])
            indexes = dict(cursor.fetchall())
        for name in ('qr_live_station', 'qr_live_board', 'qr_live_login'):
            self.assertIn('UNIQUE INDEX', indexes[name])
            self.assertIn(' WHERE ', indexes[name])
            self.assertNotIn('now()', indexes[name].lower())
        other = ControllerBoard.objects.create(credential_digest='b' * 64)
        # Synthetic second station bypasses the singleton save override only here.
        CameraState.objects.bulk_create([CameraState(pk=2)])
        self.claim(active=True)
        for board, station, digest, state, constraint in (
                (other, 2, self.row.token_digest, 'issued', 'token_digest'),
                (other, 1, 'b'*64, 'issued', 'qr_live_station'),
                (self.board, 2, 'b'*64, 'issued', 'qr_live_board'),
                (other, 2, 'b'*64, 'pending', 'qr_live_login'),
                (other, 2, 'b'*64, 'active', 'qr_live_login')):
            fields = dict(board=board, station_id=station, token_digest=digest, state=state,
                          identity_generation=1, issued_at=self.now,
                          token_expires_at=self.row.token_expires_at)
            if state != 'issued':
                fields.update(teacher=self.teacher, course=self.course, claimed_at=self.now,
                              login_digest=self.row.login_digest, login_expires_at=self.row.login_expires_at,
                              confirmation_expires_at=self.row.confirmation_expires_at)
                if state == 'pending':
                    fields.update(confirmation_digest='d'*64)
                else:
                    fields.update(confirmed_at=self.now, lease_expires_at=self.row.lease_expires_at)
            with self.assertRaises(IntegrityError) as caught, transaction.atomic():
                BoardAssociation.objects.create(**fields)
            self.assertIn(constraint, caught.exception.__cause__.diag.constraint_name)

    def boundary(self, deadline):
        timezone.now.return_value = deadline - timedelta(microseconds=1)
        self.assertFalse(qr.expire(self.row.pk))
        timezone.now.return_value = deadline
        self.assertTrue(qr.expire(self.row.pk))
        self.assertFalse(qr.expire(self.row.pk))
        self.row.refresh_from_db()
        self.assertEqual((self.row.state, self.row.closed_at, self.row.confirmation_digest),
                         ('expired', deadline, None))
        self.assertEqual(BoardAssociationEvent.objects.filter(state='expired').count(), 1)

    def test_offer_expiry(self):
        self.boundary(self.row.token_expires_at)

    def test_pending_expiry(self):
        self.claim()
        self.boundary(self.now + timedelta(seconds=15))

    def test_active_expiry(self):
        self.claim(active=True)
        self.boundary(self.now + timedelta(seconds=120))

    def test_login_expiry_before_cleanup(self):
        self.claim(active=True)
        deadline = self.now + timedelta(seconds=5)
        BoardAssociation.objects.update(login_expires_at=deadline)
        self.boundary(deadline)

    def test_session_flush(self):
        self.claim(active=True)
        self.login.flush()
        self.login.create()
        self.row.refresh_from_db()
        self.assertEqual(self.row.state, 'revoked')
        self.assertNotEqual(self.row.login_digest, qr.login_digest(self.login.session_key))
        self.teacher.delete()
        self.assertEqual(BoardAssociationEvent.objects.filter(association_id=self.row.pk).count(), 2)

    def test_key_rotation(self):
        self.claim()
        self.login.cycle_key()
        self.row.refresh_from_db()
        self.assertEqual((self.row.state, self.row.confirmation_digest), ('revoked', None))

    def test_session_cleanup(self):
        self.claim()
        Session.objects.filter(pk=self.login.session_key).update(expire_date=self.now - timedelta(seconds=1))
        SessionStore.clear_expired()
        self.assertTrue(BoardAssociationEvent.objects.filter(state='revoked').exists())

    def test_contact_not_shared_heartbeat(self):
        timezone.now.return_value = self.row.token_expires_at
        CameraState.objects.update(last_seen=timezone.now())
        for contact in (None, timezone.now() - timedelta(seconds=31), timezone.now() + timedelta(seconds=1)):
            ControllerBoard.objects.update(last_authenticated_at=contact)
            with self.assertRaises(qr.Unavailable):
                qr.reserve_offer(self.board.pk)
        ControllerBoard.objects.update(last_authenticated_at=timezone.now() - timedelta(seconds=30))
        qr.reserve_offer(self.board.pk)
        self.assertEqual(BoardAssociation.objects.get(pk=self.row.pk).state, 'expired')

    def test_no_classroom_effect(self):
        timezone.now.return_value = self.row.token_expires_at
        qr.expire(self.row.pk)
        self.station.refresh_from_db()
        self.assertIsNone(self.station.armed_session_id)
        self.assertIsNone(camera_ready_until(self.station, None))
        for model in (LessonSession, ControllerTicket, CaptureCommand, Capture, ProcessingTask, PdfDocument):
            self.assertFalse(model.objects.exists())

    def test_disabled_unbound_or_armed_station_fails_closed(self):
        timezone.now.return_value = self.row.token_expires_at
        ControllerBoard.objects.update(enabled=False, last_authenticated_at=timezone.now())
        with self.assertRaises(qr.Unavailable):
            qr.reserve_offer(self.board.pk)
        ControllerBoard.objects.update(enabled=True)
        CameraState.objects.update(controller_board=None)
        with self.assertRaises(qr.Unavailable):
            qr.reserve_offer(self.board.pk)
        lesson = LessonSession.objects.create(owner=self.teacher, course=self.course,
                                              title='Existing', date=timezone.localdate())
        CameraState.objects.update(controller_board=self.board, armed_session=lesson)
        with self.assertRaises(qr.Unavailable):
            qr.reserve_offer(self.board.pk)
        self.assertEqual(CameraState.objects.get().armed_session_id, lesson.pk)
        self.assertEqual(BoardAssociationEvent.objects.count(), 1)

    def test_session_deletion_rollback(self):
        self.claim(active=True)
        key = self.login.session_key
        with self.assertRaises(RuntimeError), transaction.atomic():
            Session.objects.filter(pk=key).delete()
            self.assertEqual(BoardAssociation.objects.get().state, 'revoked')
            raise RuntimeError
        self.assertTrue(Session.objects.filter(pk=key).exists())
        self.assertEqual(BoardAssociation.objects.get().state, 'active')
        self.assertEqual(BoardAssociationEvent.objects.count(), 1)

    def test_claim_does_not_reopen_at_token_expiration(self):
        self.claim(active=True)
        timezone.now.return_value = self.row.token_expires_at
        ControllerBoard.objects.update(last_authenticated_at=timezone.now())
        with self.assertRaises(qr.Unavailable):
            qr.reserve_offer(self.board.pk)
        self.assertEqual(BoardAssociation.objects.get().state, 'active')
        timezone.now.return_value = self.row.lease_expires_at
        ControllerBoard.objects.update(last_authenticated_at=timezone.now())
        qr.reserve_offer(self.board.pk)
        self.assertEqual(BoardAssociation.objects.get(pk=self.row.pk).state, 'expired')

    def test_failed_audit_rolls_back_replacement(self):
        timezone.now.return_value = self.row.token_expires_at
        ControllerBoard.objects.update(last_authenticated_at=timezone.now())
        with patch.object(qr, '_record', side_effect=[None, RuntimeError]), self.assertRaises(RuntimeError):
            qr.reserve_offer(self.board.pk)
        self.assertEqual(BoardAssociation.objects.get().state, 'issued')
        self.assertEqual(BoardAssociationEvent.objects.get().state, 'issued')


class MigrationTests(TransactionTestCase):
    def test_round_trip(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [('core', '0026_lesson_cancellation')]
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        board = old.get_model('core', 'ControllerBoard').objects.create(
            credential_digest='f' * 64, enabled=True)
        old.get_model('core', 'CameraState').objects.update_or_create(
            pk=1, defaults={'controller_board': board, 'last_seen': timezone.now()})
        MigrationExecutor(connection).migrate(latest)
        current = ControllerBoard.objects.get(pk=board.pk)
        self.assertEqual((current.identity_generation, current.last_authenticated_at), (1, None))
        self.assertTrue(current.enabled)
        self.assertEqual(CameraState.objects.get(pk=1).controller_board_id, board.pk)
        MigrationExecutor(connection).migrate(before)
        self.assertNotIn(BoardAssociation._meta.db_table, connection.introspection.table_names())
        self.assertNotIn(BoardAssociationEvent._meta.db_table, connection.introspection.table_names())
        self.assertEqual(old.get_model('core', 'ControllerBoard').objects.get(pk=board.pk).credential_digest,
                         board.credential_digest)
        self.assertEqual(old.get_model('core', 'CameraState').objects.get(pk=1).controller_board_id, board.pk)
        MigrationExecutor(connection).migrate(latest)
