import base64
import hashlib
import os
from pathlib import Path

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from models.extraction import DraftTransaction, ExtractionResult
from models.validation import validation_message
from services.ai_parser import AIParser, MODEL, REASONING_EFFORT, extraction_error_message
from services.entry import resolve_drafts
from services.screenshots import prepare_image
from ui.common import context, preview, stage

clipboard = components.declare_component("local_screenshot_paste", path=str(Path(__file__).resolve().parents[1] / "ui" / "clipboard"))


def screenshot_inputs():
    version = st.session_state.get("ai_upload_version", 0)
    files = st.file_uploader("Upload screenshots · PNG, JPEG, WebP", type=["png", "jpg", "jpeg", "webp"], accept_multiple_files=True, key=f"ai_upload_{version}")
    pasted = clipboard(key=f"clipboard_{version}", default=[]) or []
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
        key = f"image_{version}_{i}_" + hashlib.sha256(data).hexdigest()[:12]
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


def edited_draft(frame, *, previous=None, confirmed=False):
    """Keep visible edits as the source for both validation and conversational fixes."""
    clean = []
    for row in frame.to_dict("records"):
        row = {k: None if v is None or (isinstance(v, str) and not v.strip()) else v
               for k, v in row.items() if k in DraftTransaction.model_fields}
        candidates = row.get("ticker_candidates")
        if isinstance(candidates, str):
            candidates = [s.strip() for s in candidates.split(",") if s.strip()]
        row["ticker_candidates"] = candidates or []
        for key in ("time_precision", "quantity_mode", "execution_status", "price_is_rounded"):
            if row.get(key) is None:
                row.pop(key, None)
        if confirmed:
            row["execution_status"] = "executed"
        clean.append(DraftTransaction.model_validate(row))
    return ExtractionResult(transactions=clean, questions=previous.questions if previous else [])


def validate_current_draft(draft, ctx, reinvest, estimate):
    txs, issues = resolve_drafts(draft, ctx["repo"].list_transactions(),
        st.session_state.get("ai_source", "natural_language"), st.session_state.get("ai_original", "").strip(),
        reinvest_dividends=reinvest,
        dividend_price_lookup=ctx["market"].dividend_reinvestment_price if reinvest and estimate else None)
    st.session_state.ai_issues = issues
    st.session_state.ai_validated_settings = (reinvest, estimate)
    st.session_state.pop("pending", None)
    if txs and not issues and not draft.questions:
        stage(txs, "Confirm extracted transactions", origin="ai")
    return txs, issues


