"""One bounded clock candidate; no identity/counter reset on clock recovery."""
import logging
import socket
import time

MAX_FORWARD_STEP = 3600
STABILITY_SECONDS = 900
_LOG = logging.getLogger(__name__)


def assess(state, value, previous):
    """Return (trusted, reanchored, same-host elapsed).

    A same-host non-regressing monotonic witness permits long idles. Otherwise
    require 15m of wall/monotonic agreement (within 60s), retaining one candidate.
    This establishes stability, not UTC correctness; receiver future gates remain
    necessary. Both forward and backward corrections have a finite recovery.
    """
    mono, owner = time.monotonic(), socket.gethostname()
    prior_mono = state.get('clock_monotonic', mono)
    elapsed = max(0, mono - prior_mono) if state.get('clock_owner') == owner else 0
    anomaly = value < previous - MAX_FORWARD_STEP or value - previous > MAX_FORWARD_STEP + elapsed
    reanchored = False
    if anomaly:
        candidate = state.get('clock_candidate', {})
        delta = mono - candidate.get('mono', mono)
        stable = (candidate.get('owner') == owner and delta >= 0
                  and abs(value - candidate.get('value', value) - delta) <= 60)
        if not stable:
            state['clock_candidate'] = dict(value=value, mono=mono, owner=owner)
        elif delta >= STABILITY_SECONDS:
            reanchored = True
            state['clock_reanchors'] = state.get('clock_reanchors', 0) + 1
            _LOG.warning('export clock reanchored after stable 15m quarantine; origin and losses retained')
    if not anomaly or reanchored:
        state.pop('clock_candidate', None)
        state['clock_monotonic'], state['clock_owner'] = mono, owner
        state['clock_value'] = value
    return not anomaly or reanchored, reanchored, elapsed
