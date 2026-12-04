"""Create a private local CA and a short-lived server certificate for this Mac."""
import ipaddress
import os
from pathlib import Path
import re
import subprocess
import sys

folder=Path(sys.argv[1])
name=sys.argv[2]
address=ipaddress.ip_address(sys.argv[3])
if not re.fullmatch(r"[A-Za-z0-9-]+\.local",name):raise SystemExit("Invalid local hostname")
os.umask(0o077)
def openssl(*args):
    subprocess.run(["/usr/bin/openssl",*map(str,args)],cwd=folder,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
if not (folder/"ClassroomLens-CA.crt").exists():
    (folder/"ca.cnf").write_text("[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=ca\n[dn]\nCN=ClassroomLens Local Meeting CA\n[ca]\nbasicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n")
    openssl("req","-x509","-config","ca.cnf","-newkey","rsa:3072","-nodes","-sha256","-days","730","-keyout","ca.key","-out","ClassroomLens-CA.crt")
(folder/"server.ext").write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:"+name+",IP:"+str(address)+"\n")
openssl("req","-new","-newkey","rsa:2048","-nodes","-keyout","server.key","-out","server.csr","-subj","/CN="+name)
openssl("x509","-req","-in","server.csr","-CA","ClassroomLens-CA.crt","-CAkey","ca.key","-CAcreateserial","-days","90","-sha256","-extfile","server.ext","-out","server.crt")
