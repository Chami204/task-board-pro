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


df = load()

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

    name = st.sidebar.text_input("Task Name")
    tech = st.sidebar.selectbox("Technician", TECHS)
    d = st.sidebar.date_input("Date", today)
    start = st.sidebar.time_input("Start")
    hours = st.sidebar.number_input("Hours", 0.5, 12.0, step=0.5)
    st.sidebar.caption(f"Assigned by {username}")


    project = st.sidebar.text_input("Project Name", max_chars=150).strip()
    files = st.sidebar.file_uploader("Attachments", accept_multiple_files=True)

    if st.sidebar.button("Save Task"):
        start_s = start.strftime("%H:%M")
        end_dt = datetime.combine(d, start) + timedelta(hours=hours)
        end_s = end_dt.time().strftime("%H:%M")

        if not name.strip():
            st.sidebar.error("Enter a task name.")
        elif files and not project:
            st.sidebar.error("Enter a project name for these attachments.")
        else:
            with assignment_lock():
                try:
                    conflict, task = check_conflict(get_all(), tech, str(d), start_s, end_s)
                    if conflict:
                        st.sidebar.error(f"Conflict with: {task}")
                    else:
                        headers = headers_for_write()
                        task_id = str(uuid.uuid4())
                        attachments = upload_files(files, tech, project, task_id) if files else []
                        append(
                            [task_id, name, str(d), start_s, end_s, hours, tech, username, "#2D6FB0"],
                            headers, project, attachments,
                        )
                        publish_assignment(tech, task_id, name, project, str(d), start_s)
                        st.session_state.task_saved = True
                except ValueError as exc:
                    st.sidebar.error(str(exc))
                except Exception:
                    st.sidebar.error(
                        "Could not confirm the save. Check the Task Catalog before retrying."
                    )
            if st.session_state.get("task_saved"):
                st.rerun()


# ----------------------
# WEEK VIEW (like your HTML grid)
# ----------------------
def week_view():
    st.subheader("📊 Week Overview")

    week = [today + timedelta(days=i) for i in range(6)]

    cols = st.columns(7)
    cols[0].write("TECH")

    for i, d in enumerate(week):
        cols[i+1].write(d.strftime("%a %d"))

    for t in (TECHS if can_assign else [technician]):
        row = [t]

        for d in week:
            day_tasks = df[(df["technician"] == t) & (df["date"] == str(d))]

            load = day_tasks["hours"].sum() if not day_tasks.empty else 0

            row.append(f"{load}h")

        cols = st.columns(7)
        for i, cell in enumerate(row):
            cols[i].write(cell)


# ----------------------
# DAY VIEW (timeline style)
# ----------------------
def day_view():
    st.subheader("📅 Day Timeline")

    selected = st.date_input("Select Day", today)

    day_tasks = df[df["date"] == str(selected)]

    for tech in (TECHS if can_assign else [technician]):
        st.markdown(f"### {tech}")

        tasks = day_tasks[day_tasks["technician"] == tech]

        if tasks.empty:
            st.write("No tasks")
        else:
            for _, t in tasks.iterrows():
                st.write(
                    f"🟦 {t['name']} | {t['start']} - {t['end']} | {t['hours']}h"
                )


# ----------------------
# CATALOG VIEW
# ----------------------
def catalog_view():
    st.subheader("📋 Task List")

    st.dataframe(df.drop(columns=["attachments"], errors="ignore"))

    if "attachments" not in df:
        return
    for _, task in df.iterrows():
        try:
            attachments = json.loads(task["attachments"] or "[]")
        except (TypeError, ValueError):
            continue
        if attachments:
            with st.expander(f"{task['technician']} / {task.get('project', '')} / {task['name']}"):
                for attachment in attachments:
                    try:
                        if attachment.get("path"):
                            url = attachment_url(attachment["path"])
                        elif attachment.get("id"):
                            url = f"https://drive.google.com/open?id={attachment['id']}"
                        else:
                            continue
                        st.link_button(attachment["name"], url)
                    except Exception:
                        st.caption("Could not open this attachment. Reload and try again.")


def task_key(task):
    return str(task.get("id") or task.get("task_id") or "")


def daily_updates():
    st.subheader("Daily Updates")
    tasks = {
        task_key(task): task
        for task in df.to_dict("records")
        if task_key(task)
    }
    if not tasks:
        st.info("No assigned tasks to update yet.")
        return

    selected_id = st.selectbox(
        "Task",
        list(tasks),
        format_func=lambda key: (
            f"{tasks[key].get('name') or 'Untitled task'} · "
            f"{tasks[key].get('technician', '')} · {tasks[key].get('date', '')}"
        ),
    )

    if role == "technician":
        with st.form("daily_update"):
            update_date = st.date_input("Update date", today, max_value=today)
            status = st.selectbox("Status", STATUSES)
            notes = st.text_area("Progress notes", max_chars=2000)
            submitted = st.form_submit_button("Save daily update")
        if submitted:
            with assignment_lock():
                try:
                    owns_task = any(
                        task_key(task) == selected_id and task.get("technician") == technician
                        for task in get_all()
                    )
                    if not owns_task:
                        st.error("This task is no longer assigned to you.")
                    else:
                        append_update({
                            "task_id": selected_id,
                            "date": update_date.isoformat(),
                            "status": status,
                            "notes": notes.strip(),
                            "username": username,
                            "technician": technician,
                            "saved_at": datetime.now(timezone.utc).isoformat(),
                        })
                        st.session_state.update_saved = True
                except Exception:
                    st.error("Could not confirm the update. Check the history before retrying.")
            if st.session_state.get("update_saved"):
                st.rerun()

    try:
        history = [
            {key: row.get(key, "") for key in ("date", "status", "notes", "username")}
            for row in get_updates()
            if str(row.get("task_id")) == selected_id
        ]
    except Exception:
        st.error("Could not read the Task Updates worksheet.")
        return

    if history:
        st.caption(f"Latest update: {history[-1]['status']}")
        st.dataframe(list(reversed(history)), hide_index=True)
    else:
        st.caption("No daily updates yet.")


# ----------------------
# ROUTER
# ----------------------
if view == "📊 Week View":
    week_view()

elif view == "📅 Day View":
    day_view()

elif view == "📋 Task Catalog":
    catalog_view()

elif view == "Daily Updates":
    daily_updates()
