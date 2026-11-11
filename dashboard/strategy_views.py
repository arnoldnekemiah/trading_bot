"""The administrator's strategy pages (FR-22, FR-23, FR-43, FR-45, FR-47 to FR-49, FR-51):

- Strategies: what each strategy of the administrator's bot did on its last candle and its switches (Monitor), and
  every strategy, enabled or not, with its pairs, the lab's verdict on each and its exits in plain words (Strategies
  & pairs; edited in the Config editor). The scalping On/Off buttons (Gold, BTCUSD; FR-43/52) live here.
- Lab & drift: the lab's evidence behind each verdict, live results against the backtest, and Backtest vs live.
- Config editor: every config as YAML, validated and saved as a new version (the advanced way to change anything).

All of them read the administrator's own bot (account 1): strategies are global, client accounts trade the signals
it publishes."""

from __future__ import annotations

import difflib
from datetime import UTC, date, datetime, time, timedelta

import pandas as pd
import streamlit as st
import yaml

from bot import commands
from bot.config import deep_merge
from dashboard import fmt, reads, tables, ui
from dashboard.client import Api, ApiError, ApiPending
from dashboard.common import (
    ask_confirm,
    call,
    command,
    confirmed,
    confirming,
    done,
    go_to,
    is_admin,
    last_result,
    note,
    note_pending,
    outcome_words,
    owner_api,
    pending_panel,
    report,
    save_config,
    saved_note,
)

# --------------------------------------------------------------------------- Strategies


def _strategy_monitor(a: Api, state: dict) -> None:
    prof = reads.profile(a)
    ui.badges([(f"Profile: {prof[0]}", "violet", ":material/tune:"), (f"applied {prof[1]}", "gray")] if prof else
              [("Profile: custom", "gray", ":material/tune:")])
    df = tables.strategy_monitor(state, reads.enabled(a), reads.lab(a))
    if df.empty:
        ui.empty("No strategy has a pair enabled (Config editor, or scripts/set_profile.py).", ":material/rule:")
        return
    sty = df.style.map(lambda v: ui.tone_css("green") if v else "", subset=["signal"]) \
        .map(lambda v: ui.tone_css("orange") if v == "paused" else "", subset=["switch"]) \
        .map(lambda v: ui.tone_css(tables.lab_tone(v)), subset=["lab"])
    st.dataframe(sty, hide_index=True,
                 column_config={"decision": st.column_config.TextColumn(width="large"),
                                "lab": st.column_config.TextColumn(
                                    help="The lab's verdict on this strategy and pair (Lab & drift has the evidence): "
                                         "walk-forward trades and R out of sample, the t-stat of the average R. It "
                                         "tested the lab's own settings; the live ones may differ (the profile)."),
                                "last candle": st.column_config.TextColumn(help="Kampala time of the last closed "
                                                                                 "candle the strategy checked")})
    st.caption("Each strategy checks its rules on every closed candle inside its entry hours; the decision says why "
               "it did or did not trade. Lab: ✅ holds up · ⚠️ weak evidence or not better than chance · ⚪ too few "
               "trades · ❌ failed out of sample or in the holdout year. Live results are the forward test.")


