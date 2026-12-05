"""Price source setting (ESI / Janice), settings page, project times."""

from __future__ import annotations

import pytest

from dashboard import industry as ind
from dashboard import pricing
from tests.test_dashboard import ALT, MAIN, env, make_token, sso  # noqa: F401 - fixtures
from tests.test_dashboard_industry import ienv, iweb  # noqa: F401 - fixtures


class FakeResponse:
    def __init__(self, status: int, data):
        self.status_code, self._data, self.text = status, data, str(data)

    def json(self):
        return self._data


class FakeJanice:
    """Answers POST /pricer like Janice v2 and records the calls."""

    def __init__(self, prices: dict[int, float], status: int = 200):
        self.prices, self.status, self.calls = prices, status, []

    def post(self, url, params=None, data=None, headers=None, timeout=None):
        ids = [int(x) for x in data.decode().split("\n") if x]
        self.calls.append({"url": url, "params": params, "ids": ids, "headers": headers})
        if self.status != 200:
            return FakeResponse(self.status, {"error": "no"})
        return FakeResponse(200, [
            {"itemType": {"eid": t, "name": f"T{t}"}, **self._prices(self.prices[t])}
            for t in ids if t in self.prices])

    @staticmethod
    def _prices(p: float) -> dict:
        return {
            "immediatePrices": {"buyPrice": p * 0.9, "sellPrice": p * 1.1, "splitPrice": p},
            "top5AveragePrices": {"buyPrice": p * 0.8, "sellPrice": p * 1.2, "splitPrice": p}}


def _est(db, type_id):
    return db.scalar("SELECT price FROM est_prices WHERE type_id = ?", (type_id,))


def test_default_source_is_esi(ienv):
    db = ienv["db"]
    ps = pricing.load(db)
    assert ps.source == "esi" and not ps.use_janice
    assert _est(db, 34) == 4.0   # CCP average price


def test_fetch_janice_parses_and_sends_key(ienv):
    fake = FakeJanice({34: 5.0, 35: 12.0})
    out = pricing.fetch_janice("KEY", 2, [35, 34, 999], session=fake)
    call = fake.calls[0]
    assert call["url"].endswith("/api/rest/v2/pricer") and call["params"] == {"market": 2}
    assert call["headers"]["X-ApiKey"] == "KEY" and call["ids"] == [34, 35, 999]
    assert out[34]["split_immediate"] == 5.0 and out[35]["sell_immediate"] == pytest.approx(13.2)
    assert 999 not in out


def test_fetch_janice_errors(ienv):
    with pytest.raises(pricing.JaniceError, match="chiave"):
        pricing.fetch_janice("BAD", 2, [34], session=FakeJanice({}, status=401))


def test_janice_source_drives_every_estimate(ienv, monkeypatch):
    db = ienv["db"]
    pricing.save(db, "janice", 2, "sell_immediate", key="KEY-123456789")
    fake = FakeJanice({34: 5.0, 35: 12.0})
    assert pricing.refresh(db, [34, 35, 36], session=fake) == 2
    assert _est(db, 34) == pytest.approx(5.5)      # Janice sell
    assert _est(db, 36) == 60.0                    # unknown to Janice: ESI fallback
    assert ind.estimate_prices(db)[35] == pytest.approx(13.2)
    # Fresh prices are not asked again; the unknown type is remembered too.
    assert pricing.refresh(db, [34, 35, 36], session=fake) == 0 and len(fake.calls) == 1
    # Changing kind switches the view without refetching.
    pricing.save(db, "janice", 2, "buy_immediate")
    assert _est(db, 34) == pytest.approx(4.5)
    assert pricing.load(db).janice_key == "KEY-123456789"   # empty field keeps the key
    # Another market drops the old prices; back to ESI uses CCP prices.
    pricing.save(db, "janice", 115, "buy_immediate")
    assert db.scalar("SELECT COUNT(*) FROM janice_prices") == 0
    pricing.save(db, "esi", 115, "buy_immediate")
    assert _est(db, 34) == 4.0


def test_janice_without_key_stays_on_esi(ienv, monkeypatch):
    monkeypatch.delenv("JANICE_API_KEY", raising=False)
    db = ienv["db"]
    ps = pricing.save(db, "janice", 2, "split_immediate")
    assert not ps.use_janice and _est(db, 34) == 4.0
    monkeypatch.setenv("JANICE_API_KEY", "ENVKEY-0000")
    ps = pricing.load(db)
    assert ps.use_janice and ps.key_from_env


