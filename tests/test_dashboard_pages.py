"""Every dashboard page renders (no exception) on canned API data (dashboard/demo.py), with data and when empty, and
the workflows behave (FR-40, FR-51): the Neketrader look must never cost a working page (the Journal once crashed on
an open trade's NaN close time), and no page sends anything on a rerun."""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from dashboard import nav

ADMIN_PAGES = [s.target for group in nav.ADMIN_PAGES.values() for s in group]
CLIENT_PAGES = [s.target for group in nav.pages_for("client", True).values() for s in group]


def _page(name: str, empty: bool, role: str = "admin") -> None:
    import importlib

    import streamlit as st

    from dashboard import client
    from dashboard.demo import DemoApi

    if "api" not in st.session_state:
        st.session_state["api"] = DemoApi(empty=empty, role=role)
    client.Api.from_session = classmethod(lambda cls: st.session_state["api"])
    st.session_state["token"] = "demo"
    st.session_state["role"] = role
    module, _, fn = name.rpartition(".")
    getattr(importlib.import_module(f"dashboard.{module}"), fn)()


def _run(name: str, empty: bool = False, role: str = "admin") -> AppTest:
    at = AppTest.from_function(_page, args=(name, empty, role), default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def _posted(at: AppTest, path: str) -> list:
    return [body for p, body in at.session_state["api"].posted if p == path]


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
    frames = [d.value for d in at.dataframe]
    lab = next(f for f in frames if "p best-of-N" in f.columns)
    assert set(lab["verdict"]) >= {"holds up", "weak evidence", "not better than chance", "too few trades",
                                   "FAILED the holdout", "FAILED out of sample"}
    drift = next(f for f in frames if "z" in f.columns)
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
    assert {"symbols": ["XAUUSD", "EURUSD", "USDJPY", "XAGUSD"]} in _posted(at, "/admin/instruments")
    (saved,) = _posted(at, "/configs/risk")
    assert saved["data"]["symbols"]["XAGUSD"]["max_spread_points"] == 250.0
    assert saved["data"]["symbols"]["EURUSD"]["deviation_points"] == 6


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
        import httpx
        import streamlit as st

        from dashboard.client import Api, ApiError

        real = httpx.request
        httpx.request = lambda *a, **k: httpx.Response(401, json={"detail": "your access is suspended"})
        st.session_state["token"] = "t"
        st.session_state["tg_code"] = {"code": "t_x"}
        try:
            Api("http://api", "t").get("/status")
        except ApiError as e:
            st.write(str(e))
        finally:
            httpx.request = real

    at = AppTest.from_function(page, default_timeout=30)
    at.run()
    assert at.session_state["login_error"] == "your access is suspended" and "token" not in at.session_state
    assert "tg_code" not in at.session_state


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
