from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connection, connections
from django.test import TransactionTestCase
from django.utils import timezone

from . import qr_association as qr
from .models import BoardAssociation, BoardAssociationEvent, CameraState, ControllerBoard


class OfferRaces(TransactionTestCase):
    def setUp(self):
        self.board = ControllerBoard.objects.create(
            enabled=True, last_authenticated_at=timezone.now(), credential_digest='d' * 64)
        CameraState.objects.update_or_create(pk=1, defaults={'controller_board': self.board})

    def race(self):
        barrier = Barrier(2, timeout=10)

        def contender():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                    cursor.execute('SELECT pg_backend_pid()')
                    pid = cursor.fetchone()[0]
                barrier.wait()
                try:
                    qr.reserve_offer(self.board.pk)
                except qr.Unavailable:
                    return pid, False
                return pid, True
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(contender) for _ in range(2)]
            first, second = [job.result(timeout=15) for job in results]
        self.assertNotEqual(first[0], second[0])
        self.assertCountEqual([first[1], second[1]], [True, False])
        self.assertEqual(BoardAssociation.objects.filter(state='issued').count(), 1)

    def test_competing_offers(self):
        self.race()
        self.assertEqual(BoardAssociationEvent.objects.get().state, 'issued')

    def test_expired_replacement(self):
        old, _ = qr.reserve_offer(self.board.pk)
        deadline = timezone.now() - timedelta(seconds=1)
        BoardAssociation.objects.filter(pk=old.pk).update(
            issued_at=deadline - qr.TOKEN_TTL, token_expires_at=deadline)
        self.race()
        old.refresh_from_db()
        self.assertEqual(old.state, 'expired')
        self.assertCountEqual(BoardAssociationEvent.objects.values_list('state', flat=True),
                              ['issued', 'expired', 'issued'])
