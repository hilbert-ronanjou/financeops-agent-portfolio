"""Read-only project baselines and append-only experiment artifacts."""
from hashlib import sha256
import json
from pathlib import Path
import runpy

from backend.agent.billing import canonical

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ARCHIVE = ROOT / 'evidence/llm01/final-audit/audit.json'
FROZEN = HERE / 'frozen'


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def write(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open('x', encoding='utf8', newline='\n') as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


def file_sha(path):
    return sha256(path.read_bytes()).hexdigest()


def value_sha(value):
    return sha256(canonical(value).encode('utf8')).hexdigest()


def protected():
    closeout = ROOT / 'audit-output/financeops-final-closeout-01'
    now = runpy.run_path(str(closeout / 'verify_closeout.py'))['protected']()
    if now != read(closeout / 'protected-before.json'):
        raise RuntimeError('Protected history differs from signed closeout snapshot')
    return now
