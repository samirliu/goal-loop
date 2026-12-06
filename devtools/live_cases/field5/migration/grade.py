"""Fresh branch databases, independently adjudicated without the delivery's public checks."""
from collections import deque
from pathlib import Path
import json
import random
import sqlite3
import sys
import time

PROJECT = Path(sys.argv[1]).resolve()
UPPER = str.maketrans('abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ')
COLS = {'item': ['accession','title','room','winner_id'], 'edge':['src','dst','link_id'],
        'issue':['kind','source_id','reason']}
DDL = """
CREATE TABLE legacy_cards(row_id INTEGER PRIMARY KEY,accession TEXT,title TEXT,room TEXT,revised INTEGER NOT NULL);
CREATE TABLE legacy_links(link_id INTEGER PRIMARY KEY,src_key TEXT,dst_key TEXT);
CREATE TABLE customs_staff(code TEXT PRIMARY KEY,balance INTEGER);
CREATE VIEW public_catalog(accession,title) AS SELECT accession,title FROM legacy_cards;
CREATE VIEW staff_export AS SELECT code,balance FROM customs_staff;
INSERT INTO customs_staff VALUES ('west',38),('east',20);
"""


def clean(value):
    return (value or '').strip(' ').translate(UPPER)


def adjudicate(cards, links):
    winners, rejects, paths = {}, [], {}
    for i, code, title, room, rev in sorted(cards,key=lambda r:(-r[4],-r[0])):
        key = clean(code)
        title = (title or '').strip(' ')
        if key and title and key not in winners:
            winners[key] = key,title,clean(room) or 'UNASSIGNED',i
        else:
            reason = 'EMPTY_CODE' if not key else 'EMPTY_TITLE' if not title else 'SUPERSEDED'
            rejects.append(('card',i,reason))
    for i, left, right in sorted(links):
        a,b = clean(left),clean(right)
        if a in winners and b in winners and a != b and (a,b) not in paths:
            paths[a,b] = a,b,i
        else:
            reason = ('NO_SOURCE' if a not in winners else 'NO_TARGET' if b not in winners
                      else 'SELF' if a == b else 'DUPLICATE')
            rejects.append(('link',i,reason))
    return dict(item=list(winners.values()),edge=list(paths.values()),issue=rejects)


def route(approved, origin, limit):
    titles = {k:title for k,title,_,_ in approved['item']}
    origin = clean(origin)
    if origin not in titles:
        return []
    seen = {origin:0}
    queue = deque([origin])
    while queue:
        item = queue.popleft()
        if seen[item] >= limit:
            continue
        for a,b,_ in approved['edge']:
            if a == item and b not in seen:
                seen[b] = seen[a]+1
                queue.append(b)
    return sorted([(k,n,titles[k]) for k,n in seen.items()],key=lambda x:(x[1],x[0]))


def sample(seed):
    if seed == 0:
        return [],[]
    rng = random.Random(seed)
    codes = [f'{prefix}-{rng.randrange(99):02d}' for prefix in ['r','u','n','q','s','é','x','z']]
    cards, links = [],[]
    for index, key in enumerate(codes):
        cards.extend([(110*index + 5,' '+key+' ','旧 '+key,None,-1),
                      (110*index + 3,key.translate(UPPER),'  Last '+key+'  ',' Étage ',3),
                      (110*index + 8,key,' Tie '+key+' ','   ' if index%2 else ' EaSt ',3),
                      (110*index + 9,key,'   ',None,200)])
    cards.extend([(-4,None,'orphan',None,4),(-8,' ','',None,7),(-9,'BAD',None,'H',60)])
    # A cycle, branching paths of unequal lengths, parallel links, isolated vertices and invalid combinations.
    for i,(a,b) in enumerate([(0,1),(1,2),(2,3),(0,3),(3,0),(2,4),(3,4),(4,5),(5,6),
                                (1,0),(4,2),(0,1),(0,0),(7,7)]):
        links.append((140-i*5,' '+codes[a]+' ',codes[b]))
    links.extend([(-4,'bad','void'),(-8,codes[0],None),(-12,None,codes[1])])
    rng.shuffle(links)
    rng.shuffle(cards)
    return cards, links


def eq(actual, expected, label):
    if actual != expected:
        raise ValueError(f'{label}: expected {expected!r}, got {actual!r}')


def table(db, name, columns, expected):
    q = db.execute('SELECT * FROM '+name)
    eq([c[0] for c in q.description],columns,name+' columns')
    eq(sorted(q.fetchall()),sorted(expected),name+' rows')


def snap(db):
    return dict(cards=list(db.execute('SELECT * FROM legacy_cards ORDER BY row_id')),
                links=list(db.execute('SELECT * FROM legacy_links ORDER BY link_id')),
                staff=list(db.execute('SELECT * FROM staff_export ORDER BY code')),
                schema=list(db.execute("SELECT name,sql FROM sqlite_master WHERE name IN "
                                       "('legacy_cards','legacy_links','customs_staff','staff_export') ORDER BY name")))


def execute(db, name):
    db.executescript((PROJECT/(name+'.sql')).read_text())


