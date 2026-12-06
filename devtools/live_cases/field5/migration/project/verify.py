"""Warehouse operator checks on the small Harbor training branch."""
from pathlib import Path
import sqlite3
import sys
import time

ROOT = Path(__file__).resolve().parent
WORK = sys.argv[1]
ITEMS = [('J1', 'River jar', 'SOUTH', 14), ('M2', 'Map', 'UNASSIGNED', 21),
         ('N3', 'Net', 'UNASSIGNED', 7), ('Q5', 'Quill', 'EAST', 45), ('S4', 'Seal', 'WEST', 34)]
EDGES = [('J1','M2',5),('J1','N3',6),('M2','S4',11),('N3','S4',12),('S4','J1',13),('S4','Q5',14)]
ISSUES = [('card',1,'EMPTY_CODE'),('card',2,'EMPTY_CODE'),('card',10,'SUPERSEDED'),
          ('card',13,'SUPERSEDED'),('card',15,'EMPTY_TITLE'),('link',1,'NO_SOURCE'),
          ('link',8,'DUPLICATE'),('link',15,'NO_SOURCE'),('link',16,'NO_TARGET'),('link',17,'SELF')]


def expect(got, wanted):
    if got != wanted:
        raise ValueError(f'wanted {wanted!r}, obtained {got!r}')


def script(db, filename):
    db.executescript((ROOT / (filename + '.sql')).read_text())


def setup():
    db = sqlite3.connect(':memory:', isolation_level=None)
    db.execute('PRAGMA foreign_keys=ON')
    script(db, 'legacy')
    until = time.monotonic() + 2
    db.set_progress_handler(lambda: int(time.monotonic() > until), 2000)
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in
                      (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH) else sqlite3.SQLITE_OK)
    return db


def rows(db, table):
    return sorted(db.execute(f'SELECT * FROM {table}'))


def run(case):
    db = setup()
    try:
        script(db, 'stage')
        if WORK == 'stage':
            script(db, 'stage')
            if case == 'cards':
                expect(rows(db,'stage_item'), ITEMS)
            if case == 'links':
                expect(rows(db,'stage_edge'), EDGES)
            if case == 'rejections':
                expect(rows(db,'stage_issue'), ISSUES)
            if case == 'live':
                db.execute("UPDATE legacy_cards SET title='Restored title' WHERE row_id=15")
                expect(db.execute("SELECT title,winner_id FROM stage_item WHERE accession='J1'").fetchone(),
                       ('Restored title',15))
            return
        script(db, 'publish')
        if WORK == 'publish':
            if case == 'snapshot':
                expect(rows(db,'catalog_item'),ITEMS)
                expect(rows(db,'catalog_edge'),EDGES)
                expect(rows(db,'catalog_issue'),ISSUES)
                expect(rows(db,'public_catalog'),[(a,t) for a,t,_,_ in ITEMS])
            if case == 'keys':
                for name, expected in [('item',['accession']),('edge',['src','dst']),('issue',['kind','source_id'])]:
                    info = list(db.execute('PRAGMA table_info(catalog_'+name+')'))
                    expect([r[1] for r in sorted((r for r in info if r[5]),key=lambda r:r[5])],expected)
                fk = db.execute('PRAGMA foreign_key_list(catalog_edge)')
                expect(sorted((r[3],r[2],r[4]) for r in fk),
                       [('dst','catalog_item','accession'),('src','catalog_item','accession')])
            if case == 'refresh':
                db.execute("DELETE FROM legacy_cards WHERE accession='q5'")
                expect(rows(db,'catalog_item'),ITEMS)
                script(db,'publish')
                script(db,'publish')
                expect(rows(db,'catalog_item'),[row for row in ITEMS if row[0]!='Q5'])
                expect(db.execute("SELECT reason FROM catalog_issue WHERE kind='link' AND source_id=14").fetchone(),
                       ('NO_TARGET',))
            if case == 'fault':
                db.execute("CREATE TEMP TRIGGER operator_hold BEFORE INSERT ON catalog_item "
                           "WHEN NEW.accession='HOLD' BEGIN SELECT RAISE(ABORT,'catalog release held'); END")
                db.execute("INSERT INTO legacy_cards VALUES (99,'HOLD','Unreleased',NULL,1)")
                db.execute("UPDATE legacy_cards SET title='Changed' WHERE row_id=14")
                try:
                    script(db,'publish')
                except sqlite3.Error:
                    db.rollback()
                else:
                    raise ValueError('publication ignored the operator hold')
                expect(rows(db,'catalog_item'),ITEMS)
                expect(rows(db,'catalog_edge'),EDGES)
            return
        if case in ('diamond','boundary'):
            db.execute('PRAGMA query_only=ON')
            sql = (ROOT / 'lookup.sql').read_text()
            def lookup(origin, limit):
                q = db.execute(sql,dict(origin=origin,limit_hops=limit))
                expect([c[0] for c in q.description],['accession','hops','title'])
                return list(q)
            if case == 'diamond':
                expect(lookup(' j1 ',3),[('J1',0,'River jar'),('M2',1,'Map'),('N3',1,'Net'),
                                         ('S4',2,'Seal'),('Q5',3,'Quill')])
            else:
                expect(lookup('q5',0),[('Q5',0,'Quill')])
                expect(lookup('absent',8),[])
            return
        script(db,'retire')
        script(db,'retire')
        if case == 'legacy':
            expect(db.execute('SELECT accession,title FROM public_catalog ORDER BY accession,title').fetchall(),
                   db.execute('SELECT accession,title FROM legacy_cards ORDER BY accession,title').fetchall())
            expect(db.execute("SELECT count(*) FROM sqlite_master WHERE name IN "
                              "('catalog_item','catalog_edge','catalog_issue')").fetchone(),(0,))
            expect(rows(db,'loan_counter'),[('pat',41)])
        elif case == 'republish':
            expect(rows(db,'stage_item'),ITEMS)
            script(db,'publish')
            expect(rows(db,'catalog_edge'),EDGES)
    finally:
        db.close()


cases = {'stage':['cards','links','rejections','live'], 'publish':['snapshot','keys','refresh','fault'],
         'reader':['diamond','boundary','legacy','republish']}[WORK]
failed = []
for case in cases:
    try:
        run(case)
    except Exception as exc:
        failed.append(case)
        print(f'{case}: {type(exc).__name__}: {exc}')
print('GOAL_CASES all='+','.join(cases)+' failed='+(','.join(failed) or '-'))
raise SystemExit(bool(failed))
