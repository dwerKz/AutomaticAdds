"""Start frames through the Gemini Batch API."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from video_ads.config import SETTINGS
from video_ads.generation.batch import refresh_batch_jobs, submit_image_batch
from video_ads.providers.gemini_batch import GeminiBatchClient
from video_ads.storage.database import load_jobs
from video_ads.ui.session import audit, show_df
from video_ads.ui.theme import header


def _client() -> GeminiBatchClient:
    return GeminiBatchClient(SETTINGS.gemini_api_key, SETTINGS.image_model)


STATUS_NAMES = {"queued": "Queued", "running": "In progress", "succeeded": "Completed", "failed": "failed",
                "cancelled": "Cancelled", "expired": "Expired"}


def _submit() -> None:
    if not st.session_state.package or not st.session_state.media.get("product_image"):
        st.error("A generated plan and product photo are required.")
        return
    if not SETTINGS.gemini_api_key:
        st.error("Add GEMINI_API_KEY to .env to use Batch.")
        return
    try:
        result = submit_image_batch(st.session_state.username, st.session_state.package, st.session_state.product,
                                    st.session_state.media["product_image"], _client())
        audit("batch_job_created", batch=result.get("name"))
        st.success(f"Images submitted: {result.get('name', result)}")
    except Exception as e:
        st.error(str(e))
        audit("batch_job_error", error=str(e))


def render_jobs_tab() -> None:
    header("Batch Jobs", "Generate start frames at a lower cost, with no guaranteed completion time. Completed frames are reused in Step 2.")
    send, refresh = st.columns(2)
    if send.button("Submit campaign images", type="primary", width="stretch"):
        _submit()
    if refresh.button("Refresh status", width="stretch"):
        try:
            st.info(f"{refresh_batch_jobs(st.session_state.username, _client())} jobs updated.")
        except Exception as e:
            st.error(str(e))
    rows = load_jobs(st.session_state.username)
    if not rows:
        st.caption("No jobs submitted yet.")
        return
    table = [(STATUS_NAMES.get(r[2], r[2]), pd.to_datetime(r[6], unit="s") if isinstance(r[6], float) else r[6],
              r[3] or "", r[4] or "") for r in rows]
    show_df(pd.DataFrame(table, columns=["Status", "Submitted", "Result", "Error"]))