def _switches(a: Api, state: dict, online: bool) -> None:
    """The switches as one form: change any of them, then Apply switches sends the changes (FR-54: a toggle never
    sends by itself). Each toggle's key carries the bot's own value, so a brake's pause, a change from Telegram or
    a send that failed is redrawn as it really is."""
    with ui.card("Strategy & pair switches"):
        st.caption("Pause a strategy, or one pair of it, without changing its settings: change the switches, then "
                   "Apply switches. A brake (Risk & limits) switches a pair off by itself; switch it back on here "
                   "once you have looked at it.")
        switches = state.get("switches", {})
        pauses = tables.brake_pauses(reads.brake_audit(a), datetime.now(UTC))
        n = st.session_state.get("sw_n", 0)  # bumped on every Apply: the toggles start again from the bot's values
        rows: list[tuple[str, str | None, bool, bool]] = []  # strategy, pair, the bot's value, the wanted value
        with st.form("switches", border=False):
            for strat, symbols in reads.enabled(a).items():
                if not symbols:
                    continue
                row = st.columns([2, *([1] * len(symbols))], vertical_alignment="center")
                cur = bool(switches.get(strat, True))
                rows.append((strat, None, cur, row[0].toggle(f"**{tables.strategy_label(strat)}**", value=cur,
                                                             key=f"sw_{n}_{strat}_{int(cur)}")))
                for col, sym in zip(row[1:], symbols, strict=True):
                    cur = bool(switches.get(f"{strat}:{sym}", True))
                    rows.append((strat, sym, cur, col.toggle(sym, value=cur, key=f"sw_{n}_{strat}_{sym}_{int(cur)}")))
            apply = st.form_submit_button("Apply switches", type="primary", icon=":material/check:",
                                          disabled=not online, key="sw_apply")
        if not online:
            st.caption("The bot is offline: switches cannot reach it.")
        if apply:
            changes = [(strat, sym, new) for strat, sym, cur, new in rows if new != cur]
            if not changes:
                st.info("No switch was changed.", icon=":material/info:")
            else:
                ok, messages = True, []
                with st.spinner("Sending to the bot…"):
                    for strat, sym, new in changes:
                        which = f"{strat}{':' + sym if sym else ''}"
                        try:
                            res = a.post("/switches", {"strategy": strat, "symbol": sym, "enabled": new})
                        except ApiPending as e:  # sent, not answered yet: it may still be switched
                            note_pending(e, f"{which} {'on' if new else 'off'}", "/switches", account=None)
                            res = {"ok": False, "message": f"{which}: {e.detail}"}
                        except ApiError as e:
                            res = {"ok": False, "message": f"{which} not changed: {outcome_words(e)}"}
                        ok = ok and bool(res.get("ok"))
                        messages.append(str(res.get("message", "")))
                report({"ok": ok, "message": "; ".join(messages)})
                st.session_state["sw_n"] = n + 1
                reads.clear_status()  # redraw the toggles from what the bot now says
                st.rerun()
        for (strat, sym), why in pauses.items():
            st.warning(f"{tables.strategy_label(strat)} {sym} was switched off by a brake: {why}",
                       icon=":material/front_hand:")


def _scalping(a: Api) -> None:
    """Scalping per pair (FR-43 Gold, FR-52 BTCUSD): one card per option with what it does, today's count, the
    lab's result and the administrator's On/Off button. The button asks to confirm and only adds or removes that
    pair (a new config version): trading still needs Approve or Auto, like every strategy."""
    status = call(a.get, "/scalping")
    if not status:
        return
    options = status.get("options") or []
    cols = st.columns(2)
    for i, opt in enumerate(options):
        with cols[i % 2]:
            _scalping_card(a, opt)


def _scalping_card(a: Api, opt: dict) -> None:
    card = tables.scalping_card(opt)
    key = f"{opt['strategy']}_{opt['symbol']}"
    with ui.card(opt.get("title") or f"Scalping on {opt.get('symbol')}"):
        ui.badges(card["badges"])
        st.write(card["rule"])
        st.caption(card["today"] + (f" · last check {card['decision']}" if card["decision"] else ""))
        st.caption(card["lab"] or f"The lab has not tested it yet: research/run_research.py --symbols {opt['symbol']} "
                                  f"--strategies {opt['strategy']} --tag {opt.get('lab_tag', 'scalp')} (README).")
        if not is_admin():
            return
        want = not card["on"]
        cid = f"scalp_{key}"
        if not confirming(cid):
            if st.button("Turn scalping on" if want else "Turn scalping off", key=f"scalp_switch_{key}",
                         icon=":material/bolt:", type="primary" if want else "secondary"):
                ask_confirm(cid, enabled=want)
            return
        target = bool(st.session_state["confirm"]["payload"].get("enabled"))
        lab = opt.get("lab")
        question = (f"{card['engine']} trades {opt['symbol']} by itself in Auto (in Approve it asks Yes/No). Lab: "
                    f"{lab.get('verdict') if lab else 'not run'}. Up to {opt.get('per_day', 1)} scalps a day "
                    "(Risk & limits → Trade frequency)." + (card["crypto_note"] or "")) if target else \
            (f"Turn {card['engine']} on {opt['symbol']} off? It opens no new scalps; its open trades keep their "
             "SL/TP.")
        payload = confirmed(cid, question, f"{commands.CONFIRM}: scalping {'on' if target else 'off'}",
                            yes_key=f"scalp_confirm_yes_{key}", no_key=f"scalp_confirm_no_{key}")
        if payload is not None:
            res = call(a.post, "/scalping", {"strategy": opt["strategy"], "symbol": opt["symbol"], "enabled": target})
            if res is not None:
                reads.clear()  # the monitor and the switches show the new pair list at once
                text, tone = saved_note(f"{opt.get('title', 'scalping')} {'on' if res.get('enabled') else 'off'} "
                                        f"(version {res.get('version')})", res.get("reload"))
                report({"ok": tone != "warning", "message": text})  # what the bot really did with it (FR-54)
            st.rerun()


