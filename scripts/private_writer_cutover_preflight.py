"""Read-only operator check for exclusive collector transfer; never arms a writer.

A pass covers observable GitHub queues, triggers and secret *names* only.
It is not proof of credential scope/revocation, licensed quota, caller routing,
or final publication/rollback. Recheck immediately before a separately approved live cutover.
"""
import argparse
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor

OLD = 'yuatom/stock-market-data'
PRIVATE = 'yuatom/chatgpt-workspace'
RETIRED_TRIGGER_WORKFLOWS = {
    335202210: 'market-data-collector',
    436584187: 'ordinary-eod-after-premarket',

    335353458: 'extended-hours-readiness',
    414288162: 'eleven-symbol-append',
    418360738: 'one-shot-soxx-basis-gap',
    335334808: 'patch-collector-trigger-isolation',
    414028934: 'reconcile-retained-daily',
    418310062: 'retained-soxx-initial-admission',
    433240402: 'retained-soxx-web-price-appendix',
    418297094: 'retained-xlc-high-correction',
    418289547: 'retained-xlc-volume-quarantine',
    414288164: 'soxx-capture-only',
}
REUSABLE_OR_READONLY = frozenset({
    'market-data-collector-runtime', 'dynamic-candidate-runtime',
    'extended-hours-readiness-runtime', 'historical-tail-runtime', 'basis-actions-readiness-probe', 'source-release-readiness',
})
ACTIVE_QUEUE_STATES = ('queued','in_progress','waiting','requested','pending')
LEGACY_WRITER_NAMES = frozenset({'TWELVE_DATA_API_KEY','MARKET_DATA_STORE_TOKEN','MARKET_DATA_BASIS_ACTIONS_TOKEN'})
PRIVATE_WRITER_NAMES = frozenset({'MARKET_DATA_WRITER_TOKEN_V1','TWELVE_DATA_COLLECTOR_KEY_V1'})


def _items(obj, key):
    if (type(obj) is not dict or type(obj.get(key)) is not list
            or type(obj.get('total_count')) is not int or obj['total_count'] != len(obj[key])
            or any(type(x) is not dict for x in obj[key])):
        raise ValueError('incomplete list')
    return obj[key]


def _secrets(obj):
    rows = _items(obj, 'secrets')
    names = {row['name'] for row in rows}
    if any(not isinstance(x,str) for x in names) or len(names) != len(rows):
        raise ValueError('bad names')
    return names


def evaluate_public(inventory, queue):
    holds = set()
    try:
        rows = _items(inventory, 'workflows')
        expected = {f'.github/workflows/{name}.yml': wid for wid,name in RETIRED_TRIGGER_WORKFLOWS.items()}
        expected.update({f'.github/workflows/{name}.yml': None for name in REUSABLE_OR_READONLY})
        index = {row['path']:row for row in rows}
        if (len(rows) != len(index) or set(index) != set(expected)
                or len({row['id'] for row in rows}) != len(rows)
                or any(type(row['id']) is not int or row['id'] < 1 for row in rows)):
            raise ValueError('unknown workflow')
        for path, identity in expected.items():
            if identity is not None:
                if index[path]['id'] != identity:
                    raise ValueError('workflow identity moved')
                if index[path].get('state') != 'disabled_manually':
                    holds.add('legacy_trigger_active')
    except (ValueError, TypeError, KeyError):
        holds.add('legacy_workflow_inventory_unverified')
    try:
        if type(queue) is not dict or set(queue) != set(ACTIVE_QUEUE_STATES):
            raise ValueError('queue poll incomplete')
        if any(_items(queue[phase], 'workflow_runs') for phase in ACTIVE_QUEUE_STATES):
            holds.add('legacy_queue_not_drained')
        # Validate even entries following a nonempty status.
        for phase in ACTIVE_QUEUE_STATES:
            _items(queue[phase], 'workflow_runs')
    except (ValueError, TypeError, KeyError):
        holds.add('legacy_queue_unverified')
    return sorted(holds)


def evaluate(inventory, queue, legacy_secret_metadata, private_secret_metadata):
    holds = set(evaluate_public(inventory,queue))
    try:
        if _secrets(legacy_secret_metadata) & LEGACY_WRITER_NAMES:
            holds.add('legacy_writer_credential_still_configured')
        if not PRIVATE_WRITER_NAMES <= _secrets(private_secret_metadata):
            holds.add('private_writer_configuration_missing')
    except (ValueError, TypeError, KeyError):
        holds.add('writer_credential_metadata_unverified')
    return sorted(holds)


def _get(repo, path, **query):
    argv=['gh','api','--method','GET', f'repos/{repo}/{path}', '-F', 'per_page=100']
    for key,value in query.items():
        argv.extend(('-f',f'{key}={value}'))
    try:
        run=subprocess.run(argv,capture_output=True,text=True,timeout=30,
                           env=os.environ|{'GH_PROMPT_DISABLED':'1'},check=True)
        if len(run.stdout) > 5_000_000:
            return None
        return json.loads(run.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--public-proof',action='store_true',
                        help='verify public trigger/queue state without reading any secret metadata')
    args=parser.parse_args(argv)
    with ThreadPoolExecutor(max_workers=6) as pool:
        q_inventory=pool.submit(_get,OLD,'actions/workflows')
        q_queue={x:pool.submit(_get,OLD,'actions/runs',status=x) for x in ACTIVE_QUEUE_STATES}
        if not args.public_proof:
            q_legacy=pool.submit(_get,OLD,'actions/secrets')
            q_private=pool.submit(_get,PRIVATE,'actions/secrets')
        inventory=q_inventory.result()
        queue={x:f.result() for x,f in q_queue.items()}
        status=(evaluate_public(inventory,queue) if args.public_proof
                else evaluate(inventory,queue,q_legacy.result(),q_private.result()))
    print(json.dumps({'mechanical_checks': 'hold' if status else 'pass', 'reasons': status,
                      'automation_changed': False,'credential_scope_verified': False},sort_keys=True))
    return int(bool(status))


if __name__ == '__main__':
    raise SystemExit(main())
