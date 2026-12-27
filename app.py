"""Pipeline Video Ads - Streamlit entry point: `streamlit run app.py`."""
from __future__ import annotations

import html

from dotenv import load_dotenv

load_dotenv()  # before the rest, so every module sees the variables of .env

import streamlit as st  # noqa: E402

from video_ads.config import SETTINGS  # noqa: E402
from video_ads.generation import jobs  # noqa: E402
from video_ads.storage.approvals import ApprovalStore  # noqa: E402
from video_ads.storage.database import authenticate, init_db, seconds_locked  # noqa: E402
from video_ads.ui.analytics_tab import render_analytics_tab  # noqa: E402
from video_ads.ui.export_tab import render_export_tab  # noqa: E402
from video_ads.ui.generation_tab import apply_finished_job, render_generation_tab  # noqa: E402
from video_ads.ui.input_tab import render_input_tab  # noqa: E402
from video_ads.ui.jobs_tab import render_jobs_tab  # noqa: E402
from video_ads.ui.projects_tab import render_projects_tab  # noqa: E402
from video_ads.ui.qa_tab import render_qa_tab  # noqa: E402
from video_ads.ui.session import approval_fingerprint, audit, ensure_campaign, init_state  # noqa: E402
from video_ads.ui.theme import CSS, go  # noqa: E402

STEPS = {"product": "Product", "media": "Images & Videos", "ads": "Ads", "export": "Export"}
OTHER = {"projects": ("Projects", ":material/folder:"), "batch": ("Batch Jobs", ":material/schedule:"),
         "results": ("Results", ":material/bar_chart:")}
PAGES = {
    "product": render_input_tab, "media": render_generation_tab, "ads": render_qa_tab, "export": render_export_tab,
    "projects": render_projects_tab, "batch": render_jobs_tab, "results": render_analytics_tab,
}


def require_login() -> None:
    """Show the login form and stop the script until the user is authenticated."""
    if st.session_state.logged_in:
        return
    _, middle, _ = st.columns([1, 1.2, 1])
    with middle:
        st.title("Video Ads")
        st.html('<p class="lead">Vertical video ads from a product page, a photo, and a voice reference.</p>')
        with st.form("login"):
            username = st.text_input("Username", value=SETTINGS.admin_username)
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                client = getattr(st.context, "ip_address", None) or ""
                if authenticate(username, password, client):
                    st.session_state.logged_in = True
                    st.session_state.username = username
                    audit("login")
                    st.rerun()
                elif seconds_locked(username, client):
                    st.error(f"Too many failed attempts. Please wait {seconds_locked(username, client)} seconds.")
                else:
                    st.error("Incorrect username or password. Set the password using ADMIN_PASSWORD in .env.")
    st.stop()


def finished_steps() -> set[str]:
    state = st.session_state
    done = set()
    if state.package:
        done.add("product")
        if state.media.get("generated", {}).get("qa", {}).get("pass"):
            done.add("media")
        campaign = ensure_campaign()
        approvals = ApprovalStore(scope=campaign.id)
        if all(approvals.is_approved(a.id, approval_fingerprint(state, campaign.id, a.id)) for a in campaign.ads):
            done.add("ads")
        if state.export_zip:
            done.add("export")
    return done


def render_sidebar() -> None:
    state = st.session_state
    with st.sidebar:
        product = (state.product or {}).get("title") or "No product yet"
        st.html(f'<div class="brand">Video Ads</div><div class="sub">{html.escape(product)}</div>')

        def link(page: str, label: str, icon: str) -> None:
            st.button(label, key=f"nav_{page}", icon=icon, width="stretch", on_click=go, args=(page,),
                      type="primary" if state.page == page else "tertiary")

        done = finished_steps()
        for number, (page, label) in enumerate(STEPS.items(), 1):
            link(page, f"{number}. {label}",
                 ":material/check_circle:" if page in done else ":material/radio_button_unchecked:")
        st.divider()
        for page, (label, icon) in OTHER.items():
            link(page, label, icon)
        if jobs.get(state.username) and state.page != "media":
            st.info("Generation is running. Check progress in Step 2.")
        st.divider()
        st.caption(f"Signed in as **{state.username}**")
        if st.button("Sign out", icon=":material/logout:", type="tertiary"):
            audit("logout")
            for key in list(state.keys()):
                del state[key]
            st.rerun()


st.set_page_config(page_title="Video Ads", page_icon=":material/movie:", layout="wide")
st.html(CSS)
init_db()
init_state()
require_login()
apply_finished_job()  # also after a refresh, whichever page is open
render_sidebar()
PAGES[st.session_state.page]()