def test_settings_page_and_header_link(iweb, ienv, monkeypatch):
    client, _ = iweb
    db = ienv["db"]
    page = client.get("/").text
    assert 'href="/impostazioni"' in page and "prezzo medio CCP (ESI)" in page
    page = client.get("/impostazioni").text
    assert 'name="janice_key"' in page and "Jita 4-4" in page
    r = client.post("/impostazioni", data={"price_source": "janice", "janice_market": "2",
                                           "janice_kind": "split_top5",
                                           "janice_key": "abcdefgh1234"},
                    follow_redirects=False)
    assert r.status_code == 303
    ps = pricing.load(db)
    assert (ps.source, ps.janice_kind, ps.janice_key) == ("janice", "split_top5", "abcdefgh1234")
    page = client.get("/impostazioni").text
    assert "abcdefgh1234" not in page and "…1234" in page   # key never shown back
    assert "Janice Jita 4-4" in client.get("/").text
    client.post("/impostazioni", data={"price_source": "janice", "janice_market": "2",
                                       "janice_kind": "split_top5", "clear_key": "1"})
    assert pricing.load(db).janice_key == ""


def test_project_page_fetches_janice_prices(iweb, ienv, monkeypatch):
    client, _ = iweb
    db = ienv["db"]
    pricing.save(db, "janice", 2, "split_immediate", key="KEY-123456789")
    fake = FakeJanice({34: 8.0, 587: 1_000_000.0})
    monkeypatch.setattr(pricing, "requests", type("R", (), {
        "post": staticmethod(fake.post), "RequestException": Exception}))
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 2)
    page = client.get(f"/industria/progetti/{pid}").text
    assert fake.calls and {34, 587} <= set(fake.calls[0]["ids"])
    assert "Janice Jita 4-4" in page
    plan = ind.build_plan(db, ienv_sde(), ind.get_project(db, pid), {}, {})
    assert plan["sell_value"] == pytest.approx(2_000_000.0)


def ienv_sde():
    return ind.get_sde()


def test_project_janice_error_is_shown(iweb, ienv, monkeypatch):
    client, _ = iweb
    db = ienv["db"]
    pricing.save(db, "janice", 2, "split_immediate", key="KEY-123456789")
    fake = FakeJanice({}, status=403)
    monkeypatch.setattr(pricing, "requests", type("R", (), {
        "post": staticmethod(fake.post), "RequestException": Exception}))
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 2)
    page = client.get(f"/industria/progetti/{pid}").text
    assert "rifiutato la chiave" in page


def test_project_times(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    ind.set_node(db, pid, 21027, build=1, source="bpc", batch_runs=4)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    jobs = {j.product_type_id: j for j in plan["jobs"]}
    titan, plates = jobs[671].result, jobs[21027].result
    assert plan["time_chain"] == titan["time_seconds"] + plates["time_seconds"]
    # Three copies (4 + 4 + 2 runs) run in parallel; job time counts all of them.
    assert plan["time_jobs"] == pytest.approx(titan["time_seconds"]
                                              + plates["time_seconds"] * 10 / 4)


def test_project_buy_sell_switch(iweb, ienv, sde):
    client, _ = iweb
    db = ienv["db"]
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 1)
    page = client.get(f"/industria/progetti/{pid}").text
    assert 'action="/industria/progetti/%d/prezzi"' % pid in page and "richiedono Janice" in page
    pricing.save(db, "janice", 2, "split_top5", key="KEY-123456789")
    pricing.refresh(db, [34, 35, 36, 587], session=FakeJanice({34: 5.0, 587: 1000.0}))

    def trit_price():
        plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
        return (next(r["unit_price"] for r in plan["raw"] if r["type_id"] == 34),
                plan["sell_value"])

    assert trit_price() == (pytest.approx(5.0), pytest.approx(1000.0))   # split top 5
    client.post(f"/industria/progetti/{pid}/prezzi", data={"side": "sell"})
    assert ind.get_project(db, pid)["price_side"] == "sell"
    # Materials and finished product at sell (top 5)...
    assert trit_price() == (pytest.approx(6.0), pytest.approx(1200.0))
    client.post(f"/industria/progetti/{pid}/prezzi", data={"side": "buy"})
    assert trit_price() == (pytest.approx(4.0), pytest.approx(800.0))
    # ...unless the price was set by hand.
    ind.set_node(db, pid, 587, price=1500.0)
    assert trit_price() == (pytest.approx(4.0), pytest.approx(1500.0))
    assert 'value="buy" class="on"' in client.get(f"/industria/progetti/{pid}").text
    client.post(f"/industria/progetti/{pid}/prezzi", data={"side": ""})
    assert ind.get_project(db, pid)["price_side"] is None
