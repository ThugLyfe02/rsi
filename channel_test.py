"""CI only: sign with ephemeral credentials and install from local channel."""
import os
import subprocess
import tempfile
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from release import check, manifest
from trust import seal


def smoke():
    artifact, = Path('channel/linux-64').glob('*.conda')
    rev = os.environ['GITHUB_SHA']
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        key = Ed25519PrivateKey.generate()
        secret, public = root/'key',root/'pub'
        secret.write_bytes(key.private_bytes_raw())
        public.write_bytes(key.public_key().public_bytes_raw())
        packet = seal('rattler',manifest(artifact,rev),secret)
        secret.unlink()
        check(artifact,rev,packet,public)
        uri = Path('channel').resolve().as_uri()
        (root/'pixi.toml').write_text(f'''[workspace]
name = "test-rsi"
channels = ["{uri}", "conda-forge"]
platforms = ["linux-64"]

[system-requirements]
libc = "2.39"

[dependencies]
rsi-shadow = "==0.5.0"
''')
        subprocess.run(['pixi','install'],cwd=root,check=True,timeout=600)
        prefix = root/'.pixi/envs/default'
        installed = prefix/'share/rsi'
        subprocess.run([prefix/"bin/python","-I","-c",Path("installed_check.py").read_text()],cwd=root,check=True,timeout=60)
        output = subprocess.check_output([installed/'engine/target/release/depth'],
                                         input=b'2 1 0 0 1 100 2 1 110 2\n',timeout=10)
        if output.strip() != b'closed 2 1 1 20 0 20 0':
            raise ValueError('installed depth replay mismatch')
        for path in [Path('factory.py'),Path('bridge.py'),Path('monitor.py'),
                     Path('campaign.py'),Path('research.py'),Path('depth.py'),
                     Path('arena.py'),Path('intelligence.py'),Path('exchange.py'),Path('shadow_worker.py'),Path('paper_shadow.py'),Path('scorpion_paper.py'),Path('portfolio.py'),Path('benchmark.py'),Path('native.py')]:
            if path.read_bytes() != (installed/path.name).read_bytes():
                raise ValueError('installed content mismatch')
        subprocess.run([prefix/'bin/python',installed/'factory.py',':memory:','demo'],
                       check=True,timeout=30)


if __name__ == '__main__':
    smoke()
