"""Metadata-only Dropbox inventory. pip install dropbox.
Set DROPBOX_ACCESS_TOKEN locally (files.metadata.read scope).
Run: python scripts/calcium_inventory.py --output inventory
Never downloads files. Keep output private.
"""
import argparse, os, re, json, csv, sqlite3, time
from pathlib import Path
ROOTS = ['/Red Mouse/DSU Imaging', '/DSU Imaging', '/Curtis_data']
FRAME = re.compile(r'^(.*?)(_thumb)?_t(\d+)\.tiff?$', re.I)
DATE = re.compile(r'(?<!\d)(\d{6}|\d{4}_\d{2}_\d{2})(?!\d)')
AGE = re.compile(r'(?<![a-z0-9])p(\d+)(?!\d)', re.I)
def scan(db, client, root):
    import dropbox
    state = db.execute('select cursor, done from checkpoints where root=?',(root,)).fetchone()
    if state and state[1]: return
    cursor = state[0] if state else None
    while True:
        try:
            page = client.files_list_folder_continue(cursor) if cursor else client.files_list_folder(root, recursive=True, limit=2000)
        except dropbox.exceptions.RateLimitError as exc:
            time.sleep(max(1, exc.backoff or 5)); continue
        with db:
            for e in page.entries:
                if isinstance(e, dropbox.files.FileMetadata):
                    db.execute('insert or replace into files values (?,?,?,?,?,?)',(root,e.path_display or e.path_lower,e.name,e.size,e.content_hash,e.id))
            db.execute('insert or replace into checkpoints values (?,?,?)',(root,page.cursor,int(not page.has_more)))
        cursor=page.cursor
        if not page.has_more: break
def export(db,out):
    from collections import defaultdict
    rows=list(db.execute('select root,path,name,size,hash,id from files order by path'))
    groups=defaultdict(lambda: {'frames':set(),'thumbs':0,'bytes':0,'hashes':set()})
    days=defaultdict(lambda: {'bytes':0,'files':0,'analysis':[],'red':[],'acquisitions':[]})
    with (out/'files.csv').open('w',newline='') as f:
        w=csv.writer(f);w.writerow(['root','path','name','bytes','content_hash','id']);w.writerows(rows)
    for root,path,name,size,h,id in rows:
        parent=path.rsplit('/',1)[0]
        dates=DATE.findall(parent[len(root):]); date=dates[0] if dates else 'unknown'
        key=(root,date); d=days[key];d['bytes']+=size;d['files']+=1
        low=path.lower()
        if re.search(r'\.(roi|zip|mat|ijm|csv|nd|m)$|delta.?f|dff|/analysis/',low): d['analysis'].append(path)
        if re.search(r'tritc|td.?tom',low) and not 'thumb' in low: d['red'].append(path)
        m=FRAME.match(name)
        if not m: continue
        prefix,thumb,number=m.groups()
        a=groups[(root,date,parent,prefix)]
        a['bytes']+=size
        if thumb: a['thumbs']+=1
        else:
            a['frames'].add(int(number))
            if h: a['hashes'].add(h)
    seen={}
    for (root,date,parent,prefix),a in groups.items():
        frames=a.pop('frames'); hashes=a.pop('hashes')
        last=max(frames,default=0)
        missing=sorted(set(range(1,last+1))-frames)
        age=AGE.search(parent+'/'+prefix)
        channel='TRITC' if re.search(r'tritc|td.?tom',parent+'/'+prefix,re.I) else 'FITC' if re.search(r'fitc|ftic|fluo4',parent+'/'+prefix,re.I) else 'unknown'
        fingerprint=tuple(sorted(hashes)) if hashes and len(hashes)==len(frames) else None
        duplicate=seen.get(fingerprint) if fingerprint else None
        if fingerprint and not duplicate: seen[fingerprint]=parent+'/'+prefix
        days[(root,date)]['acquisitions'].append(dict(path=parent,prefix=prefix,age=age.group(0) if age else None,channel=channel,frames=len(frames),last_frame=last,missing=missing,duplicate_candidate=duplicate,**a))
    report=[dict(root=k[0],directory_date=k[1],**v) for k,v in sorted(days.items())]
    (out/'inventory.json').write_text(json.dumps(report,indent=2))
    with (out/'trials.csv').open('w',newline='') as f:
        fields=['root','directory_date','path','prefix','age','channel','frames','last_frame','missing','thumbs','bytes','duplicate_candidate']
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for d in report:
            for a in d['acquisitions']: w.writerow(dict(root=d['root'],directory_date=d['directory_date'],**a))
def main():
    import dropbox
    p=argparse.ArgumentParser();p.add_argument('--output',default='inventory');args=p.parse_args()
    out=Path(args.output);out.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(out/'checkpoint.sqlite')
    db.execute('create table if not exists files(root text,path text,name text,size integer,hash text,id text,primary key(root,path))')
    db.execute('create table if not exists checkpoints(root text primary key,cursor text,done integer)')
    client=dropbox.Dropbox(os.environ['DROPBOX_ACCESS_TOKEN'])
    try:
        for root in ROOTS: scan(db,client,root)
    finally:
        export(db,out)
        db.close()
if __name__=='__main__': main()
