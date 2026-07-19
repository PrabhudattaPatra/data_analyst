import requests
import streamlit as st
import streamlit.components.v1 as components

API_URL = "http://localhost:8000"


def error_detail(resp: requests.Response) -> str:
    """Best-effort error message whether the backend returned JSON or not."""
    try:
        return resp.json().get("detail", resp.text)
    except ValueError:
        return resp.text or f"HTTP {resp.status_code} (empty body)"

st.set_page_config(page_title="Sandbox Data Analyst", layout="wide")
st.title("📊 Sandbox Data Analyst")

if "session_id" not in st.session_state:
    st.session_state.session_id = None
if "messages" not in st.session_state:
    st.session_state.messages = []  # list of {"role", "content", "files": [urls]}

# ---------------------------------------------------------------
# Step 1: upload -- shown until a session exists
# ---------------------------------------------------------------
if st.session_state.session_id is None:
    st.subheader("Upload a dataset to get started")
    uploaded_file = st.file_uploader("CSV file", type=["csv"])

    if uploaded_file is not None:
        with st.spinner("Uploading to sandbox..."):
            files = {"file": (uploaded_file.name, uploaded_file.getvalue(), "text/csv")}
            try:
                resp = requests.post(f"{API_URL}/upload", files=files, timeout=120)
            except requests.RequestException as e:
                st.error(f"Could not reach backend: {e}")
                st.stop()

        if resp.status_code == 200:
            data = resp.json()
            st.session_state.session_id = data["session_id"]
            st.session_state.messages.append({"role": "assistant", "content": data["message"], "files": []})
            st.rerun()
        else:
            st.error(f"Upload failed: {error_detail(resp)}")

# ---------------------------------------------------------------
# Step 2: chat -- appears only after a dataset is uploaded
# ---------------------------------------------------------------
else:
    for msg in st.session_state.messages:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])
            files = msg.get("files", [])
            png_urls = [u for u in files if u.lower().endswith(".png")]
            html_urls = [u for u in files if u.lower().endswith(".html")]

            # charts: 2 per row, fixed width so they don't stretch to full page width
            for row_start in range(0, len(png_urls), 2):
                cols = st.columns(2)
                for col, url in zip(cols, png_urls[row_start : row_start + 2]):
                    fname = url.rsplit("/", 1)[-1]
                    try:
                        file_bytes = requests.get(f"{API_URL}{url}", timeout=30).content
                    except requests.RequestException as e:
                        col.caption(f"⚠️ couldn't fetch {fname}: {e}")
                        continue
                    with col:
                        st.image(file_bytes, caption=fname, width=420)
                        st.download_button(
                            label=f"⬇️ Download {fname}",
                            data=file_bytes,
                            file_name=fname,
                            key=url,
                        )

            # dashboards: full width, own row
            for url in html_urls:
                fname = url.rsplit("/", 1)[-1]
                try:
                    file_bytes = requests.get(f"{API_URL}{url}", timeout=30).content
                except requests.RequestException as e:
                    st.caption(f"⚠️ couldn't fetch {fname}: {e}")
                    continue
                components.html(file_bytes.decode("utf-8"), height=600, scrolling=True)
                st.download_button(
                    label=f"⬇️ Download {fname}",
                    data=file_bytes,
                    file_name=fname,
                    key=url,
                )

    prompt = st.chat_input("Ask a question about your data...")
    if prompt:
        st.session_state.messages.append({"role": "user", "content": prompt, "files": []})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.spinner("Analyzing... (dashboards can take a few minutes)"):
            try:
                resp = requests.post(
                    f"{API_URL}/chat",
                    json={"session_id": st.session_state.session_id, "message": prompt},
                    timeout=900,
                )
            except requests.exceptions.Timeout:
                st.error("Request timed out after 15 minutes. The agent may still be running in the "
                         "sandbox -- check the backend terminal, then try asking again.")
                st.stop()
            except requests.RequestException as e:
                st.error(f"Could not reach backend: {e}")
                st.stop()

        if resp.status_code == 200:
            data = resp.json()
            reply_content = data.get("reply") or "_(no response text was returned)_"
            st.session_state.messages.append(
                {"role": "assistant", "content": reply_content, "files": data.get("files", [])}
            )
            st.rerun()
        else:
            st.error(f"Error: {error_detail(resp)}")

    st.divider()
    if st.button("Start new session"):
        requests.post(f"{API_URL}/session/{st.session_state.session_id}/close")
        st.session_state.session_id = None
        st.session_state.messages = []
        st.rerun()