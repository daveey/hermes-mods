"""Query-only diagnostic graph; never computes or publishes session status.

The caller supplies the shared dependency-reference parser. SessionState is the
only status authority; repair separately needs raw event/wait premises for rules.
"""
from typing import Any


def read(readers: Any, session: str, *, chain_refs, max_depth: int, max_cards: int, terminal) -> dict:
    lineage = list(readers.lineage(session)) or [session]
    tasks = list(readers.linked(lineage))
    cards = {}
    queue = [(str(row['id']), str(row.get('board') or 'default'), row, 0)
             for row in tasks if row.get('id')]
    seen = set()
    qualified = getattr(readers, 'card_ref', None)
    while queue and len(cards) < max_cards:
        card, board, row, depth = queue.pop(0)
        if card in seen:
            continue
        seen.add(card)
        record = qualified(card, board, row) if callable(qualified) else readers.card(card, board)
        if record is None:
            continue
        cards[card] = record
        detail = record.get('detail') or {}
        status = (detail.get('task') or {}).get('status')
        if depth >= max_depth or status in terminal or status == 'running':
            continue
        for ref in chain_refs(row, detail):
            if ref not in seen:
                parent = (next((p for p in detail.get('link_tasks', ()) if p.get('id') == ref), None)
                          if callable(qualified) else None)
                queue.append((ref, record.get('board') or board, parent, depth + 1))
    return {'lineage': lineage, 'tasks': tasks, 'cards': cards}
