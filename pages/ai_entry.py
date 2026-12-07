import base64
import hashlib
import os
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from models.extraction import DraftTransaction, ExtractionResult
from services.ai_parser import AIParser
from services.entry import resolve_drafts
from services.screenshots import prepare_image
from ui.common import context, preview, stage

clipboard = components.declare_component("local_screenshot_paste", path=str(Path(__file__).resolve().parents[1] / "ui" / "clipboard"))


def screenshot_inputs():
    files = st.file_uploader("Upload screenshots · PNG, JPEG, WebP", type=["png", "jpg", "jpeg", "webp"], accept_multiple_files=True)
    pasted = clipboard(key="clipboard", default=[]) or []
    inputs = [(f.name, f.getvalue()) for f in files]
    for entry in pasted:
        try:
            inputs.append((entry["name"], base64.b64decode(entry["data_url"].split(",", 1)[1], validate=True)))
        except (ValueError, KeyError):
            st.error("A pasted image could not be decoded")
    if len(inputs) > 10:
        st.error("Use at most 10 screenshots in a submission")
        return [], False
    processed, valid = [], True
    for i, (name, data) in enumerate(inputs):
        key = str(i) + hashlib.sha256(data).hexdigest()[:12]
        with st.expander(f"Crop / redact screenshot {i + 1} · {name}", expanded=True):
            try:
                _, size = prepare_image(data)
                st.caption(f"Original: {size[0]} × {size[1]} pixels. Coordinates start at the top-left. Redaction coordinates refer to the cropped image.")
                cols = st.columns(4)
                left = cols[0].number_input("Left", 0, size[0] - 1, 0, key=key+"l")
                top = cols[1].number_input("Top", 0, size[1] - 1, 0, key=key+"t")
                right = cols[2].number_input("Right", 1, size[0], size[0], key=key+"r")
                bottom = cols[3].number_input("Bottom", 1, size[1], size[1], key=key+"b")
                text = st.text_input("Blackout rectangles: x,y,width,height; x,y,width,height", key=key+"redact")
                rectangles = [tuple(int(n.strip()) for n in part.split(",")) for part in text.split(";") if part.strip()]
                if any(len(rect) != 4 for rect in rectangles):
                    raise ValueError("Each rectangle needs four integer coordinates")
                image, _ = prepare_image(data, (left, top, right, bottom), rectangles)
                st.image(image, caption="Only this processed image will be transmitted", width="content")
                processed.append(image)
            except Exception as exc:
                st.error(f"Image preparation failed: {exc}")
                valid = False
    if sum(len(image) for image in processed) > 40 * 1024 * 1024:
        st.error("Prepared screenshots exceed 40 MB in total; crop them further or submit fewer images")
        valid = False
    return processed, valid


def render():
    ctx = context()
    st.title("AI transaction entry")
    st.caption("English or Hebrew · Natural language and Blink screenshots · Review every fact before saving")
    st.info("Only your message, prior extraction draft and the prepared screenshots are sent to OpenAI when you press Extract. Your database and portfolio history are never sent. Screenshots are untrusted source data. Pending, cancelled and rejected orders are excluded.")
    if not os.getenv("OPENAI_API_KEY"):
        st.warning("No OpenAI API key configured. Add it to .env and restart to enable extraction. Manual entry is available in Transaction History.")
    message = st.text_area("Describe transactions or answer the clarification questions", placeholder="On December 3, 2026, I bought 10 shares of MSFT at $480 through Blink. Fees were $0.")
    with st.expander("Upload or paste screenshots", expanded=False):
        images, image_valid = screenshot_inputs()
    consent = st.checkbox("I reviewed the cropped/redacted images and authorize sending them for extraction") if images else True
    old_draft = st.session_state.get("ai_draft")
    if old_draft:
        for question in old_draft.questions:
            st.warning(question)
    if st.button("Extract / send clarification", type="primary", disabled=not os.getenv("OPENAI_API_KEY") or not image_valid or not consent or not (message.strip() or images)):
        try:
            with st.spinner("Extracting transaction facts…"):
                result = AIParser(api_key=os.getenv("OPENAI_API_KEY")).extract(message, [(image, "image/png") for image in images], previous=old_draft)
            refs = []
            folder = Path("data/screenshots")
            if images:
                folder.mkdir(parents=True, exist_ok=True)
            for image in images:
                path = folder / (hashlib.sha256(image).hexdigest() + ".png")
                path.write_bytes(image)
                refs.append(str(path))
            original = st.session_state.get("ai_original", "") if old_draft else ""
            st.session_state.ai_original = original + "\n" + message + "\n" + "\n".join(refs)
            st.session_state.ai_source = "screenshot" if images or (old_draft and st.session_state.get("ai_source") == "screenshot") else "natural_language"
            st.session_state.ai_draft = result
            st.session_state.pop("pending", None)
            st.session_state.ai_version = st.session_state.get("ai_version", 0) + 1
            st.rerun()
        except Exception:
            # Do not print SDK exceptions: transport messages may contain sensitive input.
            st.error("Extraction failed or was refused. Check your API configuration, model access and connection, then retry. No transactions were saved.")
    draft = st.session_state.get("ai_draft")
    if draft:
        st.subheader("Extraction draft and clarification")
        st.caption("Fill missing facts here or send a clarification above. Empty fees require confirmation of an actual amount (enter 0 if there were none). Execution status must be executed. For date-only entries, same-day order may need correction in the preview. Remove irrelevant rows with the table row menu.")
        rows = []
        for d in draft.transactions:
            row = d.model_dump()
            row["ticker_candidates"] = ", ".join(row["ticker_candidates"])
            rows.append({k: "" if v is None else v for k, v in row.items()})
        if rows:
            edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch", num_rows="dynamic", key=f"draft_{st.session_state.get('ai_version', 0)}")
            if st.button("Validate draft and open confirmation preview"):
                try:
                    clean = []
                    for row in edited.to_dict("records"):
                        row = {k: None if v is None or (isinstance(v, str) and not v.strip()) else v for k, v in row.items()}
                        row["ticker_candidates"] = [s.strip() for s in (row["ticker_candidates"] or "").split(",") if s.strip()]
                        clean.append(DraftTransaction.model_validate(row))
                    revised = ExtractionResult(transactions=clean, questions=[])
                    st.session_state.ai_draft = revised
                    txs, issues = resolve_drafts(revised, ctx["repo"].list_transactions(),
                        st.session_state.ai_source, st.session_state.ai_original.strip())
                    for issue in issues:
                        st.error(issue)
                    if txs and not issues:
                        stage(txs, "Confirm extracted transactions")
                        st.rerun()
                    elif not txs and not issues:
                        st.info("There are no executed transactions to save.")
                except (ValueError, ArithmeticError) as exc:
                    st.error(str(exc))
        if st.button("Cancel extraction / start over"):
            for key in ("ai_draft", "ai_original", "ai_source", "pending"):
                st.session_state.pop(key, None)
            st.rerun()
    preview()
