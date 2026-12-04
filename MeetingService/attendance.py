"""Export persisted media connection intervals without exposing credentials."""
import argparse
import csv
from pathlib import Path
import sqlite3
import sys

p=argparse.ArgumentParser()
p.add_argument("database",type=Path)
p.add_argument("--room",help="Filter by room ID")
args=p.parse_args()
db=sqlite3.connect(args.database.resolve().as_uri()+"?mode=ro",uri=True)
writer=csv.writer(sys.stdout)
writer.writerow(["room","member_id","display_name","role","media_direction","joined_utc","left_utc","connected_seconds"])
query="""SELECT v.room,m.id,m.name,m.role,v.lane,datetime(v.joined,'unixepoch'),datetime(v.left_at,'unixepoch'),
max(0,coalesce(v.left_at,unixepoch())-v.joined) FROM visits v JOIN members m ON v.member=m.id """
for row in db.execute(query+("WHERE v.room=? " if args.room else "")+"ORDER BY v.joined", (args.room,) if args.room else ()):
    # Neutralize spreadsheet formulas in user-supplied display names.
    row=list(row)
    if row[2].lstrip().startswith(("=","+","-","@")):row[2]="'"+row[2]
    writer.writerow(row)
db.close()
