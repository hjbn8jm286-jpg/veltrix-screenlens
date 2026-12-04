import hashlib,json,os,platform,sys,tarfile,tempfile,urllib.request,shutil
from pathlib import Path
if platform.machine()!="arm64":sys.exit("Install livekit-server and run local.command again.")
version=int(platform.mac_ver()[0].split(".")[0])
tag="arm64_tahoe" if version>=26 else "arm64_sequoia"
# Pinned arm64 bottles for LiveKit v1.13.11. Verify before extraction.
bottles={'arm64_sequoia': {'sha256': '1268330c7264fcc1626f673f5abb8cb1a1691344ac171f1941014c45fe4da214', 'url': 'https://ghcr.io/v2/homebrew/core/livekit/blobs/sha256:1268330c7264fcc1626f673f5abb8cb1a1691344ac171f1941014c45fe4da214'}, 'arm64_tahoe': {'sha256': 'ba586eebd42a04aa93caf13f2ec639226e7b7b80687ebe1a581d48a43714c339', 'url': 'https://ghcr.io/v2/homebrew/core/livekit/blobs/sha256:ba586eebd42a04aa93caf13f2ec639226e7b7b80687ebe1a581d48a43714c339'}}
bottle=bottles[tag]
token=json.load(urllib.request.urlopen("https://ghcr.io/token?service=ghcr.io&scope=repository:homebrew/core/livekit:pull"))["token"]
with tempfile.TemporaryDirectory() as tmp:
    archive=Path(tmp)/"server.tgz"
    with urllib.request.urlopen(urllib.request.Request(bottle["url"],headers={"Authorization":"Bearer "+token})) as r,archive.open("wb") as f:shutil.copyfileobj(r,f)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=bottle["sha256"]:sys.exit("Download checksum mismatch")
    dest=Path(sys.argv[1])
    with tarfile.open(archive) as bundle:
        item=next(m for m in bundle if m.isfile() and m.name.endswith("/bin/livekit-server"))
        with tempfile.NamedTemporaryFile(dir=dest.parent,delete=False) as out:shutil.copyfileobj(bundle.extractfile(item),out)
    os.chmod(out.name,0o700);os.replace(out.name,dest)
