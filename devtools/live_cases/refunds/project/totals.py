def net_cents(entries):
    """Each entry is (event_id, kind, positive_cents). Delivery is at least once."""
    return sum(cents for event_id, kind, cents in entries)
