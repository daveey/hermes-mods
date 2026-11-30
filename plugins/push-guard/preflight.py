"""Pure captured CI preflight; no review, transport, path or merge authority.

Input inventories are assembled by the managed core read transport. This source
must be reviewed/recorded before armed use; installed bytes cannot self-approve.
"""


def required_checks(branch, rules):
    protection = branch.get('protection') if isinstance(branch, dict) else None
    checks = protection.get('required_status_checks') if isinstance(protection, dict) else None
    if not isinstance(checks, dict) or not isinstance(checks.get('contexts'), list):
        raise ValueError('Cannot establish classic required-check inventory')
    required = [(name, None) for name in checks['contexts']]
    add_requirements(required, checks.get('checks', []), 'app_id')
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get('type'), str) or not rule['type'].strip():
            raise ValueError('Malformed branch rule identity')
        if rule['type'] == 'required_status_checks':
            params = rule.get('parameters')
            if not isinstance(params, dict):
                raise ValueError('Malformed required-check rule parameters')
            add_requirements(required, params.get('required_status_checks'), 'integration_id')
    if any(not isinstance(name, str) or not name.strip() for name, _ in required):
        raise ValueError('Malformed required-check identity')
    return set(required)


def add_requirements(required, rows, key):
    if not isinstance(rows, list):
        raise ValueError('Malformed required-check list')
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('Malformed required-check entry')
        app = row.get(key)
        if app is not None and (type(app) is not int or app < -1 or app == 0):
            raise ValueError('Malformed required-check app identity')
        required.append((row.get('context'), app))


def check(data):
    head = data['head']
    required = required_checks(data['branch'], data['rules'])
    latest = {}
    for run in data['runs']:
        if (run.get('head_sha') != head or not isinstance(run.get('name'), str) or not run['name'].strip()
                or type(run.get('id')) is not int or run['id'] <= 0):
            raise ValueError('Check run does not identify the exact head')
        suite = run.get('check_suite')
        app = run.get('app')
        if (not isinstance(suite, dict) or type(suite.get('id')) is not int or suite['id'] <= 0
                or not isinstance(app, dict) or type(app.get('id')) is not int or app['id'] <= 0):
            raise ValueError('Check run lacks suite/app identity')
        key = (run['name'], app['id'], 'check', suite['id'])
        value = (run['id'], run.get('status') == 'completed' and run.get('conclusion') == 'success')
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    for status in data['statuses']:
        if (not isinstance(status.get('context'), str) or not status['context'].strip()
                or type(status.get('id')) is not int or status['id'] <= 0):
            raise ValueError('Malformed commit status')
        key = (status['context'], None, 'status', None)
        value = (status['id'], status.get('state') == 'success')
        if key not in latest or value[0] > latest[key][0]:
            latest[key] = value
    if not latest:
        raise ValueError('No exact-head CI evidence')
    for name, app in required:
        matches = [ok for (n, a, _, _), (_, ok) in latest.items() if n == name and (app in (None, -1) or a == app)]
        if not matches or not all(matches):
            raise ValueError('Required check missing or unsuccessful')
    if not required and not all(ok for _, ok in latest.values()):
        raise ValueError('All exact-head checks/statuses must succeed')
    return {'mode': 'required' if required else 'all', 'observed': len(latest)}
