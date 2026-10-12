"""Existing non-concurrency edit scenarios read a current version before submitting.

CAS/stale-client tests call PATCH directly with their deliberately captured revision.
"""


def edit_pn(client, path, *, json, **kwargs):
    response = client.get(path)
    payload = dict(json)
    if response.status_code == 200:
        payload.setdefault("expected_catalog_revision", response.json()["catalog_revision"])
    return client.patch(path, json=payload, **kwargs)
