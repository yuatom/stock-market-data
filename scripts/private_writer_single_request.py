"""Reserve a private relay request before supplier access. Never touches Store main.

The caller owns GitHub caller, source, Store identity and exclusivity checks.
A received duplicate or an indeterminate Git response is never authorization
to send a provider request, even if readback sees our commit afterward.
"""
import re
from scripts import retained_price_only_slots as git_store

CLAIM_PREFIX = 'refs/heads/collector-request-attempts/v1/'
RELAY_ROUTES = frozenset({'collector-requests', 'maintenance-requests', 'discovery-requests'})


def request_ref(route, request_day, request_id):
    if (route not in RELAY_ROUTES or not isinstance(request_id,str) or
            not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',request_id)):
        raise ValueError('invalid private one-use request')
    identity=dict(route=route,request_day=git_store.day(request_day),request_id=request_id)
    return CLAIM_PREFIX+git_store.sha(git_store.encode(identity))


def reserve(store, *, route, request_day, request_id, payload_sha, run_id, authority):
    try:
        if (route not in RELAY_ROUTES or not git_store.oid(payload_sha)
                or not isinstance(request_id, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}', request_id)
                or not isinstance(run_id, str) or not re.fullmatch(r'[1-9][0-9]{0,19}', run_id)):
            return 'unverified'
        identity = dict(route=route, request_day=git_store.day(request_day), request_id=request_id)
        ref = request_ref(route,request_day,request_id)
        if authority() is not True:
            return 'not_authorized'
        if git_store.remote(store, ref) is not None:
            return 'existing'
        data = git_store.encode(dict(schema_version=1, identity=identity, payload_sha=payload_sha, run_id=run_id))
        oid = git_store._commit(store, None, {'request.json': data})
        if git_store.read(store, oid, 'request.json') != data or authority() is not True:
            return 'unverified'
        result = git_store.git(store, 'push', '--porcelain', '--atomic',
            '--force-with-lease=' + ref + ':' + git_store.ZERO, 'origin', f'{oid}:{ref}')
        created = [line.split('\t') for line in result.stdout.decode('ascii').splitlines() if '\t' in line]
        if (len(created) == 1 and len(created[0]) == 3 and created[0][0] == '*'
                and created[0][1] == oid + ':' + ref and git_store.remote(store, ref) == oid):
            return 'reserved'
        return 'unverified'
    except Exception:
        return 'unverified'