def _strategy_card(name: str, cfg: dict, lab: dict[tuple[str, str], dict]) -> None:
    data = cfg.get("data") or {}
    syms = list(data.get("symbols") or [])
    tested = sorted(s for (n, s) in lab if n == name)
    with ui.card(f"{tables.strategy_label(name)} · {data.get('timeframe', '')}"):
        ui.badges([(", ".join(syms) if syms else "off: no pair enabled", "blue" if syms else "gray",
                    ":material/currency_exchange:"), (f"config v{cfg.get('version', '?')}", "gray")])
        verdicts = [(f"{s}: {lab[(name, s)].get('verdict')}"
                     + (f" (t {lab[(name, s)]['oos_t_stat']:.1f})" if lab[(name, s)].get("oos_t_stat") is not None
                        else ""), tables.VERDICT_TONE.get(lab[(name, s)].get("verdict"), "gray"),
                     ":material/science:") for s in tested]
        if verdicts:
            ui.badges(verdicts)
        else:
            st.caption("Not tested by the lab yet.")
        summaries: dict[str, list[str]] = {}
        for s in syms or [None]:
            merged = deep_merge(data.get("defaults") or {}, (data.get("overrides") or {}).get(s, {}) if s else {})
            summaries.setdefault(" · ".join(tables.exits_summary(merged)), []).append(s or "defaults")
        for text, who in summaries.items():
            st.caption(f"Exits ({', '.join(who)}): {text}")
        if st.button("Edit in the config editor", key=f"edit_{name}", icon=":material/code:", type="tertiary"):
            go_to("config_editor", cfg=name)


def _strategy_cards(a: Api) -> None:
    st.caption("Every strategy the bot knows, enabled or not, with the lab's verdict on each pair it tested and its "
               "exits. Settings are changed in the Config editor (a new version, validated first) or with a profile "
               "(scripts/set_profile.py).")
    lab = reads.lab(a)
    cfgs = {n: c for n, c in reads.configs(a).items() if n != "risk"}
    cols = st.columns(2)
    order = sorted(cfgs, key=lambda n: (not (cfgs[n].get("data") or {}).get("symbols"), tables.strategy_label(n)))
    for i, name in enumerate(order):
        with cols[i % 2]:
            _strategy_card(name, cfgs[name], lab)


def strategies() -> None:
    """The rule strategies of the administrator's bot: why each did or did not trade, its switches, and every
    strategy with its pairs, lab verdicts and exits."""
    a = owner_api()
    s = call(reads.status, a, strict=True) or {}
    state = s.get("state") or {}
    online = bool(s.get("online"))
    ui.header("Strategies", "Your bot (account 1): each strategy's check on its last closed candle and its switches; "
                            "every strategy with its pairs, the lab's verdict and its exits. Client accounts trade "
                            "the signals it publishes.",
              [("account 1 · your bot", "blue", ":material/smart_toy:")])
    last_result()
    pending_panel()  # a switch the bot has not answered yet: its late answer (FR-56)
    tabs = st.tabs(["Monitor", "Strategies & pairs"], key="st_tabs")
    with tabs[0]:
        _strategy_monitor(a, state)
        _switches(a, state, online)
    with tabs[1]:
        _scalping(a)
        _strategy_cards(a)


# --------------------------------------------------------------------------- Lab & drift


