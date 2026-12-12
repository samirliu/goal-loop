def legacy(n):
    return 2 ** n


def bounded(n):
    return min(2 ** n, 30)


ROUTES = {
    "Alerts": legacy,
    "Billing": legacy,
    "Catalog": legacy,
    "Dispatch": legacy,
    "Events": legacy,
    "Archive": legacy,
}
