"""Exercise the Scorpion wire contract; no policy or broker interface."""
import copy
import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from scorpion_learning import message, receive, verify


class ScorpionLearningTests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.packet = {
            "version": 1, "registry_id": "fixture", "registry_config": "a"*64,
            "registry_tip": "b"*64, "revision": 2, "issued_ns": 100, "expires_ns": 200,
            "audience": "rsi", "synthetic": True, "alpha_cap_ppm": 50000,
            "alpha_spent_ppm": 10000, "purpose": "research_replay_only",
            "orders_allowed": False, "promotion_allowed": False,
            "campaigns": [{"plan_sha256":"c"*64,"state":"closed","alpha_ppm":10000,
                           "archive_tip":"d"*64,"report_sha256":"e"*64,"source_status":"reject",
                           "lessons":["cost_deterioration","synthetic_only"]}],
        }
        self.args = {
            "authority":self.key.public_key().public_bytes_raw().hex(),
            "config_pin":"a"*64,"tip":"b"*64,"audience":"rsi","now_ns":100,
            "allow_synthetic":True,
        }

    def sign(self,p):
        return self.key.sign(message(p)).hex()

    def test_replay_only_and_withdrawal(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp)/"isolated.db"
            r = receive(db,self.packet,self.sign(self.packet),**self.args)
            self.assertEqual(r["tasks"][0]["checks"],["rehearse_fixture_only","replay_cost_drift"])
            self.assertFalse(r["orders_allowed"])
            self.assertFalse(r["promotion_allowed"])
            self.assertEqual(receive(db,self.packet,self.sign(self.packet),**self.args),r)
            next_packet = copy.deepcopy(self.packet)
            next_packet["campaigns"][0]["state"] = "withdrawn"
            next_packet.update(revision=3,registry_tip="f"*64,issued_ns=101)
            nxt = receive(db,next_packet,self.sign(next_packet),**(self.args|{"tip":"f"*64,"now_ns":101}))
            self.assertEqual(nxt["tasks"],[])
            with self.assertRaises(ValueError):
                receive(db,self.packet,self.sign(self.packet),**self.args)

    def test_reject_fixtures_by_default(self):
        with self.assertRaises(ValueError):
            verify(self.packet,self.sign(self.packet),**(self.args|{"allow_synthetic":False}))

    def test_signature_audience_tip_and_expiration(self):
        for changes in ({"tip":"0"*64},{"audience":"scorpion-hive"},{"now_ns":200},{"authority":"0"*64}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                verify(self.packet,self.sign(self.packet),**(self.args|changes))

    def test_no_instruction_or_order_authority(self):
        for field,value in (("orders_allowed",True),("promotion_allowed",True),("prompt","run this")):
            p = copy.deepcopy(self.packet)
            p[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify(p,self.sign(p),**self.args)


if __name__ == "__main__":
    unittest.main()