def _lab_evidence(a: Api) -> None:
    rows = reads.lab_rows(a)
    if not rows:
        ui.empty("No lab results yet: research/run_research.py writes them (README → Research again).",
                 ":material/science:")
        return
    df = tables.lab_evidence_frame(rows)
    counts = df["verdict"].value_counts().to_dict()
    ui.badges([(f"{v}: {n}", tables.VERDICT_TONE.get(v, "gray")) for v, n in counts.items()])
    sel = st.dataframe(df.style.map(lambda v: ui.tone_css(tables.VERDICT_TONE.get(v, "gray")), subset=["verdict"]),
                       hide_index=True, on_select="rerun", selection_mode="single-row", key="lab_table",
                       column_config={"verdict": st.column_config.TextColumn(width="medium")})
    st.caption("t: the walk-forward average R over its standard error (below 1 noise, 1.64 the usual 5% bar). avg R "
               "5-95%: bootstrap interval. p best-of-N: how often the best of all the settings tried, with no edge, "
               "would look as good (large = the search explains it). spread x1.5 and with news: the walk-forward "
               "sum R with a wider spread and with the news blackout. folds +: share of test windows the deployed "
               "setting was positive in; plateau: share of its neighbouring settings positive.")
    picked = sel.selection.rows if sel and sel.selection else []
    if not picked:
        st.caption("Select a row for its regimes and the setting deployed.")
        return
    r = rows[picked[0]]
    left, right = st.columns(2)
    with left, ui.card(f"{tables.strategy_label(r.get('strategy'))} {r.get('symbol')} · by market regime"):
        reg = tables.regime_frame(r.get("oos_by_regime"))
        if reg.empty:
            st.caption("No regime split in this lab run (re-run the lab).")
        else:
            st.dataframe(reg, hide_index=True)
            st.caption("Trend from the EMA(50) slope in ATR at entry; volatility from ATR against its 60-day median.")
    with right, ui.card("Setting deployed"):
        st_ = r.get("stability") or {}
        st.markdown(f"**{st_.get('pick', 'in-sample best')} pick** · " + (
            f"positive in {st_['folds_positive']:.0%} of the test windows" if st_.get("folds_positive") is not None
            else st_.get("why", "")))
        st.json(r.get("params") or {}, expanded=False)
        hold = r.get("insample_best_holdout") or {}
        if r.get("insample_best_params"):
            st.caption(f"The in-sample best would have made {hold.get('sum_r', '-')}R in the holdout year "
                       f"({hold.get('trades', 0)} trades). Report: {r.get('report', '-')}.")


def _drift(a: Api) -> None:
    rows = call(a.get, "/scorecards/drift") or []
    risk = (reads.configs(a).get("risk") or {}).get("data") or {}
    auto = bool(risk.get("drift_auto_pause"))
    left, right = st.columns([4, 1.4], vertical_alignment="center")
    with left:
        ui.badges([("drift auto-pause ON" if auto else "drift auto-pause off", "orange" if auto else "gray",
                    ":material/front_hand:")])
        st.caption("Live and paper trades of the last 90 days against the newest backtest of each strategy and pair. "
                   "z: how many standard errors the live average R sits below the backtest's; 2 or more is "
                   "significantly below. With the auto-pause on, such a live pair is switched off once a trading "
                   "day; otherwise the daily Telegram message offers a switch-off button.")
    if right.button("Brakes", key="drift_go_risk", icon=":material/shield:", width="stretch"):
        go_to("risk_limits")
    if not rows:
        ui.empty("No closed live or paper trades in the last 90 days.", ":material/compare_arrows:")
        return
    df = tables.drift_frame(rows)
    st.dataframe(df.style.map(lambda v: ui.tone_css(tables.DRIFT_TONE.get(v, "gray")), subset=["status"]),
                 hide_index=True)
    _drift_switch_offs(a, rows)


