"""Single-host login budget. Lock a stable inode, replace only the signed ledger."""
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import secrets
import time
from contextlib import contextmanager

from django.core.signing import Signer
from rest_framework.exceptions import APIException, Throttled


class Unavailable(APIException):
    status_code = 503
    default_detail = 'Sign-in temporarily unavailable.'


def directory():
    return Path(os.environ['LOCALAPPDATA']) / 'SmartBoardPhysical' / 'BT33C'


def authority(root):
    key = (root / 'limit.key').read_bytes()
    if len(key) != 64:
        raise ValueError
    return key, Signer(key=key, salt='wb.login.v1', fallback_keys=[])


def initialize(root):
    _, signer = authority(root)
    (root / 'limit.lock').write_bytes(b'1')
    with (root / 'limits').open('x', encoding='ascii') as file:
        file.write(signer.sign_object({'time': 0, 'ip': {}, 'account': {}}))


@contextmanager
def locked(root):
    import msvcrt
    with (root / 'limit.lock').open('r+b', buffering=0) as lock:
        deadline = time.monotonic() + 2
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(.02)
        try:
            yield
        finally:
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def change(root, operation):
    try:
        with locked(root):
            key, signer = authority(root)
            path = root / 'limits'
            if path.stat().st_size > 4_000_000:
                raise ValueError
            state = signer.unsign_object(path.read_text('ascii'))
            now = time.time()
            if now < state['time']:
                raise ValueError
            state['time'] = now
            for name, ttl in [('ip', 60), ('account', 600)]:
                buckets = state[name]
                for identity, events in list(buckets.items()):
                    live = {i: t for i, t in events.items() if t > now - ttl}
                    if live:
                        buckets[identity] = live
                    else:
                        del buckets[identity]
            result = operation(state, key, now)
            if len(state['ip']) + len(state['account']) > 8192:
                raise ValueError
            encoded = signer.sign_object(state)
            if len(encoded) > 4_000_000:
                raise ValueError
            tmp = root / 'limits.tmp'
            with tmp.open('w', encoding='ascii') as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            os.replace(tmp, path)
            return result
    except Throttled:
        raise
    except Exception:
        raise Unavailable() from None


def reserve(root, remote, identity):
    def record(state, key, now):
        address = ipaddress.ip_address(remote)
        address = getattr(address, 'ipv4_mapped', None) or address

        def opaque(value):
            return hmac.digest(key, value.encode(), hashlib.sha256).hex()

        source = state['ip'].setdefault(opaque('ip:' + str(address)), {})
        account = opaque(identity)
        failures = state['account'].setdefault(account, {})
        if len(source) >= 5:
            raise Throttled(wait=min(source.values()) + 60 - now)
        attempt = secrets.token_hex(16)
        source[attempt] = now
        if len(failures) >= 10:
            return None, min(failures.values()) + 600 - now
        # Pending attempts count as failures, including on interruption.
        failures[attempt] = now
        return (account, attempt), None

    reservation, wait = change(root, record)
    if wait is not None:
        raise Throttled(wait=wait)
    return reservation


def succeeded(root, reservation):
    account, attempt = reservation

    def release(state, key, now):
        # Never erase a different concurrent reservation or prior failure.
        del state['account'][account][attempt]

    change(root, release)
