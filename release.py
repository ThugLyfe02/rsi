"""Independent build, offline signing and pinned-key verification commands."""
import argparse
import hashlib
import json
from pathlib import Path
from trust import authenticate, seal


def manifest(artifact, revision):
    if artifact.is_symlink() or artifact.suffix != '.conda' or artifact.stat().st_size == 0:
        raise ValueError('artifact')
    if len(revision) != 40 or any(c not in '0123456789abcdef' for c in revision):
        raise ValueError('revision')
    with artifact.open('rb') as stream:
        return dict(name=artifact.name, sha256=hashlib.file_digest(stream,'sha256').hexdigest(),
                    revision=revision, size=artifact.stat().st_size)


def check(artifact, revision, packet, public):
    if authenticate('rattler',packet,public) != manifest(artifact,revision):
        raise ValueError('artifact or revision mismatch')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('operation',choices=['sign','verify'])
    parser.add_argument('artifact',type=Path)
    parser.add_argument('revision')
    parser.add_argument('key')
    parser.add_argument('envelope',type=Path)
    args = parser.parse_args()
    if args.operation == 'sign':
        signed = seal('rattler',manifest(args.artifact,args.revision),args.key)
        with args.envelope.open('x') as out:
            json.dump(signed,out)
    else:
        check(args.artifact,args.revision,json.loads(args.envelope.read_bytes()),args.key)
