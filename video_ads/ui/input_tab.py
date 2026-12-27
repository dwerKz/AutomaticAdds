"""Step 1: the product, the two files and the plan of every ad."""
from __future__ import annotations

import html

import streamlit as st

from video_ads.config import SETTINGS
from video_ads.content.generator import generate_package, regenerate_item, retired_model_warning
from video_ads.content.rules import validate_package
from video_ads.domain.campaign import make_campaign
from video_ads.files import safe_filename, sha256_bytes
from video_ads.sources import product_page
from video_ads.storage.database import load_draft
from video_ads.ui.session import (
    apply_snapshot,
    audit,
    autosave,
    ensure_campaign,
    flash,
    reset_generated_outputs,
    show_flash,
)
from video_ads.ui.theme import angle_name, header, kept, next_step, nice, storyboard, timeline


ITEM_KEYS = {"hook": "hooks", "body": "body_pool", "tts": "tts_scripts"}


def regenerate(kind: str, index: int) -> None:
    """Button callback: replace one item, keep its id, re-validate, and invalidate stale media."""
    package = st.session_state.package
    st.session_state.regen_counter += 1
    n = len(package["hooks"])
    try:
        new_item = regenerate_item(st.session_state.product or {}, kind, index, n, trends=st.session_state.trends,
                                   variant=st.session_state.regen_counter, current_package=package)
        package[ITEM_KEYS[kind]][index] = new_item
        validate_package(package, n)
    except Exception as e:  # keep the previous item and tell the user why
        flash("error", f"Regeneration failed: {e}")
        return
    st.session_state.campaign = None
    media = st.session_state.media
    if media.get("generated") or media.get("preview") or st.session_state.final_videos:
        reset_generated_outputs()
        flash("warning", "The item was changed. The generated media is now out of date, so run Step 2 again.")
    autosave()
    audit("regenerate_item", kind=kind, index=index)


def _apply_upload(key: str, upload) -> None:
    """A newly chosen file replaces the current one at once (no extra button, no silently stale photo)."""
    if not upload:
        st.session_state.applied_uploads.pop(key, None)  # choosing the same file again applies it again
        return
    digest = sha256_bytes(upload.getvalue())
    if st.session_state.applied_uploads.get(key) == digest:
        return  # the widget still holds an earlier choice, e.g. after reopening a project
    st.session_state.applied_uploads[key] = digest
    current = st.session_state.media.get(key)
    if current and sha256_bytes(current["data"]) == digest:
        return
    st.session_state.media[key] = {"name": safe_filename(upload.name), "data": upload.getvalue()}
    if current and st.session_state.package:
        reset_generated_outputs()
        autosave()
        st.info("File replaced. Media generated from the previous file has been removed.")


def _read_product(url: str, name: str, description: str) -> dict:
    try:
        product = product_page.fetch_product(url)
    except Exception as e:
        if not name:
            raise ValueError(f"Nu s-a putut citi pagina ({e}). Introdu numele produsului (și ideal descrierea acestuia).") from None
        product = {"url": url, "title": "", "description": ""}
        st.warning(f"Could not read the page; using the information you entered. {e}")
    product["title"] = name or product.get("title", "")
    product["description"] = description or product.get("description", "")
    if not product["title"]:
        raise ValueError("The page has no title. Enter the product name.")
    return product


def _attached(key: str, upload) -> None:
    item = st.session_state.media.get(key)
    if not item:
        return
    if key == "product_image":
        st.image(item["data"], width=140)
    if not upload:  # the uploader already shows the name of a fresh upload
        st.caption(f"Attached: {item['name']}")


def _generate(url: str, name: str, description: str, count: int, niche: str, trends_text: str) -> None:
    media = st.session_state.media
    if not url or not media.get("product_image") or not media.get("voice_reference"):
        st.error("The product page URL, product photo, and voice reference are required.")
        return
    try:
        with st.spinner("Reading product page..."):
            product = _read_product(url, name.strip(), description.strip())
        trends = [x.strip() for x in trends_text.splitlines() if x.strip()] or ([niche] if niche else [])
        with st.spinner("Writing the ad plan..."):
            package = generate_package(product, trends, count)
            validate_package(package, count)
    except Exception as e:
        st.error(f"Could not generate the package: {e}")
        audit("generate_package_error", error=str(e))
        return
    st.session_state.product = product
    st.session_state.package = package
    st.session_state.trends = trends
    reset_generated_outputs()  # nothing generated before belongs to this new package
    st.session_state.campaign = make_campaign(package, product, st.session_state.remix)
    st.session_state.campaign_remix = st.session_state.remix
    autosave()
    audit("generate_package", source=package.get("source"))
    flash("success", f"Done: {count} ads planned.")
    st.rerun()  # the sidebar shows the product and the finished step


