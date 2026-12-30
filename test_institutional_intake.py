import tempfile
import unittest
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding,PrivateFormat,PublicFormat,NoEncryption
from trust import seal,fingerprint
from institutional_intake import admit,ROLE

class TestInstitutionalIntake(unittest.TestCase):
    def test_chain_and_no_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            k=Ed25519PrivateKey.generate()
            priv=root/"priv"; pub=root/"pub"
            priv.write_bytes(k.private_bytes(Encoding.Raw,PrivateFormat.Raw,NoEncryption()))
            pub.write_bytes(k.public_key().public_bytes(Encoding.Raw,PublicFormat.Raw))
            body={"sequence":1,"previous":"0"*64,"evidence":"a"*64,
                  "children":[{"name":"rsi-test","lookback":3,"threshold_bps":10,"family":"momentum"}],
                  "status":"PROPOSED_RESEARCH_ONLY","fresh_holdout_required":True,"execution_authority":False}
            body["root"]=fingerprint(body)
            packet=seal(ROLE,body,priv)
            result=admit(root/"registry.db",packet,pub)
            self.assertEqual(result["queued"],1)
            self.assertFalse(result["execution_authority"])
            with self.assertRaises(ValueError): admit(root/"registry.db",packet,pub)
            body["execution_authority"]=True
            body["root"]=fingerprint({k:v for k,v in body.items() if k!="root"})
            with self.assertRaises(ValueError): admit(root/"other.db",seal(ROLE,body,priv),pub)