def send_message(message, images, previous, ctx, reinvest, estimate):
    messages = st.session_state.setdefault("ai_messages", [])
    history = messages[st.session_state.get("ai_context_start", 0):]
    # Keep only reviewed, processed images, so text replies can refer back to them.
    known_images = st.session_state.get("ai_images", {}) if previous is not None else {}
    combined = {**known_images, **{hashlib.sha256(data).hexdigest(): data for data in images}}
    user_message = message.strip() or "Extract the transactions from these screenshots."
    messages.append({"role": "user", "content": user_message, "screenshots": len(images)})
    if len(combined) > 10 or sum(map(len, combined.values())) > 40 * 1024 * 1024:
        messages.append({"role": "assistant", "content": "Use at most 10 screenshots and 40 MB in one conversation. Start a new chat for another batch. Your current draft has been kept."})
        return
    try:
        with st.spinner("Updating your transaction draft…"):
            result = AIParser(api_key=os.getenv("OPENAI_API_KEY")).extract(user_message,
                [(data, "image/png") for data in combined.values()], previous=previous,
                history=history, settings={"reinvest_dividends": reinvest, "estimate_dividends": estimate})
        refs = []
        if combined:
            folder = Path("data/screenshots")
            folder.mkdir(parents=True, exist_ok=True)
            for digest, data in combined.items():
                path = folder / (digest + ".png")
                if not path.exists():
                    path.write_bytes(data)
                if digest not in known_images:
                    refs.append(str(path))
        st.session_state.ai_images = combined
        original = st.session_state.get("ai_original", "") if previous is not None else ""
        st.session_state.ai_original = "\n".join(filter(None, [original, user_message, *refs]))
        st.session_state.ai_source = "screenshot" if combined else "natural_language"
        st.session_state.ai_draft = result
        st.session_state.ai_version = st.session_state.get("ai_version", 0) + 1
        if images:
            st.session_state.ai_upload_version = st.session_state.get("ai_upload_version", 0) + 1
        changes = {}
        if result.reinvest_dividends is not None:
            reinvest = changes["ai_reinvest_dividends"] = result.reinvest_dividends
        if result.estimate_dividends is not None:
            estimate = changes["ai_estimate_dividends"] = result.estimate_dividends
        st.session_state.ai_requested_settings = changes
        txs, issues = validate_current_draft(result, ctx, reinvest, estimate)
        feedback = [result.reply.strip() or f"Updated the draft: {len(result.transactions)} transaction(s)."]
        feedback += ["\n".join(f"- {question}" for question in dict.fromkeys(result.questions + issues))]
        if txs and not issues and not result.questions:
            feedback.append("The updated batch is ready in the confirmation preview below. You can keep correcting it here before saving.")
        elif result.transactions:
            feedback.append("Reply here with the missing details or corrections, and I will update the draft.")
        messages.append({"role": "assistant", "content": "\n\n".join(filter(None, feedback))})
    except Exception as exc:
        # Preserve the conversation and draft without exposing SDK inputs or credentials.
        messages.append({"role": "assistant", "content": extraction_error_message(exc) + " No transactions were saved. Your previous draft is still available; reply here to retry."})