def _render_plan(package: dict) -> None:
    campaign = ensure_campaign()
    preview = st.session_state.media.get("preview") or {}
    st.subheader("Ad plan")
    st.caption("AI-generated copy." if package.get("source") == "openai" else "Template-based copy (without OpenAI).")
    for warning in package.get("warnings", []):
        st.warning(warning)
    positions = {s["id"]: i for i, s in enumerate(package["tts_scripts"])}
    scripts = {s["id"]: s for s in package["tts_scripts"]}
    for number, ad in enumerate(campaign.ads, 1):
        with st.container(border=True):
            frames, words = st.columns([2, 3], gap="large")
            clips = [ad.hook_id, *ad.body_ids]
            with frames:
                storyboard(clips, preview.get("images", {}))
                timeline(len(clips), len(clips) * SETTINGS.duration / SETTINGS.speed)
            with words:
                st.markdown(f"**Ad {number}**: {angle_name(ad.angle)}")
                st.html(f'<div class="script">{html.escape(scripts[ad.tts_id]["script"])}</div>')
                st.button("Alternative copy", key=f"t{positions[ad.tts_id]}", icon=":material/refresh:",
                          on_click=regenerate, args=("tts", positions[ad.tts_id]))
    with st.expander("Image and video prompts (in English)"):
        for kind, key, label, prefix in (("hook", "hooks", "Alternative hook", "h"), ("body", "body_pool", "Alternative frame", "b")):
            for i, item in enumerate(package[key]):
                st.markdown(f"**{nice(item['id'])}**")
                st.code(item["image_prompt"], language=None, wrap_lines=True)
                st.code(item["video_prompt"], language=None, wrap_lines=True)
                st.button(label, key=f"{prefix}{i}", on_click=regenerate, args=(kind, i))
        st.markdown("**What the model should avoid**")
        st.code(package["negative_prompt"], language=None, wrap_lines=True)
    next_step("media", "Continue to Images & Videos")


def render_input_tab() -> None:
    header("Product", "Start with the product page, a white-background product photo, and a voice reference.")
    show_flash()
    model_problem = retired_model_warning(SETTINGS.openai_model) if SETTINGS.openai_api_key else ""
    if model_problem:
        st.error(model_problem)
    if not st.session_state.package:
        draft = load_draft(st.session_state.username)
        if draft:
            st.button("Resume last session", icon=":material/history:", on_click=apply_snapshot, args=(draft,))

    text, files = st.columns([3, 2], gap="large")
    with text:
        url = kept(st.text_input, "Product page URL", "url", placeholder="https://")
        name = kept(st.text_input, "Product name", "name", placeholder="Leave blank to use the name from the page")
        description = kept(st.text_area, "Description", "description", placeholder="Optional")
        count_column, _ = st.columns([1, 2])
        with count_column:
            count = kept(st.number_input, "Number of ads", "count", default=4, min_value=1, max_value=20)
    with files:
        image = st.file_uploader("Product photo (JPG, white background)", type=["jpg", "jpeg"])
        _apply_upload("product_image", image)
        _attached("product_image", image)
        voice = st.file_uploader("Voice-over reference", type=["mp3", "wav", "m4a", "ogg"])
        _apply_upload("voice_reference", voice)
        _attached("voice_reference", voice)
    with st.expander("Audience & Trends"):
        niche = kept(st.text_input, "Niche", "niche")
        trends_text = kept(st.text_area, "Trends or context (one per line)", "trends")
    package = st.session_state.package
    if st.button("Generate package", key="make_package", type="secondary" if package else "primary"):
        _generate(url, name, description, int(count), niche, trends_text)
    if st.session_state.package:
        _render_plan(st.session_state.package)
