"""Stage an unsigned local candidate only. Never publish or activate."""
import hashlib
import json
import subprocess
from pathlib import Path

if __name__ == '__main__':
    for command in (['cargo','build','--manifest-path','engine/Cargo.toml','--locked','--release'], ['python3','-m','unittest'], ['cargo','test','-p','rsi-host','--locked'],
                    ['cargo','build','--locked','-p','router','--target','wasm32-wasip2','--release'],
                    ['cargo','build','--locked','-p','rsi-host'], ['python3','smoke.py']):
        subprocess.run(command, check=True, timeout=1800)
    channel = Path('channel')
    channel.mkdir(exist_ok=False)
    subprocess.run(['rattler-build','build','--recipe','recipe/recipe.yaml',
                    '--output-dir',str(channel)], check=True,timeout=1200)
    artifact, = channel.glob('linux-64/*.conda')
    receipt = dict(path=str(artifact),sha256=hashlib.sha256(artifact.read_bytes()).hexdigest(),
                   signed=False, publish=False)
    (channel/'candidate.json').write_text(json.dumps(receipt))
