"""Prototype left by the festival office. See brief.md for the delivery contract."""
def domains(data):
    return {s["id"]: [[room, start] for room in data["rooms"] for start in s["starts"]]
            for s in data["sessions"]}

def programme(data):
    return {}

def recover(data, base):
    return dict(base)
