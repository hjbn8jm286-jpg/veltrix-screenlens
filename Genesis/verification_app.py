"""Real independent application participant: fixed-command Python test verification.

Local trusted parent launches one process per request. Secrets travel via stdin,
never argv or transcript. This is a service application, not MedCore or a GUI.
"""
import hashlib
import json
import os
import sys
from pathlib import Path
from .protocol import RoomLedger
from .run import verify, tree_hash, save


def main():
    raw=sys.stdin.buffer.read(700000)
    request=json.loads(raw)
    folder=Path(request['run_dir']).resolve()
    ledger=RoomLedger(folder/'room.sqlite3')
    token=request['token'];turn=request['round']
    record_path=folder/('application-'+str(turn)+'.json')
    record=json.loads(record_path.read_text())
    if (record.get('state')!='running' or record.get('pid')!=os.getpid()
            or record.get('challenge')!=request['challenge']
            or record.get('input_sha256')!=tree_hash(request['files'])):
        raise RuntimeError('Application launch record mismatch')
    ledger.join(token)
    ledger.publish(token,'status',{'pid':os.getpid(),'application':'vlens.verification/0.0.1',
        'operation':'unittest.verify','challenge_sha256':hashlib.sha256(request['challenge'].encode()).hexdigest()},
        'app-handshake-'+str(turn))
    ledger.publish(token,'progress',{'state':'running','round':turn},'app-start-'+str(turn))
    try:
        receipt=verify(folder,request['files'],turn)
        ledger.publish(token,'review', {k:v for k,v in receipt.items() if k!='output'},'app-result-'+str(turn))
    finally:
        ledger.leave(token)
        ledger.close()
    observation={'participant_id':record['participant_id'],'pid':os.getpid(),
        'handshake':'local pipe challenge matched','independent_process':True,
        'attestation':'trusted same-user parent; no OS code signature attestation'}
    # Persist successful completion before replying. Parent crash/pipe failure
    # cannot require a second execution of a completed verification request.
    record.update(state='completed',receipt=receipt,observation=observation)
    save(record_path,record)
    print(json.dumps({'pid':os.getpid(),'challenge':request['challenge'],'receipt':receipt}))


if __name__=='__main__':main()
