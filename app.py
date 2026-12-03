import streamlit as st
import pandas as pd
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import uuid
from threading import Lock

from access import require_login
from attachments import attachment_url, upload_files
from notifications import notifications, publish_assignment
from sheets import get_all, append, headers_for_write, get_updates, append_update
from logic import check_conflict

st.set_page_config(layout="wide")

username, role, technician = require_login()
can_assign = role in {"manager", "engineer"}
today = datetime.now(ZoneInfo("Asia/Colombo")).date()
STATUSES = ["In progress", "Blocked", "Completed"]


@st.cache_resource
def assignment_lock():
    return Lock()


TECHS = ["Dinidu", "Buddhika", "Kosala"]

# ----------------------
# LOAD DATA
# ----------------------
def load():
    data = get_all()
    if not can_assign:
        data = [task for task in data if task.get("technician") == technician]
    frame = pd.DataFrame(data)
    for key in ("date", "technician"):
        if key not in frame:
            frame[key] = pd.Series(dtype=str)
    frame["hours"] = pd.to_numeric(frame.get("hours", pd.Series(dtype=float)), errors="coerce")
    return frame


try:
    df = load()
except ValueError as exc:
    st.error(str(exc))
    st.stop()

st.title("🛠 Technician Task Board (PRO VERSION)")
if st.session_state.pop("task_saved", False):
    st.success("Task added!")
if st.session_state.pop("update_saved", False):
    st.success("Daily update saved.")
if role == "technician":
    notifications(technician)
st.sidebar.button("Refresh dashboard")


# ----------------------
# SIDEBAR - VIEW SWITCH
# ----------------------
view = st.sidebar.radio(
    "View Mode",
    ["📊 Week View", "📅 Day View", "📋 Task Catalog", "Daily Updates"]
)


# ----------------------
# ADD TASK FORM
# ----------------------
if can_assign:
    st.sidebar.header("➕ Assign Task")

    with st.sidebar.form("assign_task", enter_to_submit=False):
        name = st.text_input("Task Name")
        tech = st.selectbox("Technician", TECHS)
        d = st.date_input("Date", today)
        start = st.time_input("Start")
        hours = st.number_input("Hours", 0.5, 12.0, step=0.5)
        st.caption(f"Assigned by {username}")
        project = st.text_input("Project Name", max_chars=150).strip()
        files = st.file_uploader("Attachments", accept_multiple_files=True)
        submitted = st.form_submit_button("Save Task")

    if submitted:
        start_s = start.strftime("%H:%M")
        end_dt = datetime.combine(d, start) + timedelta(hours=hours)
        end_s = end_dt.time().strftime("%H:%M")

        if not name.strip():
            st.sidebar.error("Enter a task name.")
        elif files and not project:
            st.sidebar.error("Enter a project name for these attachments.")
        else:
