"""Conserve real CP tests in an explicitly required trusted-private lane.

The public lane never imports private CP source. Selection uses pytest's resolved
fixture closure, so indirect cp_home / cp_service consumers cannot escape it.
This selects tests, not authority: the real fixture still fails if unavailable.
"""
import os
import pytest

LANES = ('public', 'trusted-private', 'all')


def pytest_addoption(parser):
    parser.addoption('--terminal-cp-lane', choices=LANES,
                     default=os.environ.get('UT_TEST_CP_LANE', 'public'),
                     help='public excludes only real-CP fixtures; trusted-private requires them; all runs both')


def pytest_configure(config):
    config.addinivalue_line('markers', 'cp_integration: requires genuine private CP and disposable PostgreSQL')
    lane = config.getoption('--terminal-cp-lane')
    if lane not in LANES:
        raise pytest.UsageError(f'Invalid UT_TEST_CP_LANE: {lane!r}')


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    lane = config.getoption('--terminal-cp-lane')
    selected, excluded = [], []
    private_ids = []
    for item in items:
        private = 'cp_service' in getattr(item, 'fixturenames', ())
        if private:
            item.add_marker('cp_integration')
        private = private or item.get_closest_marker('cp_integration') is not None
        if private:
            private_ids.append(item.nodeid)
        keep = lane == 'all' or private == (lane == 'trusted-private')
        (selected if keep else excluded).append(item)
    # Retain an auditable, exact-node inventory on each collection, never a skip.
    config._terminal_cp_inventory = (lane, tuple(private_ids), tuple(i.nodeid for i in excluded))
    if excluded:
        config.hook.pytest_deselected(items=excluded)
        items[:] = selected
    if lane == 'trusted-private' and not private_ids:
        raise pytest.UsageError('trusted-private CP lane collected no genuine CP tests')
    if lane == 'trusted-private' and not config.getoption('collectonly'):
        skipped = [item.nodeid for item in selected if item.get_closest_marker('skip')]
        if skipped:
            raise pytest.UsageError('trusted-private CP lane requires execution, not skips: ' + ', '.join(skipped))


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    result = yield
    report = result.get_result()
    if (item.config.getoption('--terminal-cp-lane') == 'trusted-private'
            and item.get_closest_marker('cp_integration') is not None
            and report.skipped):
        report.outcome = 'failed'
        if hasattr(report, 'wasxfail'):
            del report.wasxfail
        report.longrepr = 'trusted-private CP integration must execute, not skip: ' + str(report.longrepr)


def pytest_terminal_summary(terminalreporter, config):
    lane, private_ids, excluded = getattr(config, '_terminal_cp_inventory', ('unknown', (), ()))
    terminalreporter.write_sep('-', f'terminal CP lane={lane}; real-CP inventory={len(private_ids)}; deselected={len(excluded)}')
    if lane == 'public' and private_ids:
        terminalreporter.write_line('NOT full integration qualification: trusted-private exact-head evidence is required.')
    for nodeid in private_ids:
        terminalreporter.write_line('CP-INTEGRATION ' + nodeid)