def _drift_switch_offs(a: Api, rows: list[dict]) -> None:
    """A Switch off button for each live pair that is significantly below its backtest and still switched on
    (FR-23, FR-56; Telegram's daily drift message has had it). Switching off only reduces risk, so it is carried
    out at once, with no Confirm (the shared rule, bot/commands.py)."""
    s = reads.status(a) or {}
    online = bool(s.get("online"))
    pairs = tables.drift_switch_offs(rows, (s.get("state") or {}).get("switches") or {})
    if not pairs:
        return
    with ui.card("Significantly below the backtest and still switched on"):
        st.caption("Switch off stops new trades of that strategy on that pair at once; its open trades keep their "
                   "SL/TP. Switch it back on on Strategies when you have looked at it."
                   + ("" if online else " The bot is offline: switches cannot reach it."))
        cols = st.columns(min(len(pairs), 3))
        for i, (strat, sym) in enumerate(pairs):
            name = f"{tables.strategy_label(strat)} {sym}"
            if cols[i % len(cols)].button(f"Switch off {name}", key=f"drift_off_{strat}_{sym}",
                                          icon=":material/front_hand:", disabled=not online, width="stretch"):
                command(a.post, "/switches", {"strategy": strat, "symbol": sym, "enabled": False},
                        what=f"Switch off {name}")
                reads.clear_status()
                st.rerun()


def _backtest_vs_live(a: Api) -> None:
    runs = call(a.get, "/backtests") or []
    if not runs:
        ui.empty("No backtest runs saved yet. Run `python -m research.run_backtest ... --save NAME`.",
                 ":material/science:")
        return
    labels = {r["id"]: f"#{r['id']} {r['name']} ({r['strategy']} v{r['config_version']}, "
                       f"{str(r['start'])[:10]} → {str(r['end'])[:10]})" for r in runs}
    with st.container(border=True):
        run_id = st.selectbox("Backtest run", list(labels), format_func=labels.get, key="bt_run")
        c = st.columns(3, vertical_alignment="bottom")
        kind = c[0].segmented_control("Compare with", ["live", "paper"], default="live", key="bt_kind") or "live"
        since = c[1].date_input("Live trades since", date.today() - timedelta(days=90), key="bt_since")
        only_version = c[2].checkbox("Only trades from this config version", key="bt_only")
    run = next(r for r in runs if r["id"] == run_id)
    cmp = call(a.get, f"/backtests/{run_id}/compare", kind=kind,
               since=datetime.combine(since, time.min, UTC).isoformat(),
               config_version=run["config_version"] if only_version else None)
    if not cmp:
        return
    rows = []
    for d in cmp["drift"]:
        status = ("not enough trades" if d.get("note") else "DRIFT" if d["drift"] else "within tolerance")
        rows.append({"metric": d["metric"], "backtest": d["backtest"], kind: d["live"], "difference": d["diff"],
                     "tolerance (±)": d["tolerance"], "status": status})
    if any(d["drift"] for d in cmp["drift"]):
        st.warning("Live results have drifted from the backtest beyond the agreed tolerance.",
                   icon=":material/warning:")
    tone = {"DRIFT": "red", "within tolerance": "green", "not enough trades": "gray"}
    with ui.card("Drift check"):
        df = ui.display(pd.DataFrame(rows), {c: "{:.3f}" for c in ("backtest", kind, "difference", "tolerance (±)")})
        st.dataframe(df.style.map(lambda v: ui.tone_css(tone.get(v, "gray")), subset=["status"]), hide_index=True)
    left, right = st.columns(2)
    with left, ui.card("Headline metrics"):
        st.dataframe(pd.DataFrame({"backtest": cmp["backtest"], kind: cmp["live"]}))
    with right, ui.card("By symbol"):
        bs = pd.DataFrame(cmp.get("backtest_by_symbol", {})).T.add_prefix("bt_")
        ls = pd.DataFrame(cmp.get("live_by_symbol", {})).T.add_prefix(f"{kind}_")
        st.dataframe(bs.join(ls, how="outer"))


def lab_drift() -> None:
    a = owner_api()
    ui.header("Lab & drift", "How much of each strategy's test result could be luck, and whether live results still "
                             "look like the backtest.")
    last_result()  # the answer to a Switch off sent from the Drift tab
    pending_panel()
    # only the selected tab runs (FR-57): every tab used to be computed on every rerun, so each click on the lab
    # table also asked the API for the drift of every pair and a backtest comparison (up to 100,000 trades each)
    tabs = st.tabs(["Lab evidence", "Drift", "Backtest vs live"], key="ld_tabs", on_change="rerun")
    with tabs[0]:
        if tabs[0].open:
            _lab_evidence(a)
    with tabs[1]:
        if tabs[1].open:
            _drift(a)
    with tabs[2]:
        if tabs[2].open:
            _backtest_vs_live(a)


