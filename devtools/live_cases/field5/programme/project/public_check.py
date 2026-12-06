"""Verify the published opening-day brief; print one concrete failing requirement."""
import json
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parent
data = json.loads((ROOT/'festival.json').read_text())
api = runpy.run_path(str(ROOT/'planner.py'))


def booked_score(result, base=None):
    if not isinstance(result, dict):
        raise ValueError('the plan must map session IDs to placements')
    sessions = {s['id']:s for s in data['sessions']}
    incident = data['incident']
    if set(result)-sessions.keys():
        raise ValueError('unknown session IDs')
    room_claims, speaker_claims = {}, {}
    score = deviation = 0
    for sid, row in sessions.items():
        old = (base or {}).get(sid)
        committed = old is not None and old[1] < incident['cut']
        if committed and result.get(sid) != old:
            raise ValueError(f'{sid} has already started and cannot move')
        if sid not in result:
            continue
        room, start = result[sid]
        if (type(start) is not int or room not in data['rooms'] or start not in row['starts']
                or not set(row['needs']) <= set(data['rooms'][room])):
            raise ValueError(f'{sid} is outside its allowed placements')
        if base is not None and not committed and start < incident['cut']:
            raise ValueError(f'{sid} would start in the past')
        for slot in range(start,start+row['duration']):
            if slot >= data['slots'] or slot in data['closed'].get(room,[]):
                raise ValueError(f'{sid} needs unavailable room {room} at slot {slot}')
            if base is not None and not committed and (slot in incident['additional_closed'].get(room,[])
                                                       or slot in incident['unavailable'].get(row['speaker'],[])):
                raise ValueError(f'{sid} conflicts with the incident at slot {slot}')
            for claims, person in ((room_claims,room),(speaker_claims,row['speaker'])):
                if (person,slot) in claims:
                    raise ValueError(f'{sid} collides with {claims[person,slot]} on {person} at {slot}')
                claims[person,slot] = sid
        score += row['value']
        deviation += abs(start-row['preferred'])
    changes = sum(result.get(sid) != base.get(sid) for sid in sessions) if base is not None else 0
    return (score,changes,deviation)


def main(stage):
    if stage == 'eligibility':
        got = api['domains'](data)
        for row in data['sessions']:
            sid = row['id']
            expected = []
            for room, capabilities in sorted(data['rooms'].items()):
                for start in sorted(row['starts']):
                    window = range(start,start+row['duration'])
                    if (all(need in capabilities for need in row['needs']) and window.stop <= data['slots']
                            and all(slot not in data['closed'].get(room,[]) for slot in window)):
                        expected.append([room,start])
            if got.get(sid) != expected: raise ValueError(f'{sid}: expected {expected}, found {got.get(sid)}')
        if len(got) != len(data['sessions']): raise ValueError('unexpected session IDs')
    else:
        base = api['programme'](data)
        score = booked_score(base)
        if score != (62,0,13): raise ValueError(f'opening value/change/deviation is {score}, target (62,0,13)')
        if stage == 'recovery':
            result = api['recover'](data, json.loads(json.dumps(base)))
            score = booked_score(result,base)
            if score != (43,4,11): raise ValueError(f'incident value/change/deviation is {score}, target (43,4,11)')
        elif stage != 'programme':
            raise ValueError('unknown phase')
    print('verified '+stage)


if __name__ == '__main__':
    try: main(sys.argv[1])
    except Exception as error:
        print(f'{sys.argv[1]}: {error}'); sys.exit(1)
