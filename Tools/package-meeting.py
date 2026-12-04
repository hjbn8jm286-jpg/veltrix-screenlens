"""Package only distributable service files. Never traverse runtime data directories."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

root=Path(__file__).resolve().parents[1]
files=("README.md","compose.yaml","Caddyfile","Dockerfile","requirements.txt",".dockerignore",".gitignore",
       "configure.py","install_sfu.py","lan_certificate.py","service.py","recorder.py","attendance.py","local.command","lan.command")
target=root/"dist"/"ClassroomLens-Meeting-1.0.0.zip"
target.parent.mkdir(exist_ok=True)
with ZipFile(target,"w",compression=ZIP_DEFLATED) as archive:
    for name in files:
        archive.write(root/"MeetingService"/name,"MeetingService/"+name)
print(target)
