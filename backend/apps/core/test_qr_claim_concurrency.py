"""PostgreSQL lock waits, not simulated transaction outcomes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from threading import Barrier
from time import monotonic, sleep

from django.contrib.sessions.models import Session
from django.core.exceptions import ObjectDoesNotExist
from django.db import connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from . import qr_association as qr
from .models import BoardAssociation, BoardAssociationEvent, ControllerBoard, Course
from .test_qr_claim import ClaimFixture, login, principal


def pid():
    with connection.cursor() as cursor:
        cursor.execute('SELECT pg_backend_pid()')
        return cursor.fetchone()[0]


class ClaimRaces(ClaimFixture, TransactionTestCase):
    def attempt(self, key, uid, course_id, ready):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '10s'")
            worker = pid()
            ready(worker)
            try:
                qr.claim(key, uid, self.payload, course_id)
            except (ObjectDoesNotExist, PermissionDenied, qr.Unavailable):
                return worker, False
            return worker, True
        finally:
            connections.close_all()

    def test_two_eligible_teachers(self):
        other, course = principal('other')
        second = login(other)
        barrier = Barrier(2, timeout=8)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.attempt, key, uid, cid, lambda _: barrier.wait())
                       for key, uid, cid in [(self.key, self.user.pk, self.course.pk),
                                             (second.session_key, other.pk, course.pk)]]
            results = [job.result(timeout=15) for job in futures]
        self.assertNotEqual(results[0][0], results[1][0])
        self.assertCountEqual([ok for _, ok in results], [True, False])
        self.assertEqual(BoardAssociation.objects.get().state, 'pending')
        self.assertEqual(BoardAssociationEvent.objects.filter(state='pending').count(), 1)

    def blocked_claim(self, change):
        ready = Queue()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                change()
                future = pool.submit(self.attempt, self.key, self.user.pk, self.course.pk, ready.put)
                worker = ready.get(timeout=5)
                self.assertNotEqual(worker, pid())
                deadline = monotonic() + 5
                with connection.cursor() as cursor:
                    while monotonic() < deadline:
                        cursor.execute('SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))', [worker])
                        if cursor.fetchone()[0]:
                            break
                        sleep(.02)
                    else:
                        self.fail('No PostgreSQL lock wait observed')
            self.assertEqual(future.result(timeout=12), (worker, False))
        self.assertFalse(BoardAssociationEvent.objects.filter(state='pending').exists())
        self.assertFalse(BoardAssociation.objects.exclude(teacher=None).exists())

    def test_session_replacement(self):
        def replace():
            Session.objects.get(pk=self.key).delete()
            login(self.user)
        self.blocked_claim(replace)

    def test_assignment_changed(self):
        self.blocked_claim(lambda: Course.objects.filter(pk=self.course.pk).update(assigned_professor=None))

    def test_identity_changed(self):
        self.blocked_claim(lambda: ControllerBoard.objects.filter(pk=self.board.pk).update(identity_generation=2))

    def test_expired_offer_replaced(self):
        deadline = timezone.now() - timedelta(seconds=1)
        BoardAssociation.objects.update(issued_at=deadline - qr.TOKEN_TTL, token_expires_at=deadline)
        self.blocked_claim(lambda: qr.reserve_offer(self.board.pk))
        self.assertEqual(BoardAssociation.objects.get(pk=self.row.pk).state, 'expired')
        self.assertEqual(BoardAssociation.objects.filter(state='issued').count(), 1)
