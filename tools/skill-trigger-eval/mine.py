"""Mine real phrasings: user messages that immediately preceded a skill_view(skill) in a human chat.

stdlib only, so it can run on another host: `ssh host python3 - < mine.py` prints JSON {skill: [asks]}.
"""
from __future__ import annotations

import json

import sys
from pathlib import Path


_HUMAN_SOURCES = ("desktop", "cli", "tui", "local", "telegram", "slack", "discord", "imessage", "signal", "whatsapp")




def mine_phrasings(db: Path, max_len: int = 400, per_skill: int = 6, min_len: int = 25) -> dict[str, list[str]]:
    raise RuntimeError('Local session corpus mining retired; supply an Aurora CP export')




if __name__ == "__main__":
    db = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / ".hermes" / "state.db").expanduser()
    print(json.dumps(mine_phrasings(db)))
