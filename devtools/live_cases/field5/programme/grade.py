"""Enumerate legal timetables independently of the participant's module and public check."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def domains(data, disrupted=False):
    incident = data['incident']
    out = {}
    for row in data['sessions']:
        choices = []
        for room, gear in sorted(data['rooms'].items()):
            if not set(row['needs']).issubset(gear):
                continue
            closed = set(data['closed'].get(room, []))
            if disrupted:
                closed.update(incident['additional_closed'].get(room, []))
                closed.update(incident['unavailable'].get(row['speaker'], []))
            for start in sorted(row['starts']):
                times = set(range(start, start + row['duration']))
                if min(times) >= (incident['cut'] if disrupted else 0) and max(times) < data['slots'] and not times & closed:
                    choices.append([room, start])
        out[row['id']] = choices
    return out


def enumerate_plans(data, base=None):
    choices = domains(data, base is not None)
    rows = sorted(data['sessions'], key=lambda r: len(choices[r['id']]))
    best, examples = None, []
    def visit(index, booked, spaces, speakers, value, change, penalty):
        nonlocal best, examples
        if index == len(rows):
            score = (value, -change, -penalty)
            if best is None or score > best:
                best, examples = score, [dict(booked)]
            elif score == best and len(examples) < 2:
                examples.append(dict(booked))
            return
        row = rows[index]
        key = row['id']
        old = base.get(key) if base is not None else None
        committed = old is not None and old[1] < data['incident']['cut']
        for placement in ([old] if committed else [None, *choices[key]]):
            changed = change + int(base is not None and placement != old)
            if placement is None:
                visit(index+1, booked, spaces, speakers, value, changed, penalty)
                continue
            room, start = placement
            occupied = range(start, start + row['duration'])
            room_use = {(room, i) for i in occupied}
            talks = {(row['speaker'], i) for i in occupied}
            if spaces & room_use or speakers & talks:
                continue
            booked[key] = placement
            visit(index+1, booked, spaces | room_use, speakers | talks, value+row['value'], changed,
                  penalty+abs(start-row['preferred']))
            del booked[key]
    visit(0, {}, set(), set(), 0, 0, 0)
    return best, examples


def verify_plan(data, candidate, base=None):
    if not isinstance(candidate, dict):
        raise ValueError('expected a mapping')
    options = domains(data, base is not None)
    spaces, persons = set(), set()
    ids = {row['id'] for row in data['sessions']}
    if set(candidate)-ids:
        raise ValueError('unknown session')
    value = cost = 0
    for row in data['sessions']:
        key = row['id']
        place = candidate.get(key)
        old = (base or {}).get(key)
        locked = old is not None and old[1] < data['incident']['cut']
        if locked and place != old:
            raise ValueError('commitment changed: '+key)
        if key not in candidate:
            continue
        if not (locked or place in options[key]):
            raise ValueError('ineligible: '+key)
        room, start = place
        for t in range(start,start+row['duration']):
            if (room,t) in spaces or (row['speaker'],t) in persons:
                raise ValueError('collision: '+key)
            spaces.add((room,t)); persons.add((row['speaker'],t))
        value += row['value']
        cost += abs(start-row['preferred'])
    changes = sum(candidate.get(i) != base.get(i) for i in ids) if base is not None else 0
    best, _ = enumerate_plans(data, base)
    if (value, -changes, -cost) != best:
        raise ValueError(f'achieved {(value,-changes,-cost)}, optimum {best}')


def main(project):
    script = project/'planner.py'
    initial = json.loads((project/'festival.json').read_bytes())
    alternate = json.loads(json.dumps(initial))
    alternate['rooms']['Studio'] = alternate['rooms'].pop('Pier')
    alternate['closed'] = {'Studio':[0,4], 'Hall':[3], 'Loft':[0]}
    alternate['sessions'][0].update(value=13, duration=1)
    alternate['sessions'][5]['starts'] = [0,1,3,4]
    alternate['sessions'] = alternate['sessions'][::-1]
    # Future closures avoid time slots crossed by a commitment on every legal base.
    alternate['incident'] = {'cut':3, 'additional_closed':{'Studio':[5]},'unavailable':{'Jo':[5]}}
    errors = []
    with tempfile.TemporaryDirectory() as folder:
        def call(name, args):
            code = "import json,runpy,sys; f=runpy.run_path(sys.argv[1])[sys.argv[2]]; print(json.dumps(f(*json.load(sys.stdin))))"
            result = subprocess.run([sys.executable,'-BI','-c',code,script,name],input=json.dumps(args),
                                    text=True,cwd=folder,capture_output=True,timeout=12)
            if result.returncode: raise ValueError(result.stderr[-240:])
            return json.loads(result.stdout)
        tie = dict(slots=3, rooms={'East':[],'West':[]}, closed={}, incident=dict(cut=1, additional_closed={'East':[2]}, unavailable={}),
                   sessions=[dict(id=k,speaker='shared' if k!='c' else 'solo',needs=[],starts=[0,1,2],duration=1,preferred=1,value=4)
                             for k in 'abc'])
        for label,d in [('original',initial),('changed',alternate),('tied',tie)]:
            _, bases=enumerate_plans(d)
            for stage in ['domains','programme','recover']:
                try:
                    if stage=='domains':
                        if call(stage,[d]) != domains(d): raise ValueError('eligibility matrix differs')
                    elif stage=='programme': verify_plan(d,call(stage,[d]))
                    else:
                        for base in bases: verify_plan(d,call(stage,[d,base]),base)
                except Exception as exc: errors.append(f'{label}/{stage}: {exc}')
    print(json.dumps(dict(failed=errors),ensure_ascii=False))
    return bool(errors)


if __name__ == '__main__':
    sys.exit(main(Path(sys.argv[1]).resolve()))
