"""Look of the interface: styles and the small building blocks the pages share."""
from __future__ import annotations

import html
import re

import streamlit as st

CSS = """<style>
.block-container {max-width: 1120px; padding-top: 2.5rem; padding-bottom: 4rem}
h1 {letter-spacing: -.02em; padding-bottom: .2rem !important}
.lead {opacity: .72; margin: 0 0 1rem; max-width: 62ch}
.brand {font-family: 'Bricolage Grotesque', sans-serif; font-size: 1.45rem; font-weight: 700; line-height: 1.2}
.sub {opacity: .68; font-size: .9rem; margin-bottom: .4rem}
[data-testid="stSidebar"] .stButton button {justify-content: flex-start; font-weight: 600}
[data-testid="stSidebar"] .stButton button > div {justify-content: flex-start}
.chip {display: inline-block; padding: .05rem .65rem; border-radius: 99px; font-size: .8rem; font-weight: 600;
       border: 1.5px solid currentColor}
.chip.ok {color: #1F9D6E} .chip.warn {color: #C07A0C} .chip.bad {color: #D24B4B} .chip.idle {color: #7D869C}
.timeline {display: flex; gap: 4px; margin: -.3rem 0 .5rem}
.timeline span {flex: 1; border-top: 3px solid #5B72E8; font-size: .74rem; padding-top: .15rem; opacity: .75}
.slot {aspect-ratio: 4 / 5; border: 1.5px dashed rgba(127, 137, 165, .6); border-radius: .5rem; display: flex;
       align-items: center; justify-content: center; text-align: center; font-size: .82rem; opacity: .75}
.script {font-size: 1.02rem; line-height: 1.55; max-width: 62ch; margin: .3rem 0 .6rem}
</style>"""

ANGLE_NAMES = {
    "problem-solution": "Problem and solution", "surprising discovery": "Surprising discovery", "time saved": "Time saved",
    "money/value": "Money and value", "skepticism to satisfaction": "From skepticism to satisfaction",
    "practical demonstration": "Practical demonstration", "social proof": "Social proof",
    "personal recommendation": "Personal recommendation",
}
_KINDS = {"HOOK": "Hook", "BODY": "Frame", "TTS": "Voice-over", "AD": "Ad"}
_ID = re.compile(r"\b(HOOK|BODY|TTS|AD)_0*(\d+)\b")
_STATES = (("se genereaza", "generating"), ("in coada", "queued"), ("esuat", "failed"),
           ("reincerc in", "retrying in"), ("limita de rata", "rate limit"))


def nice(text: str) -> str:
    """HOOK_01 -> Hook 1, also inside a longer message."""
    return _ID.sub(lambda m: f"{_KINDS[m[1]]} {m[2]}", str(text))


def nice_state(state: str) -> str:
    for plain, shown in _STATES:
        state = state.replace(plain, shown)
    return state


def angle_name(angle: str) -> str:
    return ANGLE_NAMES.get(angle, angle)


def header(title: str, lead: str) -> None:
    st.title(title)
    st.html(f'<p class="lead">{html.escape(lead)}</p>')


def chip(text: str, kind: str = "idle") -> None:
    st.html(f'<span class="chip {kind}">{html.escape(text)}</span>')


def timeline(parts: int, seconds: float) -> None:
    """The ad's running time, split between its clips."""
    step = seconds / parts
    number = lambda value: f"{value:.1f}".rstrip("0").rstrip(".").replace(".", ",")
    spans = "".join(f"<span>{number(i * step)}–{number((i + 1) * step)} s</span>" for i in range(parts))
    st.html(f'<div class="timeline">{spans}</div>')


def storyboard(item_ids: list[str], images: dict) -> None:
    """The clips of one ad side by side: the generated frame, or an empty slot named after its role."""
    columns = st.columns(len(item_ids))
    for column, item_id in zip(columns, item_ids):
        with column:
            if item_id in images:
                st.image(images[item_id]["data"], caption=nice(item_id))
            else:
                st.html(f'<div class="slot">{nice(item_id)}</div>')


def kept(widget, label: str, name: str, default="", **kwargs):
    """A widget whose value survives leaving the page and coming back."""
    form = st.session_state.form
    key = f"w_{name}"
    if key not in st.session_state:
        st.session_state[key] = form.get(name, default)
    form[name] = widget(label, key=key, **kwargs)
    return form[name]


def go(page: str) -> None:
    st.session_state.page = page


def next_step(page: str, label: str) -> None:
    st.button(label, key=f"next_{page}", type="primary", on_click=go, args=(page,))
