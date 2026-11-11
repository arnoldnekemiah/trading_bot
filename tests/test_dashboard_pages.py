"""Every dashboard page renders (no exception) on canned API data (dashboard/demo.py), with data and when empty, and
the workflows behave (FR-40, FR-51): the Neketrader look must never cost a working page (the Journal once crashed on
an open trade's NaN close time), and no page sends anything on a rerun."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import nav

ADMIN_PAGES = [s.target for group in nav.ADMIN_PAGES.values() for s in group]
CLIENT_PAGES = [s.target for group in nav.pages_for("client", True).values() for s in group]


def _page(name: str, empty: bool, role: str = "admin", sim: dict | None = None) -> None:
    import importlib

    import streamlit as st

    from dashboard import client
    from dashboard.demo import DemoApi

    if "api" not in st.session_state:
        st.cache_data.clear()  # the pages' short caches are keyed by the API, not by the test: start clean
        st.session_state["api"] = DemoApi(empty=empty, role=role)
        st.session_state["api"].sim.update(sim or {})  # the simulated bot this test starts with
    client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
    st.session_state["token"] = "demo"
    st.session_state["role"] = role
    module, _, fn = name.rpartition(".")
    getattr(importlib.import_module(f"dashboard.{module}"), fn)()


def _run(name: str, empty: bool = False, role: str = "admin", sim: dict | None = None) -> AppTest:
    at = AppTest.from_function(_page, args=(name, empty, role, sim), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _posted(at: AppTest, path: str) -> list:
    return [body for p, body in at.session_state["api"].posted if p == path]


def _tab(at: AppTest, key: str, label: str) -> AppTest:
    """Open one tab of a lazily run tab group (FR-57: only the selected tab's content and requests run)."""
    at.session_state[key] = label
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.mark.parametrize("name", ADMIN_PAGES)
def test_page_renders_with_data(name):
    at = _run(name)
    assert at.title and at.title[0].value


@pytest.mark.parametrize("name", ADMIN_PAGES)
def test_page_renders_without_data(name):
    _run(name, empty=True)


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("name", CLIENT_PAGES)
def test_client_pages_render(name, empty):
    at = _run(name, empty=empty, role="client")
    assert at.title and at.title[0].value


def test_no_page_sends_anything_on_a_plain_rerun():
    for name in ADMIN_PAGES:
        at = _run(name)
        at.run()
        assert not at.session_state["api"].posted, (name, at.session_state["api"].posted)


def test_the_dormant_ai_controls_are_gone_from_the_dashboard():
    """AI trading is retired (FR-44); its dashboard controls were removed (owner choice 2026-11-05, FR-51)."""
    for f in (Path(__file__).resolve().parents[1] / "dashboard").glob("*.py"):
        assert "ai_trading(" not in f.read_text(), f.name
    at = _run("views.live")
    assert [t.label for t in at.tabs] == ["Positions", "Market watch", "Calendar"]
    assert not [b for b in at.button if b.key == "ai_switch"]
    at = _run("client_views.my_account", role="client")
    assert not [b for b in at.button if str(b.key).startswith("cai_")]
    assert not [m for m in at.multiselect if str(m.key).startswith("cpairs_")]


# --------------------------------------------------------------------------- Live and the trading pages


def test_live_shows_kpis_tabs_brakes_and_the_fidelity_strip():
    at = _run("views.live")
    labels = [m.label for m in at.metric]
    assert {"Mode", "Equity · USD", "Today · bot trades", "Open trades", "Trades today"} <= set(labels)
    assert next(m for m in at.metric if m.label == "Mode").value == "AUTO"
    texts = [m.value for m in at.markdown]
    assert any("paused for spread: XAUUSD" in t for t in texts) and any("2 MT5 disconnect(s)" in t for t in texts)
    bars = [p.proto.text for p in at.get("progress")]
    assert any("Weekly loss limit" in b for b in bars) and any("Risk open at once" in b for b in bars)


# --------------------------------------------------------------------------- Live controls (FR-54)


def _mode_kpi(at: AppTest) -> str:
    return next(m for m in at.metric if m.label == "Mode").value


def test_a_mode_that_only_reduces_risk_applies_at_once_and_the_card_shows_it():
    at = _run("views.live")  # the demo bot is in Auto
    at.button_group(key="mode_pick_auto").set_value("watch").run()
    at.button(key="mode_apply").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert _posted(at, "/mode") == [{"mode": "watch", "reason": None}]
    assert _mode_kpi(at) == "WATCH" and at.button_group(key="mode_pick_watch").value == "watch"  # redrawn, new mode
    assert any("Last action: mode watch" in x.value for x in at.success)
    at.run()
    assert len(_posted(at, "/mode")) == 1  # a rerun never sends it again


def test_switching_to_auto_asks_first_and_cancel_sends_nothing():
    at = _run("views.live", sim={"mode": "approve"})
    at.button_group(key="mode_pick_approve").set_value("auto").run()
    at.button(key="mode_apply").click().run()
    assert not _posted(at, "/mode")  # Confirm first
    assert any(w.value.startswith("Switch to AUTO? The bot will then place orders by itself") for w in at.warning)
    assert not [b for b in at.button if b.key == "mode_apply"]  # the question replaced the button
    at.button(key="confirm_no_mode").click().run()
    assert not _posted(at, "/mode") and _mode_kpi(at) == "APPROVE"
    at.button(key="mode_apply").click().run()
    at.button(key="confirm_yes_mode").click().run()
    # `confirmed`: the API enforces the confirm rule for every client (FR-55) and is told the question was answered
    assert _posted(at, "/mode") == [{"mode": "auto", "reason": None, "confirmed": True}] and _mode_kpi(at) == "AUTO"


def test_switching_a_live_account_to_auto_says_it_is_real_money():
    at = _run("views.live", sim={"mode": "watch", "trade_mode": "real"})
    at.button_group(key="mode_pick_watch").set_value("auto").run()
    at.button(key="mode_apply").click().run()
    assert any("This account is LIVE: real money." in w.value for w in at.warning) and not _posted(at, "/mode")


def test_a_mode_changed_elsewhere_reaches_the_mode_card():
    """/off in Telegram, a fall-back to Off or a restart: the 2 s refresh notices and the controls are redrawn."""
    from dashboard import reads

    at = _run("views.live")
    at.session_state["api"].sim["mode"] = "off"
    reads.clear_status()  # the next 2 s refresh: the one status read is kept for a second only
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert _mode_kpi(at) == "OFF" and at.button_group(key="mode_pick_off").value == "off"
    assert not at.session_state["api"].posted  # a read, never a send


def test_a_question_asked_for_one_account_is_dropped_when_another_is_picked():
    """An administrator who asks for Auto on one account, picks another in the sidebar and then confirms must not
    switch the other account's bot."""
    at = _run("views.live", sim={"mode": "approve"})
    at.button_group(key="mode_pick_approve").set_value("auto").run()
    at.button(key="mode_apply").click().run()
    at.session_state["account_id"] = 2  # the sidebar pick changed
    at.run()
    assert any("The account or the mode changed meanwhile" in i.value for i in at.info)
    assert not [b for b in at.button if b.key == "confirm_yes_mode"] and not _posted(at, "/mode")


def test_stop_is_instant_and_stop_and_close_and_close_all_ask_first():
    at = _run("views.live")
    at.button(key="stop_close").click().run()
    assert not _posted(at, "/stop")
    assert any(w.value == "Stop trading (mode OFF) and close the 1 bot trade now at market?" for w in at.warning)
    at.button(key="confirm_no_stop_close").click().run()
    at.button(key="close_all").click().run()
    assert not _posted(at, "/close-all")
    assert any(w.value == "Close the 1 bot trade now at market? The mode stays AUTO." for w in at.warning)
    at.button(key="confirm_yes_close_all").click().run()
    assert at.session_state["api"].posted == [("/close-all", {"confirmed": True})] and _mode_kpi(at) == "AUTO"
    at.button(key="stop_close").click().run()
    at.button(key="confirm_yes_stop_close").click().run()
    assert _posted(at, "/stop") == [{"close_positions": True, "reason": "stop from dashboard", "confirmed": True}]

    at = _run("views.live")
    at.button(key="stop_now").click().run()  # plain Stop only reduces risk: no question
    assert _posted(at, "/stop") == [{"close_positions": False, "reason": "stop from dashboard"}]
    assert _mode_kpi(at) == "OFF"
    assert not [c for c in at.checkbox if c.key == "stop_sure"]  # the old "I understand" box is gone


def test_yes_and_no_use_telegrams_words_and_a_failed_answer_stays_on_screen():
    at = _run("views.live")
    assert at.button(key="ap_sigA").label == "Yes, trade" and at.button(key="rj_sigA").label == "No"
    at.button(key="ap_sigA").click().run()
    assert at.session_state["api"].posted == [("/signals/sigA/approve", None)]
    assert any("Last action: order sent" in x.value for x in at.success)

    at = _run("views.live", sim={"fail": {"/signals/sigA/reject": "504: bot did not answer in time"}})
    at.button(key="rj_sigA").click().run()
    assert not at.exception, [e.value for e in at.exception]
    at.run()  # the next 2 s refresh: the error used to be gone by now
    assert any("Last action: 504: bot did not answer in time" in e.value for e in at.error)


def test_an_offline_bot_is_shown_as_offline_with_its_last_state_marked_old():
    at = _run("views.live", sim={"online": False})
    assert _mode_kpi(at) == "OFFLINE"  # not the stopped bot's last mode
    badges = " | ".join(m.value for m in at.markdown)
    assert "Bot OFFLINE" in badges and "MT5: unknown (bot offline)" in badges and "heartbeat 10 min" in badges
    assert "MT5 connected" not in badges
    assert any("Showing the last state from" in w.value and "not current" in w.value for w in at.warning)
    assert any("commands cannot reach it" in i.value for i in at.info)
    for key in ("mode_apply", "stop_now", "stop_close", "close_all"):
        assert at.button(key=key).disabled, key


def _pending_live() -> None:
    import streamlit as st

    from dashboard import client, views
    from dashboard.demo import DemoApi

    bob = DemoApi(role="client", pending=True)
    client.Api.from_session = classmethod(lambda cls: bob)
    st.session_state.update(token="demo", role="client", me=bob.me(), account_id=3)
    views.live()


def test_a_pending_account_says_it_waits_for_activation():
    at = AppTest.from_function(_pending_live, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("waiting for the administrator to activate it" in i.value and "starts in Off" in i.value
               for i in at.info)
    assert not at.metric and not at.button  # no blank numbers, no controls for a bot that does not run yet


def test_market_watch_points_the_administrator_to_instruments_when_nothing_is_offered():
    def page() -> None:
        import streamlit as st

        from dashboard import client, views
        from dashboard.demo import DemoApi

        class Empty(DemoApi):
            def get(self, path, **params):
                out = super().get(path, **params)
                if path == "/status" and out.get("state"):
                    out["state"]["instruments"] = {"offered": [], "ai": []}  # a client account, nothing offered
                return out

        client.Api.from_session = classmethod(lambda cls: Empty())
        st.session_state["token"], st.session_state["role"] = "demo", "admin"
        views._market_watch(Empty(), Empty().get("/status")["state"])

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No pair is offered" in i.value for i in at.info)
    at.button(key="mw_go_inst").click().run()
    assert at.session_state["goto"] == {"page": "instruments"}


def test_trade_detail_of_a_closed_and_an_open_trade():
    def detail(trade_id: int) -> None:
        from dashboard import views
        from dashboard.demo import DemoApi

        views.trade_detail(DemoApi(), trade_id)

    for trade_id in (1, 5):  # 5 is still open: no close time, no result
        at = AppTest.from_function(detail, args=(trade_id,), default_timeout=30)
        at.run()
        assert not at.exception, [e.value for e in at.exception]
        assert {m.label for m in at.metric} >= {"Result", "Profit"}
        assert not [m for m in at.metric if "--" in str(m.value)]


def test_analytics_shows_the_exit_breakdown_and_the_excursions():
    at = _run("views.analytics")
    assert "Exit" in [t.label for t in at.tabs]
    assert {"Best point (MFE)", "Worst point (MAE)", "Avg exit slippage"} <= {m.label for m in at.metric}


# --------------------------------------------------------------------------- Strategies, Lab & drift, Config editor


def test_strategies_shows_the_lab_verdicts_with_their_tones_and_every_strategy():
    at = _run("strategy_views.strategies")
    (df,) = [d.value for d in at.dataframe if "lab" in d.value.columns]
    assert "⚠️ not better than chance · 109 trades +5.8R · t 0.5" in set(df["lab"])
    assert any("weak evidence or not better than chance" in c.value for c in at.caption)
    assert "edit_trend_pullback" in {b.key for b in at.button}  # off, still listed
    assert any("Exits (" in c.value for c in at.caption)
    assert any("switched off by a brake" in w.value for w in at.warning)


def test_switches_are_applied_together_and_never_by_the_toggle_itself():
    at = _run("strategy_views.strategies")
    assert not [t for t in at.toggle if t.form_id != "switches"]  # FR-54: every switch sits in the form, so a
    at.toggle(key="sw_0_order_block_EURUSD_1").set_value(False)  # toggle sends nothing by itself
    at.toggle(key="sw_0_volume_profile_EURUSD_0").set_value(True)  # paused in the demo: back on
    assert not _posted(at, "/switches")
    at.button(key="sw_apply").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert sorted(_posted(at, "/switches"), key=lambda b: b["strategy"]) == [
        {"strategy": "order_block", "symbol": "EURUSD", "enabled": False},
        {"strategy": "volume_profile", "symbol": "EURUSD", "enabled": True}]
    assert at.toggle(key="sw_1_order_block_EURUSD_0").value is False  # redrawn from the bot's own values
    assert at.toggle(key="sw_1_volume_profile_EURUSD_1").value is True
    assert any("order_block:EURUSD off; volume_profile:EURUSD on" in x.value for x in at.success)
    at.button(key="sw_apply").click().run()
    assert len(_posted(at, "/switches")) == 2  # nothing changed: nothing sent


def test_a_switch_that_could_not_be_sent_is_redrawn_as_it_really_is():
    at = _run("strategy_views.strategies", sim={"fail": {"/switches": "503: bot is offline (no heartbeat)"}})
    at.toggle(key="sw_0_order_block_EURUSD_1").set_value(False)
    at.button(key="sw_apply").click().run()
    assert at.toggle(key="sw_1_order_block_EURUSD_1").value is True  # still on at the bot
    assert any("Last action" in e.value and "not changed: 503" in e.value for e in at.error)


def test_the_config_editor_saves_only_the_text_it_validated():
    import yaml

    at = _run("strategy_views.config_editor")
    area = at.text_area[0]
    data = yaml.safe_load(area.value)
    data["approval_timeout_seconds"] = int(data["approval_timeout_seconds"]) + 60
    area.set_value(yaml.safe_dump(data, sort_keys=False)).run()
    at.button(key="cfg_validate").click().run()
    assert not at.button(key="cfg_save").disabled and any("approval_timeout_seconds" in c.value for c in at.code)
    data["approval_timeout_seconds"] += 60
    at.text_area[0].set_value(yaml.safe_dump(data, sort_keys=False)).run()  # edited after the validation
    assert at.button(key="cfg_save").disabled and not at.code  # the old diff is not the text that would be saved
    assert any("validate again" in i.value for i in at.info)
    at.button(key="cfg_validate").click().run()
    at.button(key="cfg_save").click().run()
    (saved,) = _posted(at, "/configs/risk")
    assert saved["data"]["approval_timeout_seconds"] == data["approval_timeout_seconds"]
    assert any("Saved Risk limits v11. The bot reloaded it." in x.value for x in at.success)
    at.run()
    assert len(_posted(at, "/configs/risk")) == 1


def test_edit_in_the_config_editor_opens_that_config():
    at = _run("strategy_views.strategies")
    at.button(key="edit_order_block").click().run()
    assert at.session_state["goto"] == {"page": "config_editor", "cfg": "order_block"}

    def editor() -> None:
        import streamlit as st

        from tests.test_dashboard_pages import _page

        st.session_state.setdefault("cfg_pick", "order_block")  # what app.py sets for goto cfg=order_block
        _page("strategy_views.config_editor", False)

    at = AppTest.from_function(editor, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert [t.key for t in at.text_area] == ["yaml_order_block_9"]
    at.button(key="cfg_validate").click().run()
    assert not _posted(at, "/configs/order_block")  # validating saves nothing


def test_scalping_button_asks_to_confirm_and_posts_once():
    """FR-43 / FR-52: one card per scalping option; the administrator's On/Off button posts only after Confirm,
    with its strategy and pair, and a rerun never sends it again."""
    at = _run("strategy_views.strategies")
    gold, fade, brk = "scalp_reversion_XAUUSD", "scalp_reversion_BTCUSD", "scalp_breakout_BTCUSD"
    assert at.button(key=f"scalp_switch_{gold}").label == "Turn scalping off"  # on in the demo
    assert at.button(key=f"scalp_switch_{fade}").label == "Turn scalping on"
    assert at.button(key=f"scalp_switch_{brk}").label == "Turn scalping on"
    assert any("lab: FAILED the holdout" in m.value for m in at.markdown)
    assert any("crypto exception" in m.value for m in at.markdown)
    at.button(key=f"scalp_switch_{gold}").click().run()
    assert not _posted(at, "/scalping")  # Confirm first
    at.button(key=f"scalp_confirm_yes_{gold}").click().run()
    assert _posted(at, "/scalping") == [{"strategy": "scalp_reversion", "symbol": "XAUUSD", "enabled": False}]
    at.run()
    assert len(_posted(at, "/scalping")) == 1
    at.button(key=f"scalp_switch_{brk}").click().run()
    assert any("weekends" in w.value for w in at.warning)  # the BTC warning before Confirm
    at.button(key=f"scalp_confirm_no_{brk}").click().run()
    assert len(_posted(at, "/scalping")) == 1  # Cancel sends nothing
    assert "strategy_views.strategies" not in CLIENT_PAGES


def test_lab_and_drift_show_the_evidence_and_the_significance():
    at = _run("strategy_views.lab_drift")
    lab = next(d.value for d in at.dataframe if "p best-of-N" in d.value.columns)
    assert set(lab["verdict"]) >= {"holds up", "weak evidence", "not better than chance", "too few trades",
                                   "FAILED the holdout", "FAILED out of sample"}
    _tab(at, "ld_tabs", "Drift")
    drift = next(d.value for d in at.dataframe if "z" in d.value.columns)
    assert "significantly below" in set(drift["status"])
    at.button(key="drift_go_risk").click().run()
    assert at.session_state["goto"] == {"page": "risk_limits"}


# --------------------------------------------------------------------------- Risk & limits, Instruments


def test_risk_limits_saves_every_change_once_after_a_review():
    at = _run("risk_views.risk_limits")
    assert not [b for b in at.button if b.key == "rk_save"]  # nothing changed: nothing to save
    at.number_input(key="rk_dl_10").set_value(1.5).run()
    at.number_input(key="rk_wl_10").set_value(4.0).run()
    at.selectbox(key="rk_scope_10").select("strategy_pair").run()
    (changes,) = [d.value for d in at.dataframe if "setting" in d.value.columns]
    assert set(changes["setting"]) == {"limits.max_daily_loss_pct", "max_weekly_loss_pct", "trades_per_day_scope"}
    at.run()
    assert not _posted(at, "/configs/risk")  # a rerun sends nothing
    at.button(key="rk_save").click().run()
    assert _posted(at, "/configs/risk/validate")
    (saved,) = _posted(at, "/configs/risk")
    assert saved["data"]["limits"]["max_daily_loss_pct"] == 1.5 and saved["data"]["max_weekly_loss_pct"] == 4.0
    assert saved["data"]["trades_per_day_scope"] == "strategy_pair" and "version" not in saved["data"]


def test_risk_limits_refuses_a_bad_time_before_saving():
    at = _run("risk_views.risk_limits")
    at.text_input(key="rk_wf_10").input("8pm").run()
    assert any("HH:MM" in e.value for e in at.error)
    assert at.button(key="rk_save").disabled


def test_instruments_offers_pairs_and_sets_caps_and_deviation_in_one_save():
    at = _run("admin_views.instruments")
    assert at.button(key="inst_save").disabled  # nothing changed yet
    assert at.checkbox(key="offer_EURUSD").value and not at.checkbox(key="offer_XAGUSD").value
    assert not [c for c in at.checkbox if "BTC" in str(c.key)]  # FR-42: crypto is not listed
    at.checkbox(key="offer_XAGUSD").check().run()
    assert any("XAGUSD" in w.value and "blocked" in w.value for w in at.warning)  # offered without a cap
    at.number_input(key="cap_XAGUSD").set_value(250.0).run()
    at.number_input(key="dev_EURUSD").set_value(6).run()
    assert not any("XAGUSD" in w.value for w in at.warning)
    at.button(key="inst_save").click().run()
    (saved,) = _posted(at, "/admin/instruments")  # FR-54: one request, saved together by the API
    assert saved == {"symbols": ["XAUUSD", "EURUSD", "USDJPY", "XAGUSD"], "caps": {"XAGUSD": 250.0},
                     "deviations": {"EURUSD": 6}, "base_risk_version": 10}
    assert not _posted(at, "/configs/risk")  # no second, separate write
    assert any("risk version 11" in s.value and "The bot reloaded it." in s.value for s in at.success)


def test_instruments_asks_before_removing_the_spread_cap_of_a_pair_that_trades():
    at = _run("admin_views.instruments")
    at.number_input(key="cap_EURUSD").set_value(0.0).run()  # 0 = no cap: every EURUSD order would be blocked
    at.button(key="inst_save").click().run()
    assert not _posted(at, "/admin/instruments")  # Confirm first
    assert any("EURUSD" in w.value and "goes Off" in w.value for w in at.warning)
    at.button(key="confirm_no_inst_save").click().run()
    assert not _posted(at, "/admin/instruments")  # Cancel sends nothing
    at.button(key="inst_save").click().run()
    at.button(key="confirm_yes_inst_save").click().run()
    (saved,) = _posted(at, "/admin/instruments")
    assert saved["caps"] == {"EURUSD": None}


def test_a_saved_setting_says_when_the_bot_fell_back_to_off_or_is_offline():
    """FR-54: Risk & limits and Instruments used to drop the bot's answer to the reload."""
    at = _run("admin_views.instruments")
    at.session_state["api"].sim["reload"] = {
        "status": "ok", "ok": True, "fell_back": True,
        "message": "configs reloaded: risk v11; fell back to Off: risk settings not set by the administrator: "
                   "symbols.GBPUSD.max_spread_points"}
    at.number_input(key="dev_EURUSD").set_value(6).run()
    at.button(key="inst_save").click().run()
    assert any("fell back to Off" in w.value and "GBPUSD" in w.value for w in at.warning)
    assert not at.success

    at = _run("risk_views.risk_limits")
    at.session_state["api"].sim["reload"] = {"status": "offline", "ok": False, "fell_back": False,
                                             "message": "bot offline: it loads the new version when it starts"}
    at.number_input(key="rk_dl_10").set_value(1.5).run()
    at.button(key="rk_save").click().run()
    assert any("Saved as risk version 11" in i.value and "Bot offline: it loads the new version" in i.value
               for i in at.info)


# --------------------------------------------------------------------------- Overview


def test_overview_lists_what_needs_attention_and_opens_it():
    at = _run("admin_views.overview")
    assert {m.label for m in at.metric} >= {"Accounts", "Bots online", "Live (real money)", "Waiting for a Yes/No"}
    assert next(m for m in at.metric if m.label == "Live (real money)").value == "1"
    texts = " | ".join(m.value for m in at.markdown)
    for what in ("waiting for activation", "paused for a wide spread", "switched off by a brake",
                 "invite link runs out", "login locked"):
        assert what in texts, what
    at.button(key="ov_2").click().run()
    assert at.session_state["goto"] == {"page": "live", "account": 2}


# --------------------------------------------------------------------------- Users, Accounts, Audit log


def _pick_user(at: AppTest, uid: int) -> AppTest:
    at.selectbox(key="user_pick").set_value(uid).run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_users_page_lists_everyone_with_kpis_and_a_panel():
    at = _run("admin_views.users")
    assert any("cy@example.com" in d.value["email"].tolist() for d in at.dataframe)
    assert next(m for m in at.metric if m.label == "Logins locked").value == "1"
    assert [t.label for t in at.tabs][:5] == ["Access", "Login & security", "Role", "Activity", "Suspend / withdraw"]
    _tab(at, f"utabs_{at.session_state['user_pick']}", "Activity")
    assert any("account_connected" in d.value.get("action", []).tolist() for d in at.dataframe
               if "action" in d.value.columns)


def test_a_role_change_needs_confirmation():
    at = _pick_user(_run("admin_views.users"), 1)
    assert at.button(key="role_1").disabled
    at.checkbox(key="role_sure_1").check().run()
    at.button(key="role_1").click().run()
    assert _posted(at, "/admin/users/1") == [{"role": "admin"}]


def test_a_locked_login_is_cleared_and_an_unaccepted_invite_withdrawn():
    at = _pick_user(_run("admin_views.users"), 2)  # Bob: locked
    at.button(key="unlock_2").click().run()
    assert ("/admin/users/2/unlock", None) in at.session_state["api"].posted
    at = _pick_user(_run("admin_views.users"), 3)  # Cy: never accepted, no account
    assert at.button(key="withdraw_3").disabled
    at.checkbox(key="withdraw_sure_3").check().run()
    at.button(key="withdraw_3").click().run()
    assert ("/admin/users/3", None) in at.session_state["api"].posted


def test_ending_access_today_asks_to_confirm():
    from datetime import date

    at = _pick_user(_run("admin_views.users"), 1)
    at.date_input(key="until_1").set_value(date.today()).run()
    assert any("ends their access" in w.value for w in at.warning)
    assert at.button(key="save_until_1").disabled
    at.checkbox(key="until_sure_1").check().run()
    at.button(key="save_until_1").click().run()
    assert _posted(at, "/admin/users/1")[0]["access_until"].startswith(date.today().isoformat())


def test_inviting_an_administrator_needs_the_box_ticked():
    at = _run("admin_views.users")
    at.text_input(key="inv_email_0").input("dee@example.com")
    at.selectbox(key="inv_role_0").select("admin")
    at.button[0].click().run()  # the form's submit
    assert not _posted(at, "/admin/users") and any("administrator" in e.value for e in at.error)


def test_accounts_are_changed_in_a_dialog():
    at = _run("admin_views.accounts")
    assert {b.key for b in at.button} >= {"amanage_1", "amanage_2", "amanage_3"}
    assert not at.checkbox  # no account controls until a dialog opens
    at.button(key="amanage_3").click().run()  # Bob's demo: pending, live not allowed yet
    assert not at.exception, [e.value for e in at.exception]
    assert at.button(key="aact_3").label == "Activate"
    assert at.button(key="alive_3").label == "Allow live trading" and at.button(key="alive_3").disabled
    at.checkbox(key="alive_sure_3").check().run()
    at.button(key="alive_3").click().run()
    assert {"allow_live": True} in _posted(at, "/admin/accounts/3")
    assert "manage_account" not in at.session_state  # saved: the dialog closed
    at.button(key="amanage_2").click().run()
    at.text_input(key="alabel_2").input("Ann real").run()
    at.button(key="arename_2").click().run()
    assert {"label": "Ann real"} in _posted(at, "/admin/accounts/2")


def test_the_audit_log_filters_by_group():
    at = _run("admin_views.audit")
    assert [t.label for t in at.tabs] == ["Activity", "Mode changes", "Refused", "Errors"]
    (everything,) = [d.value for d in at.dataframe if "group" in d.value.columns]
    assert {"Users", "Logins & security", "Brakes & pauses", "Commands"} <= set(everything["group"])
    at.button_group(key="au_group").set_value("Logins & security").run()
    (logins,) = [d.value for d in at.dataframe if "group" in d.value.columns]
    assert set(logins["action"]) == {"login_failed"}
    at.button_group(key="au_group").set_value("Commands").run()
    (cmds,) = [d.value for d in at.dataframe if "group" in d.value.columns]
    assert set(cmds["action"]) == {"api:set_mode"}


# --------------------------------------------------------------------------- My account, login, logout


def test_client_gets_a_telegram_link_code():
    """The button once shared its key with the stored code: StreamlitWidgetAlreadyInstantiatedError on click."""
    at = _run("client_views.my_account", role="client")
    assert [t.label for t in at.tabs][:4] == ["Trading", "MT5 account", "Telegram", "Security"]
    at.button(key="tg_code_btn").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(c.value == "/start t_demo123" for c in at.code)
    assert at.get("image") and any("Scan it with your phone" in c.value for c in at.caption)  # the QR code


def test_the_connect_form_forgets_what_was_typed_after_a_connect():
    """FR-54: the MT5 password must not stay in the browser tab's state once the server has sealed it."""
    at = _run("client_views.my_account", role="client")
    fields = {t.label: t for t in at.text_input}
    fields["Name for it"].input("My demo")
    fields["MT5 login (account number)"].input("81230000")
    fields["Server"].input("Exness-MT5Trial9")
    fields["MT5 password"].input("mt5-secret-Pa55")
    next(b for b in at.button if b.label == "Connect").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert _posted(at, "/accounts") == [{"label": "My demo", "mt5_login": 81230000,
                                         "mt5_server": "Exness-MT5Trial9", "password": "mt5-secret-Pa55"}]
    assert not [t for t in at.text_input if t.label == "MT5 password" and t.value]  # a fresh, empty form
    assert at.session_state["connect_n"] == 1  # the form was rebuilt under a new key: its old state is dropped
    at.run()
    assert len(_posted(at, "/accounts")) == 1


def test_the_administrator_has_a_my_account_page_too():
    at = _run("client_views.my_account")
    assert [t.label for t in at.tabs] == ["Telegram", "Security"]
    assert any("TELEGRAM_CHAT_ID" in c.value for c in at.caption)
    assert any("api.auth reset-2fa" in c.value for c in at.caption)


def _login_screen(state: dict, invite: str | None) -> None:
    import streamlit as st

    from dashboard import client, login
    from dashboard.demo import DemoApi

    client.Api.from_session = classmethod(lambda cls: DemoApi())
    for k, v in state.items():
        st.session_state.setdefault(k, v)
    if invite:
        st.query_params["invite"] = invite
    login.show()


@pytest.mark.parametrize("state,invite,first_label", [
    ({}, None, "Email or username"),
    ({"mfa": {"token": "t", "enroll": False, "name": "owner"}}, None, "6-digit code from your authenticator app"),
    ({"mfa": {"token": "t", "enroll": True, "name": "owner"}}, None, "6-digit code"),
    ({}, "i_demo", "Password (at least 10 characters)"),
])
def test_login_screens(state, invite, first_label):
    at = AppTest.from_function(_login_screen, args=(state, invite), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.text_input[0].label == first_label


def test_the_invite_page_shows_whose_login_it_is_and_refuses_a_dead_link():
    at = AppTest.from_function(_login_screen, args=({}, "i_demo"), default_timeout=30)
    at.run()
    assert any("cy@example.com" in m.value for m in at.markdown)
    at = AppTest.from_function(_login_screen, args=({}, "i_old"), default_timeout=30)
    at.run()
    assert not at.text_input and any("invalid or has expired" in e.value for e in at.error)


def test_enrolment_shows_the_recovery_codes_once_then_logs_in():
    state = {"mfa": {"token": "t", "enroll": True, "name": "owner"}}
    at = AppTest.from_function(_login_screen, args=(state, None), default_timeout=30)
    at.run()
    at.text_input[0].input("123456")
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert "a1b2c-3d4e0" in at.code[0].value and "token" not in at.session_state
    at.checkbox(key="codes_saved").check().run()
    at.button[-1].click().run()
    assert at.session_state["token"] == "demo" and "recovery_codes" not in at.session_state


def test_login_page_and_the_shell():
    at = AppTest.from_file("../dashboard/app.py", default_timeout=30)
    at.run()
    assert not at.exception
    assert at.text_input[0].label == "Email or username" and at.button  # the login form (form submit button)


def test_logging_out_forgets_everything_the_tab_held():
    """FR-51: the previous user's Telegram code or invite link must not show to the next login in this tab."""

    def page() -> None:
        import streamlit as st

        from dashboard.common import clear_session

        if "step" not in st.session_state:
            st.session_state.update(token="t", tg_code={"code": "t_x"}, last_invite=("a@b.c", "url"), step=1)
            return
        clear_session()

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    at.run()
    assert not any(k in at.session_state for k in ("token", "tg_code", "last_invite"))


def test_a_refused_session_returns_to_the_login_with_the_reason():
    """A suspended user's next call (even from the 2 s Live refresh) ends the session and keeps the reason for the
    login page."""

    def page() -> None:
        from types import SimpleNamespace

        import httpx
        import streamlit as st

        from dashboard import client
        from dashboard.client import Api, ApiError

        real = client._http  # the dashboard's one HTTP client (FR-57): answer 401 in its place
        client._http = lambda: SimpleNamespace(
            request=lambda *a, **k: httpx.Response(401, json={"detail": "your access is suspended"}))
        st.session_state["token"] = "t"
        st.session_state["tg_code"] = {"code": "t_x"}
        try:
            Api("http://api", "t").get("/status")
        except ApiError as e:
            st.write(str(e))
        finally:
            client._http = real

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert at.session_state["login_error"] == "your access is suspended" and "token" not in at.session_state
    assert "tg_code" not in at.session_state


def test_an_unreachable_api_keeps_the_session(monkeypatch):
    """FR-54: an API restart used to log every user out (password and 2FA again)."""
    from types import SimpleNamespace

    import httpx

    def down(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    # the page tests above replace Api.from_session with the demo: this one needs the real client again
    import streamlit as st

    from dashboard import client

    monkeypatch.setattr(client, "_http", lambda: SimpleNamespace(request=down, get=down))
    monkeypatch.setattr(client.Api, "from_session", classmethod(
        lambda cls: cls("http://api.invalid", st.session_state.get("token"), st.session_state.get("account_id"))))
    at = AppTest.from_file("../dashboard/app.py", default_timeout=30)
    at.session_state["token"] = "t"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.session_state["token"] == "t" and "login_error" not in at.session_state
    assert any("Cannot reach the server. Your session is kept" in w.value for w in at.warning)
    assert at.button(key="api_retry").label == "Try again" and not at.text_input  # not the login form


def test_what_the_bot_did_with_a_saved_config():
    from dashboard import fmt
    from dashboard.common import reload_note, saved_note

    assert reload_note({"status": "ok", "ok": True, "message": "configs reloaded: risk v3"}) == \
        ("The bot reloaded it.", "success")
    assert reload_note({"status": "offline", "ok": False}) == \
        ("Bot offline: it loads the new version when it starts.", "info")
    assert reload_note(None)[1] == "info"  # an older API answered no reload at all
    text, tone = reload_note({"status": "ok", "ok": True, "message": "configs reloaded: risk v3; fell back to Off: "
                                                                     "risk settings not set"})
    assert tone == "warning" and text == "The bot reloaded it and fell back to Off: risk settings not set."
    assert reload_note({"status": "timeout", "ok": False, "message": "bot did not answer in time"})[1] == "warning"
    assert reload_note({"status": "refused", "ok": False, "message": "no"}) == \
        ("The bot did not reload it: no.", "warning")
    assert saved_note("Saved v3.", {"status": "ok", "ok": True}) == ("Saved v3. The bot reloaded it.", "success")
    assert [fmt.age(x) for x in (None, 3, 600, 7200, 3 * 86400)] == ["-", "3 s", "10 min", "2 h", "3 d"]


def test_names_people_chose_are_escaped_in_titles():
    """An account label is typed by its client and shown on the administrator's Overview (FR-54)."""
    def page() -> None:
        from dashboard import ui

        ui.card_title('#2 <img src=x onerror="alert(1)"> · ann@example.com')
        ui.header("Live", "<b>bold</b> & co")

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    shown = " ".join(str(h.proto.body) for h in at.get("html"))
    assert "<img" not in shown and "&lt;img src=x" in shown and "&lt;b&gt;bold&lt;/b&gt; &amp; co" in shown


@pytest.mark.parametrize("role", ["admin", "client"])
def test_the_shell_opens_every_page_of_each_role(role):
    """The real app (dashboard/app.py through the demo wrapper): navigation per role, the sidebar, and every page
    reached the way the pages jump (common.go_to); the client never gets the administrator's banner."""
    app = str(Path(__file__).resolve().parents[1] / "dashboard" / "demo_app.py")
    at = AppTest.from_file(app, default_timeout=60)
    if role == "client":
        at.query_params["role"] = "client"
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title[0].value == ("Overview" if role == "admin" else "Live")
    for spec in (s for g in nav.pages_for(role, True).values() for s in g):
        at.session_state["goto"] = {"page": spec.key}
        at.run()
        assert not at.exception, (spec.key, [e.value for e in at.exception])
        assert at.title[0].value == spec.title
        assert not [w for w in at.warning if "Viewing client account" in w.value]
    if role == "admin":
        at.session_state["goto"] = {"page": "live", "account": 2}
        at.run()
        assert any("Viewing client account #2" in w.value for w in at.warning)


# --------------------------------------------------------------------------- FR-55: one command and feedback path


def test_a_command_the_bot_has_not_answered_yet_is_noted_for_its_late_answer():
    from bot import commands
    from dashboard.client import ApiPending

    at = _run("views.live", sim={"mode": "approve"})
    at.session_state["api"].sim["fail"]["/mode"] = ApiPending(commands.TIMEOUT, "c" * 32, "set_mode")
    at.button_group(key="mode_pick_approve").set_value("watch").run()
    at.button(key="mode_apply").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(e.value == f"Last action: {commands.TIMEOUT}" for e in at.error)  # the shared words, no "504:"
    (pending,) = at.session_state["pending_cmds"]
    assert pending["id"] == "c" * 32 and pending["what"] == "Switch to WATCH" and pending["path"] == "/mode"
    assert pending["account"] is None and pending["at"] > 0


def test_an_offline_answer_is_shown_in_the_shared_words_without_the_status_number():
    from dashboard.client import ApiError

    words = "Not sent: the bot is offline (last seen 40 s ago). Nothing was changed."
    at = _run("views.live")
    at.session_state["api"].sim["fail"]["/stop"] = ApiError(f"503: {words}", 503, words)
    at.button(key="stop_now").click().run()
    assert any(e.value == f"Last action: {words}" for e in at.error)
    assert "pending_cmds" not in at.session_state  # nothing was sent: nothing to wait for


def test_the_api_asking_for_a_confirm_the_page_did_not_show_sends_nothing_and_says_so():
    """The bot's mode moved on between the page's read and the click: the API (which enforces the same rule)
    answers 428; the page says what to do instead of showing a bare error."""
    from bot import commands
    from dashboard.client import ApiError

    q = commands.confirm_question("set_mode", {"mode": "auto"}, {"mode": "watch"})
    at = _run("views.live", sim={"mode": "auto"})
    at.session_state["api"].sim["fail"]["/mode"] = ApiError(f"428: {q}", 428, q)
    at.button_group(key="mode_pick_auto").set_value("watch").run()
    at.button(key="mode_apply").click().run()
    assert any(e.value == f"Last action: Not sent, it needs your Confirm: {q} Use the button again."
               for e in at.error)


def test_the_demo_api_enforces_the_confirm_rule_like_the_real_one():
    from dashboard.client import ApiError
    from dashboard.demo import DemoApi

    api = DemoApi()
    api.sim["mode"] = "approve"
    for path, body in (("/mode", {"mode": "auto"}), ("/close-all", {}), ("/stop", {"close_positions": True})):
        with pytest.raises(ApiError) as e:
            api.post(path, body)
        assert e.value.status == 428 and "?" in e.value.detail, path  # the question the Confirm step asks
    assert api.sim["mode"] == "approve"  # nothing was carried out
    assert api.post("/stop", {"close_positions": False})["ok"]  # reduces risk: no question
    api.sim["mode"] = "approve"
    done = api.post("/mode", {"mode": "auto", "confirmed": True})
    assert done["ok"] and len(done["command_id"]) == 32 and api.sim["mode"] == "auto"
    assert api.post("/mode", {"mode": "auto"})["ok"]  # already in Auto: nothing to confirm
    api.sim["online"] = False
    assert api.post("/close-all", {})["ok"] is True  # (the real API answers 503 here; the demo has no bot at all)


def test_risk_limits_and_the_config_editor_save_through_one_writer_with_the_version_they_opened():
    import yaml

    at = _run("risk_views.risk_limits")
    at.number_input(key="rk_dl_10").set_value(1.5).run()
    at.button(key="rk_save").click().run()
    (saved,) = _posted(at, "/configs/risk")
    assert saved["base_version"] == 10 and saved["comment"] == "Risk & limits" and "version" not in saved["data"]

    at = _run("strategy_views.config_editor")
    data = yaml.safe_load(at.text_area[0].value)
    data["approval_timeout_seconds"] = int(data["approval_timeout_seconds"]) + 60
    at.text_area[0].set_value(yaml.safe_dump(data, sort_keys=False)).run()
    at.button(key="cfg_validate").click().run()
    at.button(key="cfg_save").click().run()
    (saved,) = _posted(at, "/configs/risk")
    assert saved["base_version"] == 10 and "version" not in saved["data"]
    assert len(_posted(at, "/configs/risk/validate")) == 1  # validated once, by the Validate button


def test_a_save_from_a_page_that_is_behind_is_shown_as_refused_and_nothing_is_reported_saved():
    from dashboard.client import ApiError

    words = "The config changed since you opened it (now v11): reload the page."
    at = _run("risk_views.risk_limits")
    at.session_state["api"].sim["fail"]["/configs/risk"] = ApiError(f"409: {words}", 409, words)
    at.number_input(key="rk_dl_10").set_value(1.5).run()
    at.button(key="rk_save").click().run()
    assert any(words in e.value for e in at.error)
    assert not at.success and not any("Saved as risk version" in i.value for i in at.info)


def _me_page() -> None:
    import streamlit as st

    from dashboard import client, common
    from dashboard.demo import DemoApi

    class Counting(DemoApi):
        def get(self, path, **params):
            st.session_state["gets"] = st.session_state.get("gets", 0) + (path == "/me")
            return super().get(path, **params)

    client.Api.from_session = classmethod(lambda cls: Counting(role="client"))
    st.session_state["token"] = "demo"
    st.write(common.me().get("name", ""))


def test_pages_take_the_logged_in_user_from_the_session_and_ask_the_api_only_without_it():
    at = AppTest.from_function(_me_page, default_timeout=30)
    at.run()
    assert at.markdown[0].value == "ann@example.com" and at.session_state["gets"] == 1  # a page run by itself
    at.session_state["me"] = {"name": "the app read this once", "role": "client"}  # what dashboard/app.py keeps
    at.run()
    assert at.markdown[0].value == "the app read this once" and at.session_state["gets"] == 1  # no second read


def test_a_saved_config_whose_reload_is_not_answered_yet_is_noted_too():
    at = _run("risk_views.risk_limits")
    at.session_state["api"].sim["reload"] = {"status": "timeout", "ok": False, "fell_back": False,
                                             "message": "Sent, but the bot has not answered yet.",
                                             "command_id": "e" * 32}
    at.number_input(key="rk_dl_10").set_value(1.5).run()
    at.button(key="rk_save").click().run()
    assert any("Saved as risk version 11" in w.value and "did not confirm the reload in time" in w.value
               for w in at.warning)  # saved all the same
    (pending,) = at.session_state["pending_cmds"]
    assert pending["id"] == "e" * 32 and pending["what"] == "Reload after saving risk"


def test_a_switch_the_bot_has_not_answered_yet_is_noted_and_said_in_the_shared_words():
    from bot import commands
    from dashboard.client import ApiPending

    at = _run("strategy_views.strategies")
    at.session_state["api"].sim["fail"]["/switches"] = ApiPending(commands.TIMEOUT, "f" * 32, "set_switch")
    at.toggle(key="sw_0_order_block_EURUSD_1").set_value(False)
    at.button(key="sw_apply").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(f"order_block:EURUSD: {commands.TIMEOUT}" in e.value for e in at.error)
    (pending,) = at.session_state["pending_cmds"]
    assert pending["id"] == "f" * 32 and pending["what"] == "order_block:EURUSD off"


# --------------------------------------------------------------------------- FR-56: the missing web workflows

LIMIT = {"reason": "daily loss 3.2% >= limit 3%", "forced": True, "by": "system", "source": "bot", "from": "auto",
         "to": "off", "at": "2026-11-11T14:02:00+00:00", "before_restart": None}
RESTART = {"reason": "startup (previous mode: auto)", "forced": True, "by": "system", "source": "boot", "from": "auto",
           "to": "off", "at": "2026-11-11T06:00:00+00:00",
           "before_restart": {"to": "auto", "by": "Administrator", "reason": "trusting it"}}


def _has_button(at: AppTest, key: str) -> bool:
    return any(b.key == key for b in at.button)


def _resume(mode: str) -> dict:
    return {"mode": mode, "since": RESTART["at"], "valid_until": "2026-11-11T18:00:00+00:00"}


@pytest.mark.parametrize("role", ["admin", "client"])
def test_live_says_why_the_bot_is_off_and_offers_no_resume_after_a_limit(role):
    """Both roles read the reason (it used to be in the administrator's Audit log only); after a limit or a fault
    there is no Resume, only the reason."""
    at = _run("views.live", role=role, sim={"mode": "off", "off_reason": LIMIT,
                                            "managing_in_off": {"positions": 1, "next_time_exit": None}})
    (banner,) = [e.value for e in at.error if "Off since" in e.value]
    assert "the bot switched itself off: daily loss 3.2% >= limit 3%." in banner
    assert "Still managing 1 open bot trade(s)" in banner
    assert not _has_button(at, "resume_mode")
    assert any("Nothing resumes by itself" in c.value for c in at.caption)
    assert not at.session_state["api"].posted


def test_no_banner_while_the_bot_trades_or_is_not_running():
    at = _run("views.live", sim={"mode": "auto", "off_reason": LIMIT})
    assert not [e for e in at.error if "Off since" in e.value]
    at = _run("views.live", sim={"mode": "off", "online": False, "off_reason": LIMIT, "resume": _resume("auto")})
    assert not [e for e in at.error if "Off since" in e.value] and not _has_button(at, "resume_mode")


def test_a_close_the_bot_keeps_trying_is_shown_on_live():
    at = _run("views.live", sim={"close_retrying": [{"what": "time exit of EURUSD 1001", "attempts": 3,
                                                     "last_error": "NO_MONEY: x", "next_try_in_s": 15}]})
    assert any(w.value.startswith("Still trying: time exit of EURUSD 1001 (3 failed attempt(s)") for w in at.warning)


@pytest.mark.parametrize("role", ["admin", "client"])
def test_resume_after_a_restart_is_one_click_for_watch(role):
    at = _run("views.live", role=role, sim={"mode": "off", "off_reason": RESTART, "resume": _resume("watch")})
    (banner,) = [i.value for i in at.info if "Off since" in i.value]
    assert "the bot restarted (it always starts in Off). Before that: AUTO, trusting it." in banner
    assert at.button(key="resume_mode").label == "Resume Watch"
    assert any("Valid until 11-11 21:00." in c.value for c in at.caption)
    at.button(key="resume_mode").click().run()
    assert _posted(at, "/mode") == [{"mode": "watch", "reason": "resumed after a restart"}]
    assert not [i for i in at.info if "Off since" in i.value]  # trading again: nothing to explain


def test_resuming_auto_asks_to_confirm_like_any_switch_to_auto():
    at = _run("views.live", sim={"mode": "off", "off_reason": RESTART, "resume": _resume("auto")})
    at.button(key="resume_mode").click().run()
    assert not _posted(at, "/mode")  # a question first
    assert any(w.value.startswith("Switch to AUTO?") for w in at.warning)
    at.button(key="confirm_yes_mode").click().run()
    assert _posted(at, "/mode") == [{"mode": "auto", "reason": "resumed after a restart", "confirmed": True}]


def test_an_offer_that_ran_out_shows_no_resume_button():
    """The API applies the one rule (12 h after the restart); without its offer the page shows the reason only."""
    at = _run("views.live", sim={"mode": "off", "off_reason": RESTART, "resume": None})
    assert [i for i in at.info if "the bot restarted" in i.value] and not _has_button(at, "resume_mode")


def test_a_late_answer_arrives_as_the_last_action_and_is_no_longer_waited_for():
    from bot import commands
    from dashboard.client import ApiPending

    at = _run("views.live", sim={"mode": "approve"})
    sim = at.session_state["api"].sim
    sim["fail"]["/mode"] = ApiPending(commands.TIMEOUT, "c" * 32, "set_mode")
    at.button_group(key="mode_pick_approve").set_value("watch").run()
    at.button(key="mode_apply").click().run()
    assert any("Waiting for the bot's answer to: Switch to WATCH" in i.value for i in at.info)
    assert len(at.session_state["pending_cmds"]) == 1
    sim["fail"].clear()
    sim["late"]["c" * 32] = {"ok": True, "message": "mode watch"}  # the bot answered meanwhile
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert any(s.value == "Last action: Late answer to Switch to WATCH: mode watch" for s in at.success)
    assert at.session_state["pending_cmds"] == []
    assert not [i for i in at.info if "Waiting for the bot's answer" in i.value]
    assert [p for p, _ in at.session_state["api"].posted] == ["/mode"]  # looking for the answer sends nothing


def test_a_command_never_answered_is_given_up_on_after_a_minute():
    at = _run("views.live")
    at.session_state["pending_cmds"] = [{"id": "e" * 32, "what": "Close all trades", "path": "/close-all",
                                         "account": None, "at": 1.0}]  # long ago
    at.run()
    assert any(e.value == "Last action: Still no answer to Close all trades: check the Live page before repeating it."
               for e in at.error)
    assert at.session_state["pending_cmds"] == []


def test_analyze_shows_the_reading_and_takes_a_setup_once_after_confirm():
    from dashboard.demo import DEMO_SETUP

    at = _run("analysis_views.analyze", sim={"mode": "auto"})
    assert at.title[0].value == "Analyze" and not at.session_state["api"].posted
    at.selectbox(key="an_symbol").set_value("XAUUSD")  # inside the form: sent with its button
    at.button(key="an_go").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert _posted(at, "/analyze") == [{"symbol": "XAUUSD"}]
    assert at.session_state["analysis"]["data"]["symbol"] == "XAUUSD"
    assert any("Entry ~4,046.8" in m.value and "2R" in m.value for m in at.markdown)
    take = at.button(key=f"an_take_{DEMO_SETUP}")
    assert take.label == "Take order block SELL XAUUSD…" and not take.disabled
    take.click().run()
    assert not _posted(at, f"/setups/{DEMO_SETUP}/take")  # a question first
    assert any(w.value.startswith("Take order block SELL XAUUSD? Sized by the risk limits") for w in at.warning)
    at.button(key=f"confirm_yes_take_{DEMO_SETUP}").click().run()
    assert _posted(at, f"/setups/{DEMO_SETUP}/take") == [{"confirmed": True, "symbol": "XAUUSD",
                                                          "strategy": "order_block", "side": "sell"}]
    assert any(s.value.startswith("Last action: Order sent: SELL XAUUSD") for s in at.success)
    at.run()
    assert len(_posted(at, f"/setups/{DEMO_SETUP}/take")) == 1  # nothing is sent again on a rerun


def test_cancelling_a_take_sends_nothing():
    from dashboard.demo import DEMO_SETUP

    at = _run("analysis_views.analyze", sim={"mode": "approve"})
    at.button(key="an_go").click().run()
    at.button(key=f"an_take_{DEMO_SETUP}").click().run()
    at.button(key=f"confirm_no_take_{DEMO_SETUP}").click().run()
    assert not _posted(at, f"/setups/{DEMO_SETUP}/take") and _has_button(at, f"an_take_{DEMO_SETUP}")


def test_the_bots_refusal_of_a_take_is_said_in_plain_words():
    from dashboard.demo import DEMO_SETUP

    at = _run("analysis_views.analyze", sim={"mode": "auto", "take": {
        "ok": False, "message": "a new M15 candle closed since the analysis: analyse again",
        "data": {"code": "stale_candle"}}})
    at.button(key="an_go").click().run()
    at.button(key=f"an_take_{DEMO_SETUP}").click().run()
    at.button(key=f"confirm_yes_take_{DEMO_SETUP}").click().run()
    assert any(e.value == "Last action: Not sent: a new M15 candle closed since the analysis: analyse again"
               for e in at.error)


@pytest.mark.parametrize(("sim", "why"), [
    ({"mode": "off"}, "the mode is Off: a setup is taken in Approve or Auto"),
    ({"mode": "watch"}, "the mode is Watch: a setup is taken in Approve or Auto"),
])
def test_take_is_disabled_when_it_cannot_work(sim, why):
    from dashboard.demo import DEMO_SETUP

    at = _run("analysis_views.analyze", sim=sim)
    at.button(key="an_go").click().run()
    assert at.button(key=f"an_take_{DEMO_SETUP}").disabled
    assert any(c.value == f"Not available: {why}." for c in at.caption)


def test_a_setup_that_has_expired_or_cannot_be_taken_says_so():
    from dashboard.demo import DEMO_SETUP, demo_analysis

    at = _run("analysis_views.analyze", sim={"mode": "auto"})
    at.button(key="an_go").click().run()
    at.session_state["analysis"] = {**at.session_state["analysis"], "at": 1.0}  # analysed long ago
    at.run()
    assert at.button(key=f"an_take_{DEMO_SETUP}").disabled
    assert any("this analysis is too old: analyze again" in c.value for c in at.caption)
    data = demo_analysis("XAUUSD")
    data["strategies"][0]["signal"] = {**{k: v for k, v in data["strategies"][0]["signal"].items()
                                          if k not in ("setup_id", "expires_in")},
                                       "tradable": False, "not_tradable": "the signal engine places no orders"}
    at.session_state["analysis"] = {"data": data, "at": at.session_state["analysis"]["at"]}
    at.run()
    assert not _has_button(at, f"an_take_{DEMO_SETUP}")
    assert any(c.value == "Cannot be taken: the signal engine places no orders." for c in at.caption)


def test_analyze_needs_the_bot_and_keeps_no_old_reading_when_it_fails():
    from dashboard.client import ApiError

    at = _run("analysis_views.analyze", sim={"online": False})
    assert at.button(key="an_go").disabled
    words = "Not sent: the bot is offline (last seen 40 s ago). Nothing was changed."
    at = _run("analysis_views.analyze")
    at.button(key="an_go").click().run()
    assert "analysis" in at.session_state
    at.session_state["api"].sim["fail"]["/analyze"] = ApiError(f"503: {words}", 503, words)
    at.button(key="an_go").click().run()
    assert "analysis" not in at.session_state and any(e.value == f"Last action: {words}" for e in at.error)


def test_a_drifting_pair_is_switched_off_from_the_drift_tab_at_once():
    at = _tab(_run("strategy_views.lab_drift"), "ld_tabs", "Drift")
    key = "drift_off_order_block_GBPUSD"  # live, significantly below its backtest, still switched on
    assert at.button(key=key).label == "Switch off Order blocks GBPUSD"
    assert not _has_button(at, "drift_off_session_breakout_XAUUSD")  # too few trades: not significant
    assert not _has_button(at, "drift_off_volume_profile_EURUSD")  # a paper row is nothing to switch
    at.button(key=key).click().run()
    assert _posted(at, "/switches") == [{"strategy": "order_block", "symbol": "GBPUSD", "enabled": False}]
    assert not _has_button(at, key)  # it is off now: nothing left to switch
    assert any(s.value == "Last action: order_block:GBPUSD off" for s in at.success)


def test_the_drift_switch_off_needs_the_bot():
    at = _tab(_run("strategy_views.lab_drift", sim={"online": False}), "ld_tabs", "Drift")
    assert at.button(key="drift_off_order_block_GBPUSD").disabled


def test_waiting_approvals_are_seen_from_every_page_and_one_click_from_live():
    """The real app through the demo wrapper: the sidebar's own refresh shows the Yes/No waiting on a page that is
    not Live, with a button that opens Live (it used to show on Live only)."""
    import streamlit as st

    st.cache_data.clear()  # the 1 s status cache is keyed by the API, not by the test: start from the demo's own
    app = str(Path(__file__).resolve().parents[1] / "dashboard" / "demo_app.py")
    at = AppTest.from_file(app, default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title[0].value == "Overview"
    assert [b.label for b in at.sidebar.button if b.key == "sidebar_answer"] == ["Answer"]
    assert not at.session_state["api"].posted  # the sidebar reads, it never sends
    at.button(key="sidebar_answer").click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title[0].value == "Live"
    assert not any(b.key == "sidebar_answer" for b in at.sidebar.button)  # on Live they are answered in the page
