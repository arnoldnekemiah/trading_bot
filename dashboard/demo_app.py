"""The dashboard on canned data, to look at the design: no API, no MT5, no login, and buttons only answer "demo".

    .venv/bin/streamlit run dashboard/demo_app.py --server.port 8502      (add ?login=1 to see the login page)
"""

from __future__ import annotations

import runpy
from pathlib import Path

import streamlit as st

from dashboard import client
from dashboard.demo import DemoApi

client.Api.from_session = classmethod(lambda cls: DemoApi())  # every page reads the canned data
st.session_state["demo"] = True
if "login" not in st.query_params:
    st.session_state["token"] = "demo"
runpy.run_path(str(Path(__file__).with_name("app.py")), run_name="__main__")
