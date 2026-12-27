"""Comparing ads from a CSV export of the ad platform."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from video_ads.analytics import analyze_performance
from video_ads.storage.database import save_analytics
from video_ads.ui.session import show_df
from video_ads.ui.theme import header


def render_analytics_tab() -> None:
    header("Results", "Upload a CSV from your ad platform to see which ad performs best.")
    f = st.file_uploader("CSV with campaign, ctr, and roas columns", type=["csv"])
    if not f:
        return
    try:
        df = pd.read_csv(f)
    except Exception as e:
        st.error(f"Invalid CSV: {e}")
        return
    show_df(df)
    if {"campaign", "ctr", "roas"}.issubset(df.columns):
        rows = json.loads(df.to_json(orient="records"))  # NaN -> null: valid JSON
        st.success(analyze_performance(rows))
        st.bar_chart(df.set_index("campaign")[["roas"]], horizontal=True, x_label="ROAS", y_label="")
        if st.button("Save results"):
            save_analytics(st.session_state.username, rows)
            st.success("Results saved.")
    else:
        st.warning("Missing columns: campaign, ctr, and roas are required.")