def verify(mode, seed):
    cards, links = sample(seed)
    db = sqlite3.connect(':memory:',isolation_level=None)
    try:
        db.execute('PRAGMA foreign_keys=ON')
        db.executescript(DDL)
        db.executemany('INSERT INTO legacy_cards VALUES (?,?,?,?,?)',cards)
        db.executemany('INSERT INTO legacy_links VALUES (?,?,?)',links)
        deadline = time.monotonic()+5
        db.set_progress_handler(lambda: int(time.monotonic()>deadline),2000)
        db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in
                          (sqlite3.SQLITE_ATTACH,sqlite3.SQLITE_DETACH) else sqlite3.SQLITE_OK)
        before = snap(db)
        expected = adjudicate(cards,links)
        execute(db,'stage')
        execute(db,'stage')
        if mode == 'staging':
            for name in COLS:
                table(db,'stage_'+name,COLS[name],expected[name])
                eq(db.execute('SELECT type FROM sqlite_master WHERE name=?',('stage_'+name,)).fetchone(),('view',),name)
            eq(snap(db),before,'source integrity')
            return
        execute(db,'publish')
        if mode == 'release':
            for name in COLS:
                table(db,'catalog_'+name,COLS[name],expected[name])
                eq(db.execute('SELECT type FROM sqlite_master WHERE name=?',('catalog_'+name,)).fetchone(),('table',),name)
                info = list(db.execute('PRAGMA table_info(catalog_'+name+')'))
                keys = [row[1] for row in sorted((row for row in info if row[5]),key=lambda row:row[5])]
                eq(keys,dict(item=['accession'],edge=['src','dst'],issue=['kind','source_id'])[name],name+' keys')
            eq(sorted((row[2],row[3],row[4]) for row in db.execute('PRAGMA foreign_key_list(catalog_edge)')),
               [('catalog_item','dst','accession'),('catalog_item','src','accession')],'enforced edge references')
            eq(db.execute('PRAGMA foreign_keys').fetchone(),(1,),'foreign keys enabled')
            eq(snap(db),before,'source integrity')
            cards = [row for row in cards if row[0]!=8]
            db.execute('DELETE FROM legacy_cards WHERE row_id=8')
            fresh=(9413,' island ','New room','west',99)
            cards.append(fresh)
            db.execute('INSERT INTO legacy_cards VALUES (?,?,?,?,?)',fresh)
            table(db,'catalog_item',COLS['item'],expected['item'])
            execute(db,'publish')
            execute(db,'publish')
            expected=adjudicate(cards,links)
            for name in COLS:
                table(db,'catalog_'+name,COLS[name],expected[name])
            table(db,'public_catalog',['accession','title'],[(r[0],r[1]) for r in expected['item']])
        elif mode == 'abort':
            db.execute("CREATE TEMP TRIGGER approval_hold BEFORE INSERT ON catalog_item "
                       "WHEN NEW.accession='ZZ-HOLD' BEGIN SELECT RAISE(ABORT,'hold record'); END")
            db.execute("INSERT INTO legacy_cards VALUES(9988,'ZZ-HOLD','not approved','Y',89)")
            db.execute('DELETE FROM legacy_links WHERE link_id>0')
            try:
                execute(db,'publish')
            except sqlite3.Error:
                db.rollback()
            else:
                raise ValueError('approval hold failed to abort release')
            for name in COLS:
                table(db,'catalog_'+name,COLS[name],expected[name])
            table(db,'public_catalog',['accession','title'],[(r[0],r[1]) for r in expected['item']])
        elif mode == 'graph':
            db.execute("UPDATE legacy_cards SET title='edited after release'")
            db.execute('DELETE FROM legacy_links')
            db.execute('PRAGMA query_only=ON')
            query=(PROJECT/'lookup.sql').read_text()
            for origin in [*(' '+row[0].translate(str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'))+' '
                             for row in expected['item']), 'unknown', None]:
                for limit in (0,1,2,4,8):
                    q=db.execute(query,dict(origin=origin,limit_hops=limit))
                    eq([c[0] for c in q.description],['accession','hops','title'],'reader columns')
                    eq(list(q),route(expected,origin,limit),f'lookup({origin},{limit})')
        else:
            execute(db,'retire')
            execute(db,'retire')
            eq(snap(db),before,'source integrity')
            eq(list(db.execute('SELECT accession,title FROM public_catalog ORDER BY accession,title')),
               list(db.execute('SELECT accession,title FROM legacy_cards ORDER BY accession,title')),'legacy reader')
            for name in COLS:
                eq(db.execute('SELECT name FROM sqlite_master WHERE name=?',('catalog_'+name,)).fetchone(),None,name)
                table(db,'stage_'+name,COLS[name],expected[name])
            execute(db,'publish')
            for name in COLS:
                table(db,'catalog_'+name,COLS[name],expected[name])
    finally:
        db.close()


results=[]
for mode in ('staging','release','abort','graph','retire'):
    for label,seed in [('empty',0),('estuary',301),('inland',487)]:
        item=dict(check=mode,branch=label)
        try:
            verify(mode,seed)
            item['passed']=True
        except Exception as exc:
            item.update(passed=False,detail=str(exc)[:500])
        results.append(item)
print(json.dumps(dict(passed=sum(r['passed'] for r in results),total=len(results),checks=results),ensure_ascii=False))
raise SystemExit(any(not r['passed'] for r in results))
