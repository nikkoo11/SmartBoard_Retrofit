"""Exercise the real association state machine without a DB, login, or listener."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from . import board_association as flow
from .mobile_auth import release_board


class OfflineAssociationTests(TestCase):
    def setUp(self):
        self.now = 100
        self.board = ("12345678-1234-4234-9234-123456789abc", flow.digest("A" * 43), "1")
        for name, replacement in (
            ("registry", flow.Registry()), ("monotonic", lambda: self.now),
            ("current_board", lambda: self.board), ("principal", lambda key, uid: None),
            ("settings", SimpleNamespace(DEVICE_TOKEN="D" * 43)),
            ("randbelow", lambda limit: 7),
        ):
            mock = patch.object(flow, name, replacement)
            mock.start()
            self.addCleanup(mock.stop)
        self.phone = SimpleNamespace(META={}, user=SimpleNamespace(pk=1),
                                     session=flow.SessionStore("m1_" + "a" * 32))
        start = self.phone_call("challenge")
        self.data = {k: start[k] for k in ("board_id", "challenge")}

    def phone_call(self, action, **data):
        return flow.transition(self.phone, action, data)

    def prove(self, token="A" * 43):
        request = SimpleNamespace(META={"HTTP_AUTHORIZATION": "Board " + token})
        return flow.transition(request, "prove", self.data)

    def test_confirm_once_then_expire(self):
        result = self.prove()
        self.assertEqual(result["code"], "000007")
        self.assertRaises(flow.Denied, self.prove)
        self.assertTrue(self.phone_call("confirm", **result)["associated"])
        self.assertRaises(flow.Denied, self.phone_call, "confirm", **result)
        self.now += 30
        self.assertFalse(self.phone_call("status")["recent_contact"])
        self.assertTrue(self.phone_call("status")["associated"])
        self.now += 90
        self.assertFalse(self.phone_call("status")["associated"])

    def test_invalid_credentials(self):
        for token in ("bad", "B" * 43, "D" * 43):
            self.assertRaises(flow.Denied, self.prove, token)
        self.assertFalse(self.phone_call("status")["recent_contact"])

    def test_three_wrong_codes(self):
        result = self.prove()
        for _ in range(3):
            self.assertRaises(flow.Denied, self.phone_call, "confirm",
                              receipt=result["receipt"], code="000008")
        self.assertRaises(flow.Denied, self.phone_call, "confirm", **result)

    def test_challenge_deadline_includes_confirmation(self):
        self.now += 59
        result = self.prove()
        self.now += 1
        self.assertRaises(flow.Denied, self.phone_call, "confirm", **result)

    def test_expired_challenge(self):
        self.now += 60
        self.assertRaises(flow.Denied, self.prove)

    def test_other_session_and_release(self):
        result = self.prove()
        original = self.phone.session
        self.phone.session = flow.SessionStore("m1_" + "b" * 32)
        self.assertRaises(flow.Denied, self.phone_call, "confirm", **result)
        self.phone.session = original
        self.phone_call("confirm", **result)
        self.phone_call("release")
        self.assertFalse(self.phone_call("status")["associated"])

    def test_logout_cleanup(self):
        result = self.prove()
        release_board(self.phone.session.session_key)
        self.assertRaises(flow.Denied, self.phone_call, "confirm", **result)

    def test_board_revision_change(self):
        self.phone_call("confirm", **self.prove())
        self.board = (*self.board[:2], "2")
        self.assertFalse(self.phone_call("status")["associated"])
