"""Export bounded evidence without room tokens/databases; no execution or fabricated results."""
import argparse
import hashlib
import json
import re
from pathlib import Path
from .run import snapshot


def export(run, output):
    if output.exists():raise ValueError('Choose a new evidence directory')
    state=json.loads((run/'state.json').read_text())
    secrets=[state['room']['admin_token'],state['verification_app']['token']]
    secrets.extend(p['token'] for p in state['participants'].values())
    payloads={'report.json':(run/'report.json').read_bytes()}
    for turn in state['turns']:
        ident=turn['id']
        if not re.fullmatch(r'T[0-9a-f]+',ident):raise ValueError('Invalid task ID')
        p=run/(ident+'.trace.txt')
        if p.is_file():payloads[p.name]=p.read_bytes()
    for p in run.glob('implementation-*.diff'):payloads[p.name]=p.read_bytes()
    for p in run.glob('verification-*'):
        if p.is_file() and p.suffix in {'.json','.log'}:payloads[p.name]=p.read_bytes()
    verification=state.get('verification')
    if verification:
        candidate=Path(verification['cwd']).resolve()
        candidate.relative_to(run.resolve())
        for name,text in snapshot(candidate).items():payloads['candidate/'+name]=text.encode()
    if sum(len(v) for v in payloads.values())>4_000_000:raise ValueError('Evidence quota exceeded')
    for data in payloads.values():
        if any(secret.encode() in data for secret in secrets):raise ValueError('Secret detected; export refused')
    output.mkdir(parents=True)
    manifest={}
    for name,data in payloads.items():
        p=output/name;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(data)
        manifest[name]={'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()}
    (output/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps({'status':state['status'],'files':len(payloads),'bytes':sum(len(v) for v in payloads.values()),
                      'genesis_complete':state['status']=='accepted'}))


def main():
    parser=argparse.ArgumentParser();parser.add_argument('run',type=Path);parser.add_argument('output',type=Path)
    args=parser.parse_args();export(args.run.resolve(),args.output.resolve())


if __name__=='__main__':main()
