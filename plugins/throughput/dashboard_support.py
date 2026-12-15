"""Dashboard serialization and storage consistency helpers."""
import importlib


def json_safe(v):
    """``v`` as plain JSON: non-finite floats become null, unknown types their str(), keys strings."""
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, dict):
        return {str(k): json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [json_safe(x) for x in v]
    return str(v)


def storage_checker(namespace):
    """Bind to one router's state, including its deduplicated warning signature.

    Resolve dependencies at call time, as in the router's other extracted APIs,
    so reloads and injected stores keep the same behavior.
    """
    def check_storage_consistency(root, store, cards_obj=None, value_store=None):
        """Verify ``store``, ``cards``, and ``value`` agree on Aurora Control Plane backing."""
        p = namespace['pkg']()
        cards_mod = importlib.import_module(p.__name__ + ".cards")
        store_mod = importlib.import_module(p.__name__ + ".store")
        value_scorer = importlib.import_module(p.__name__ + ".value_scorer")
        guard = store_mod._aurora_guard()
        unset = namespace['_UNSET']

        store_aurora = bool(getattr(store, "_aurora", None))
        cards_aurora = cards_mod._aurora_cards_config(root) is not None
        explicit_vs = getattr(value_store, "_aurora", unset) if value_store is not None else unset
        if explicit_vs is not unset:
            value_aurora = bool(explicit_vs)
            value_opted_out = False
        else:
            value_opted_out = guard["env_value"]("HERMES_AURORA_VALUE", root).lower() in guard["FALSY"]
            value_aurora = value_scorer.aurora_config(root) is not None

        consistent = (
            (store_aurora == cards_aurora)
            if value_opted_out
            else (store_aurora == cards_aurora == value_aurora)
        )
        if not consistent:
            sig = (str(root), store_aurora, cards_aurora, value_aurora, value_opted_out)
            if sig != namespace['_last_inconsistency_sig']:
                namespace['_last_inconsistency_sig'] = sig
                namespace['log'].warning(
                    "throughput HUD storage backend mismatch for %s: store_aurora=%s cards_aurora=%s value_aurora=%s",
                    root,
                    store_aurora,
                    cards_aurora,
                    value_aurora,
                )
        else:
            namespace['_last_inconsistency_sig'] = None
        return consistent

    return check_storage_consistency