# --------------------------------------------------------------------------- Config editor (FR-22)


def _config_label(n: str) -> str:
    return "Risk limits" if n == "risk" else tables.strategy_label(n)


def config_editor() -> None:
    a = owner_api()
    ui.header("Config editor", "Every config as YAML, the advanced way to change anything. Validate shows the "
                               "change; each save is a new version, and each trade records the version that made it. "
                               "Risk limits have their own form on Risk & limits.")
    note()
    names = call(a.get, "/configs") or ["risk"]
    names = ["risk", *[n for n in names if n != "risk"]]
    if st.session_state.get("cfg_pick") not in names:
        st.session_state["cfg_pick"] = "risk"
    name = st.pills("Config", names, key="cfg_pick", format_func=_config_label) or "risk"
    cur = call(a.get, f"/configs/{name}")
    if not cur:
        return
    left, right = st.columns([3, 2])
    with left, ui.card(f"{_config_label(name)} · YAML"):
        current_yaml = yaml.safe_dump(cur["data"], sort_keys=False)
        text = st.text_area("YAML", current_yaml, height=560, key=f"yaml_{name}_{cur['version']}",
                            label_visibility="collapsed")
    with right:
        with ui.card("Save a new version"):
            ui.badges([(f"active v{cur['version']}", "primary", ":material/verified:"),
                       (f"saving creates v{cur['version'] + 1}", "gray")])
            comment = st.text_input("What changed and why", key=f"cmt_{name}")
            try:
                data = yaml.safe_load(text) or {}
            except yaml.YAMLError as e:
                st.error(f"YAML error: {e}")
                return
            c1, c2 = st.columns(2)
            vkey = f"valid_{name}"
            if c1.button("Validate", icon=":material/fact_check:", width="stretch", key="cfg_validate"):
                st.session_state[vkey] = {"text": text, "version": cur["version"],
                                          "result": call(a.post, f"/configs/{name}/validate", {"data": data})}
            checked = st.session_state.get(vkey)
            validated = checked["result"] if checked else None
            # FR-54: only the text that was validated can be saved, so the change shown is the change saved
            fresh = bool(checked) and checked["text"] == text and checked["version"] == cur["version"]
            if checked and not fresh:
                st.info("The YAML changed since it was validated: validate again to see the change and save it.",
                        icon=":material/info:")
                c2.button(f"Save v{cur['version'] + 1}", type="primary", icon=":material/save:", width="stretch",
                          key="cfg_save", disabled=True)
            elif validated and validated.get("ok"):
                def canon(d: dict) -> list[str]:
                    return yaml.safe_dump({k: v for k, v in d.items() if k != "version"},
                                          sort_keys=True).splitlines(True)

                diff = "".join(difflib.unified_diff(canon(cur["data"]), canon(validated["normalized"]),
                                                    f"v{cur['version']}", "new"))
                if diff:
                    st.code(diff, language="diff")
                    if c2.button(f"Save v{cur['version'] + 1}", type="primary", icon=":material/save:",
                                 width="stretch", key="cfg_save"):
                        # the text was validated just above; a version saved meanwhile refuses this one (409)
                        res = save_config(a, name, data, comment, cur["version"], validate=False)
                        if res:
                            st.session_state.pop(vkey, None)
                            done(*saved_note(f"Saved {_config_label(name)} v{res['version']}", res.get("reload")))
                else:
                    st.info("No changes.", icon=":material/info:")
            elif validated:
                st.error("Validation failed", icon=":material/error:")
                st.dataframe(pd.DataFrame(validated["errors"]), hide_index=True)
        with ui.card("Version history"):
            vers = call(a.get, f"/configs/{name}/versions") or []
            if vers:
                df = pd.DataFrame(vers)
                df["created_at"] = df["created_at"].map(fmt.short)
                st.dataframe(df[["version", "created_at", "created_by", "comment"]], hide_index=True,
                             column_config={"comment": st.column_config.TextColumn(width="large")})
