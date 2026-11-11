"""The dashboard on canned data, to look at the design: no API, no MT5, no login, and buttons only answer "demo".

    .venv/bin/streamlit run dashboard/demo_app.py --server.port 8502
        ?login=1 shows the login page, ?role=client the client's view (Ann, account 2)
"""

from __future__ import annotations

import runpy
from pathlib import Path

import streamlit as st

from dashboard import client
from dashboard.demo import DemoApi

# ?role=client is read once: switching pages drops the query string, the demo keeps its role for the session
if "demo_role" not in st.session_state:
    st.session_state["demo_role"] = "client" if st.query_params.get("role") == "client" else "admin"
role = st.session_state["demo_role"]
if "api" not in st.session_state:  # one for the session: it remembers the mode and switches the buttons set
    st.session_state["api"] = DemoApi(role=role)
client.Api.from_session = classmethod(lambda cls: st.session_state["api"])  # every page reads the canned data
st.session_state["demo"] = True
st.session_state["me"] = DemoApi(role=role).me()
st.session_state["role"] = role
if "login" not in st.query_params:
    st.session_state["token"] = "demo"
runpy.run_path(str(Path(__file__).with_name("app.py")), run_name="__main__")
