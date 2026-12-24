"""Narrow source checks. Run from trusted control checkout."""
import ast
from pathlib import Path


def audit(source):
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import,ast.ImportFrom)):
            names = [node.module] if isinstance(node,ast.ImportFrom) else [a.name for a in node.names]
            if any(name not in {'argparse','json','math','sqlite3','pathlib','trust','isolation'} for name in names):
                raise ValueError('unexpected verifier dependency')
        if isinstance(node, ast.Assert) and isinstance(node.test, ast.Constant):
            raise ValueError('constant assertion')
        if isinstance(node,ast.Call):
            name = getattr(node.func,'id',getattr(node.func,'attr',''))
            if name in {'eval','exec','compile','__import__','system','popen','getattr'}:
                raise ValueError('dynamic execution')


if __name__ == '__main__':
    audit(Path('referee.py').read_text())
