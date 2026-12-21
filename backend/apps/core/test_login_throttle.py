"""Windows concurrency checks. No database connection or live ledger."""
import multiprocessing
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch

from rest_framework.exceptions import Throttled

from . import login_throttle as limiter


def worker(root, start, output, same_ip, number):
    from django.conf import settings
    if not settings.configured:
        settings.configure(USE_I18N=False, SECRET_KEY=secrets.token_hex(32))
    output.put('ready')
    start.wait(60)
    try:
        limiter.reserve(root, '127.0.0.1' if same_ip else f'127.0.0.{number+1}', 'account')
        output.put('reserved')
    except Throttled:
        output.put('limited')


class BudgetTests(unittest.TestCase):
    def setUp(self):
        from django.conf import settings
        if not settings.configured:
            settings.configure(USE_I18N=False, SECRET_KEY=secrets.token_hex(32))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'limit.key').write_bytes(secrets.token_bytes(64))
        limiter.initialize(self.root)

    def race(self, same_ip):
        ctx = multiprocessing.get_context('spawn')
        start, output = ctx.Event(), ctx.Queue()
        processes = [ctx.Process(target=worker, args=(self.root, start, output, same_ip, i))
                     for i in range(6)]
        try:
            for proc in processes:
                proc.start()
            for proc in processes:
                self.assertEqual(output.get(timeout=60), 'ready')
            start.set()
            results = [output.get(timeout=60) for proc in processes]
            self.assertEqual(results.count('reserved'), 5)
            self.assertEqual(results.count('limited'), 1)
        finally:
            start.set()
            for proc in processes:
                proc.join(timeout=10)
                if proc.is_alive():
                    proc.terminate()
                    proc.join()

    def test_ip_race_and_restart(self):
        self.race(True)
        with self.assertRaises(Throttled):
            limiter.reserve(self.root, '127.0.0.1', 'different')

    def test_account_race_and_concurrent_success(self):
        prior = [limiter.reserve(self.root, '127.0.1.1', 'account') for _ in range(5)]
        self.race(False)
        limiter.succeeded(self.root, prior[0])
        limiter.reserve(self.root, '127.0.1.2', 'account')
        with self.assertRaises(Throttled):
            limiter.reserve(self.root, '127.0.1.2', 'account')
        ledger = (self.root / 'limits').read_bytes()
        self.assertNotIn(b'127.0.', ledger)
        self.assertNotIn(b'account', ledger)

    def test_corruption_missing_and_lock_failure(self):
        with limiter.locked(self.root), self.assertRaises(limiter.Unavailable):
            limiter.reserve(self.root, '127.0.0.1', 'a')
        state = self.root / 'limits'
        state.write_text('bad-signature')
        with self.assertRaises(limiter.Unavailable):
            limiter.reserve(self.root, '127.0.0.1', 'a')
        state.unlink()
        with self.assertRaises(limiter.Unavailable):
            limiter.reserve(self.root, '127.0.0.1', 'a')

    def test_interrupted_replace(self):
        path = self.root / 'limits'
        previous = path.read_bytes()
        with patch.object(limiter.os, 'replace', side_effect=OSError), self.assertRaises(limiter.Unavailable):
            limiter.reserve(self.root, '127.0.0.1', 'a')
        self.assertEqual(path.read_bytes(), previous)
        limiter.reserve(self.root, '127.0.0.1', 'a')

    def test_windows(self):
        with patch.object(limiter.time, 'time', return_value=1000):
            for _ in range(5):
                limiter.reserve(self.root, '127.0.0.1', 'a')
        with patch.object(limiter.time, 'time', return_value=1060):
            for _ in range(5):
                limiter.reserve(self.root, '127.0.0.1', 'a')
        with patch.object(limiter.time, 'time', return_value=1599), self.assertRaises(Throttled):
            limiter.reserve(self.root, '127.0.0.1', 'a')
        with patch.object(limiter.time, 'time', return_value=1600):
            limiter.reserve(self.root, '127.0.0.1', 'a')
