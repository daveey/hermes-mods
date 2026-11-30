"""Canonical producer -> local Desktop mirror -> real core answer authority."""

import json

import pytest

from test_kanban_mirror_release_core import (
    real, no_instant_review, stopped, click, status, mandates,
)
from test_withdrawal import core


def canonical(kb, c):
    from hermes_cli import kanban_release_offer as offers
    task = stopped(kb, c, ask=None)
    result = offers.file(c, task, code=None, gateway="gateway-a")
    assert result["outcome"] == "offered"
    return task


@pytest.mark.parametrize("label,value,expected", [("Release", "release", "ready"), ("Don't", "dont", "triage")])
def test_canonical_offer_local_answer_uses_core_authority(real, label, value, expected):
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        ask = c.execute("SELECT human_request FROM tasks WHERE id=?", (task,)).fetchone()[0]
        mirror, op = click(mod, store, path, label)
        receipt = mirror.deliver(op)
        assert receipt["value"] == value
        assert status(c, task) == expected
        assert mirror.readback(op, receipt)
        counts = tuple(c.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                       for table in ("task_events", "task_comments"))
        assert mirror.deliver(op) == receipt
        assert counts == tuple(c.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
                               for table in ("task_events", "task_comments"))
        kind = "card_answer_released" if value == "release" else "card_answer_declined"
        payload = json.loads(c.execute("SELECT payload FROM task_events WHERE task_id=? AND kind=?",
                                       (task, kind)).fetchone()[0])
        assert payload["card_answer"]["operationId"] == op["operationId"]
        if value == "release":
            assert len(mandates(c, task)) == 1
            assert receipt["released"] == task
        else:
            assert not mandates(c, task)
            assert c.execute("SELECT human_request FROM tasks WHERE id=?", (task,)).fetchone()[0] == ask
            assert not c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind='unblocked'", (task,)).fetchone()
    finally:
        c.close()


@pytest.mark.parametrize("label", ["Release", "Don't"])
@pytest.mark.parametrize("change", ["ask", "episode", "filing"])
def test_canonical_offer_local_answer_keeps_authentic_snapshot_gates(real, label, change):
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        mirror, op = click(mod, store, path, label)
        with kb.write_txn(c):
            if change == "ask":
                ask = json.loads(c.execute("SELECT human_request FROM tasks WHERE id=?", (task,)).fetchone()[0])
                ask["scope"] += " changed"
                c.execute("UPDATE tasks SET human_request=? WHERE id=?", (json.dumps(ask), task))
            elif change == "episode":
                kb._append_event(c, task, "promoted_manual", {"actor": "fixture", "reason": "new episode"})
                kb._append_event(c, task, "spend_budget_triaged", {"reason": "stopped again", "cause": "scope_stopped"})
            else:
                c.execute("DELETE FROM task_events WHERE task_id=? AND kind='stranded_park_escalated'", (task,))
        with pytest.raises(core.ActionError):
            mirror.deliver(op)
        assert status(c, task) == "triage" and not mandates(c, task)
        assert not c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                             "('card_answer_released','card_answer_declined')", (task,)).fetchone()
    finally:
        c.close()


@pytest.mark.parametrize("label", ["Release", "Don't"])
def test_canonical_offer_local_answer_recovers_authority_commit(real, monkeypatch, label):
    from hermes_cli import kanban_card_answer as answers
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        mirror, op = click(mod, store, path, label)
        apply = answers.apply

        def crash(*args, **kwargs):
            apply(*args, **kwargs)
            raise RuntimeError("fixture: died after authority commit")

        with monkeypatch.context() as patch:
            patch.setattr(answers, "apply", crash)
            with pytest.raises(RuntimeError, match="after authority commit"):
                mirror.deliver(op)
        mirror.reconcile(op['owner'])
        assert store.operation(op['owner'], op['operationId'])['operation']['dispatchState'] != 'cancelled'
        receipt = mirror.deliver(op)
        assert mirror.readback(op, receipt)
        assert len(mandates(c, task)) == (1 if label == 'Release' else 0)
        with kb.write_txn(c):
            kb._append_event(c, task, 'spend_budget_triaged', {'reason': 'later episode'})
        assert mirror.readback(op, receipt) and mirror.deliver(op) == receipt
    finally:
        c.close()


@pytest.mark.parametrize('tamper', ['operation', 'decision', 'revision'])
def test_canonical_offer_local_answer_requires_recorded_exact_operation(real, tamper):
    import copy
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        mirror, original = click(mod, store, path, 'Release')
        op = copy.deepcopy(original)
        if tamper == 'operation':
            op['operationId'] = 'not-a-recorded-operation'
        elif tamper == 'decision':
            op['decision']['choiceId'] = 'card-1'
        else:
            op['intent']['request']['revision'] += 1
        with pytest.raises(core.ActionError):
            mirror.deliver(op)
        assert status(c, task) == 'triage' and not mandates(c, task)
        assert not c.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                             "('card_answer_released','card_answer_declined')", (task,)).fetchone()
    finally:
        c.close()


def test_canonical_offer_local_answer_recovers_release_before_authority_receipt(real, monkeypatch):
    from hermes_cli import kanban_card_answer as answers
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        mirror, op = click(mod, store, path, 'Release')

        def crash(*args, **kwargs):
            raise RuntimeError('fixture: released before authority receipt')

        with monkeypatch.context() as patch:
            patch.setattr(answers, '_record_release', crash)
            with pytest.raises(RuntimeError, match='before authority receipt'):
                mirror.deliver(op)
        assert status(c, task) == 'ready'
        receipt = mirror.deliver(op)
        assert receipt['released'] == task and mirror.readback(op, receipt)
        assert len(mandates(c, task)) == 1
    finally:
        c.close()


def test_canonical_offer_dependency_result_is_durable(real):
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        parent = kb.create_task(c, title='Unfinished prerequisite', assignee='default')
        kb.link_tasks(c, parent, task)
        mirror, op = click(mod, store, path, 'Release')
        receipt = mirror.deliver(op)
        assert receipt['outcome'] == 'waiting_on_parents'
        assert status(c, task) == 'todo' and kb.unsatisfied_parents(c, task)
        assert mirror.readback(op, receipt)
        with kb.write_txn(c):
            kb._append_event(c, task, 'spend_budget_triaged', {'reason': 'different later episode'})
        assert mirror.deliver(op) == receipt  # today's state cannot rewrite yesterday's result
    finally:
        c.close()


def test_canonical_offer_local_answer_safety_refusal(real):
    from hermes_cli import kanban_release
    kb, connect, path, store, mod = real
    c = connect(path)
    try:
        task = canonical(kb, c)
        mirror, op = click(mod, store, path, 'Release')
        with kb.write_txn(c):
            offer = kanban_release.offer(c, task)
            assert offer is not None
            episode = offer['episode']
            kb._append_event(c, task, 'decision_hold_restricted', {'cause': 'safety_refusal', 'episode': episode})
        with pytest.raises(core.ActionError, match='safety_restricted'):
            mirror.deliver(op)
        assert status(c, task) == 'triage' and not mandates(c, task)
    finally:
        c.close()