def render():
    ctx = context()
    for key, value in st.session_state.pop("ai_requested_settings", {}).items():
        st.session_state[key] = value
    st.session_state.setdefault("ai_reinvest_dividends", True)
    st.session_state.setdefault("ai_estimate_dividends", False)
    st.title("AI transaction entry")
    st.caption(f"Model: {MODEL} · Reasoning: {REASONING_EFFORT}")
    st.caption("Send screenshots, then reply below to clarify or correct anything. The chat input stays at the bottom as you scroll or change options.")
    st.info("When you send a message, only this batch's chat, current draft and reviewed screenshots are sent to OpenAI. Screenshots remain available for follow-up replies. Your database and portfolio history are never sent. Nothing is saved until you confirm the preview.")
    with st.expander("Import options", expanded=False):
        st.caption("Blank fees = 0; blank currency = USD. Fees reduce net profit or increase loss.")
        st.caption("For trades, quantity and gross total are enough to calculate the unit price. Gross total excludes fees.")
        reinvest = st.checkbox("Automatically reinvest dividends in the same stock", key="ai_reinvest_dividends",
            help="Adds fractional shares and their cost basis to the dividend record. Turn this off if your broker lists reinvestments as separate BUY rows, to avoid counting the shares twice.")
        estimate = st.checkbox("Estimate missing dividend reinvestment details using that day's closing price", key="ai_estimate_dividends",
            disabled=not reinvest, help="Estimates are labeled in the confirmation preview and saved notes; actual execution may differ.")
    if not os.getenv("OPENAI_API_KEY"):
        st.warning("No OpenAI API key configured. Add it to .env and reload the page to enable extraction. Manual entry is available in Transaction History.")
    with st.expander("Upload or paste screenshots", expanded=False):
        retained = len(st.session_state.get("ai_images", {}))
        if retained:
            st.caption(f"{retained} reviewed screenshot(s) are attached to this batch and available for follow-up replies. Add more below, or start a new chat for a different batch.")
        images, image_valid = screenshot_inputs()
        fingerprint = hashlib.sha256(b"".join(images)).hexdigest()
        consent = st.checkbox("I reviewed the cropped/redacted images and authorize sending them for extraction", key="ai_consent_" + fingerprint) if images else True
        send_images = st.button("Send screenshots", type="primary", disabled=not os.getenv("OPENAI_API_KEY") or not image_valid or not consent or not images)
    if st.button("New chat / start over"):
        for key in ("ai_draft", "ai_original", "ai_source", "ai_messages", "ai_images", "ai_issues", "ai_context_start", "ai_validated_settings", "pending"):
            st.session_state.pop(key, None)
        st.session_state.ai_upload_version = st.session_state.get("ai_upload_version", 0) + 1
        st.session_state.ai_version = st.session_state.get("ai_version", 0) + 1
        st.rerun()
    draft = st.session_state.get("ai_draft")
    messages = st.session_state.setdefault("ai_messages", [])
    if draft and not messages:
        messages.append({"role": "assistant", "content": "Your current draft is below. Reply here to correct it or answer any questions.\n\n" + "\n".join(f"- {q}" for q in draft.questions)})
    if not messages:
        with st.chat_message("assistant"):
            st.write("Upload screenshots or describe your transactions below. After my feedback, reply with corrections such as 'The second row is a sale' or 'All of these were executed in USD'.")
    for item in messages:
        with st.chat_message(item["role"]):
            st.markdown(item["content"])
            if item.get("screenshots"):
                st.caption(f"{item['screenshots']} reviewed screenshot(s)")
    current_draft = draft
    if draft and st.session_state.get("pending", {}).get("origin") != "ai":
        with st.expander("Current extraction draft · optional manual edits", expanded=True):
            st.caption("You can request every correction in the chat below. Manual table edits are optional. Blank fees default to 0 and blank currency to USD. Trade prices are calculated from gross total / quantity when missing. Execution status must be executed.")
            rows = []
            for d in draft.transactions:
                row = d.model_dump()
                row["ticker_candidates"] = ", ".join(row["ticker_candidates"])
                rows.append({k: "" if v is None else v for k, v in row.items()})
            if rows:
                edited = st.data_editor(pd.DataFrame(rows), hide_index=True, width="stretch", num_rows="dynamic", key=f"draft_{st.session_state.get('ai_version', 0)}")
                try:
                    current_draft = edited_draft(edited, previous=draft)
                except (ValueError, ArithmeticError) as exc:
                    st.error(validation_message(exc))
                if st.button("Validate draft and open confirmation preview"):
                    revised = current_draft.model_copy(update={"questions": []})
                    st.session_state.ai_draft = revised
                    txs, issues = validate_current_draft(revised, ctx, reinvest, estimate)
                    feedback = "\n".join(f"- {issue}" for issue in issues) if issues else ("Your draft is ready in the confirmation preview below." if txs else "There are no transactions to save.")
                    messages.append({"role": "assistant", "content": feedback + " Reply here if you want me to correct anything."})
                    st.rerun()
    if draft and st.session_state.get("ai_validated_settings", (reinvest, estimate)) != (reinvest, estimate):
        validate_current_draft(current_draft, ctx, reinvest, estimate)
    for issue in st.session_state.get("ai_issues", []):
        st.error(issue)
    preview_rows = preview()
    if preview_rows is not None:
        try:
            current_draft = edited_draft(pd.DataFrame(preview_rows), confirmed=True)
        except ValueError:
            pass  # The editable extraction remains available for conversational repair.
    # Top-level chat_input uses Streamlit's native bottom-pinned area. Keep it out
    # of expanders/containers so scrolling and widget reruns cannot move it inline.
    message = st.chat_input("Describe transactions, answer a question, or ask me to fix the draft…",
        key="ai_chat_input", disabled=not os.getenv("OPENAI_API_KEY") or not image_valid or not consent)
    if message or send_images:
        send_message(message or "", images, current_draft, ctx, reinvest, estimate)
        st.rerun()
