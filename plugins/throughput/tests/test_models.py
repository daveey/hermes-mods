"""Per-model token series (`by=model` payload, top-8 + `other` + `unreported`, and hourly bucket coverage)."""
import pytest

from throughput_under_test import series as SE
from throughput_under_test.store import Store, model_name

NOW = 1_800_000_030
END = NOW // 60 * 60


def test_wire_overflow_names_are_preserved():
    assert model_name("gpt-5") == "gpt-5" and model_name("  ") == "unknown"
    assert model_name("other") == "other" and model_name("unreported") == "unreported"
    assert model_name(model_name("other")) == "other"


def put_models(st, gw, kind, minute, models, unreported=0.0):
    for m, v in models.items():
        st.put(gw, f"{kind}:{m}", [(minute, v)])
    st.put(gw, f"{kind}:unreported", [(minute, unreported)])


def test_by_model_top8_other_unreported_and_union_coverage(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    # Active in the trailing 10 minutes of the 1h window: first 50 minutes are pre-horizon (None / 0 sampled),
    # trailing 10 minutes are union-sampled across hub + worker-1 (10 wall minutes, not 20).
    start_m = END - 10 * 60
    for i in range(10):
        minute = start_m + 60 * i
        put_models(st, "hub", "tokens_io", minute, {f"m{k}": 100.0 * (k + 1) for k in range(10)}, unreported=5.0)
        put_models(st, "worker-1", "tokens_io", minute, {"m0": 1.0, "other (model)": 1500.0}, unreported=3.0)
    st.put("hub", "tokens_io", [(start_m + 60 * i, 9999.0) for i in range(10)])  # scalar rows are not model rows
    p = SE.build(st, {}, ["hub", "worker-1"], "hub", "1h", now=NOW, by="model")
    assert p["by"] == "model" and p["gateways"][:2] == ["hub", "worker-1"]
    assert p["models"] == ["other (model)", "m9", "m8", "m7", "m6", "m5", "m4", "m3", "other", "unreported"]
    s = p["series"]["tokens_io"]
    assert set(s) == set(p["models"])
    assert all(p["series"]["tokens_cache"][m] == [None] * 50 + [0.0] * 10 for m in p["models"])
    assert s["m9"][:50] == [None] * 50
    assert s["m9"][50] == 1000.0 and s["m9"][59] == 1000.0
    assert s["other"][50] == (1 + 2 + 3) * 100.0 + 1.0  # m0 (hub 100 + worker 1) + m1 + m2
    assert s["unreported"][50] == 8.0
    assert p["sampled"]["tokens_io"]["m9"] == [0] * 50 + [1] * 10
    assert p["recent"]["tokens_io"]["m9"] == [None] * 5 + [1000.0] * 10
    assert sum(s[m][50] for m in p["models"]) == pytest.approx(sum(100.0 * (k + 1) for k in range(10)) + 5 + 1 + 1500 + 3)


def test_by_model_reserved_never_in_top8_and_no_predeploy_fallback(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    since = END - 3600
    # Scalar-only rows without model rows: horizon seeds only unreported=0.0, never reattributing real models.
    st.put("hub", "tokens_io", [(since + 60 * i, 500.0) for i in range(60)])
    g = SE.build(st, {}, ["hub"], "hub", "1h", now=NOW)
    assert "by" not in g and "models" not in g and g["series"]["tokens_io"]["hub"] == [500.0] * 60

    st2 = Store(tmp_path / "s2.sqlite")
    st2.put("worker-1", "tokens_io:unreported", [(END - 60, 40.0)])
    p = SE.build(st2, {}, ["hub", "worker-1"], "hub", "1h", now=NOW, by="model")
    assert p["models"] == ["unreported"] and p["series"]["tokens_io"]["unreported"][-1] == 40.0
    assert p["series"]["tokens_io"]["unreported"][0] is None


def test_by_model_keeps_gateway_session_card_series(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    since = END - 3600
    put_models(st, "hub", "tokens_io", since, {"a": 5.0})
    events = {"created": [(END - 30, "hub")], "done": []}
    g = SE.build(st, events, ["hub"], "hub", "1h", now=NOW)
    m = SE.build(st, events, ["hub"], "hub", "1h", now=NOW, by="model")
    for key in ("sess_in", "sess_out", "cards_in", "cards_out"):
        assert m["series"][key] == g["series"][key] and m["recent"][key] == g["recent"][key]
    assert m["gateways"] == g["gateways"] and m["sampled"]["sess_in"] == g["sampled"]["sess_in"]
    assert m["series"]["tokens_io"]["a"][0] == 5.0
    with pytest.raises(ValueError):
        SE.build(st, events, ["hub"], "hub", "1h", now=NOW, by="user")


def test_by_model_7d_hourly_buckets_sum_and_cover(tmp_path):
    st = Store(tmp_path / "s.sqlite")
    for i in range(1, 8):
        put_models(st, "hub", "tokens_io", END - 60 * i, {"a": 2000.0})
    p = SE.build(st, {}, ["hub"], "hub", "7d", now=NOW, by="model")
    assert p["series"]["tokens_io"]["a"][-1] == 14000.0 and p["sampled"]["tokens_io"]["a"][-1] == 7
    assert p["series"]["tokens_io"]["a"][0] is None and p["sampled"]["tokens_io"]["a"][0] == 0


pytestmark = pytest.mark.usefixtures("sqlite_stores")
