import streamlit as st
import pandas as pd
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import json
import uuid
from threading import Lock

from access import require_login
from attachments import AttachmentUploadError, upload_files
from notifications import notifications, publish_assignment
from sheets import get_all, append, headers_for_write, get_updates, append_update
from logic import check_conflict

st.set_page_config(page_title="Technician Task Board", layout="centered", initial_sidebar_state="collapsed")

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

st.title("Technician Task Board")
if st.session_state.pop("task_saved", False):
    st.success("Task added!")
if st.session_state.pop("update_saved", False):
    st.success("Daily update saved.")
if role == "technician":
    notifications(technician)
st.button("Refresh dashboard")


# ----------------------
# SIDEBAR - VIEW SWITCH
# ----------------------
view = st.selectbox(
    "View Mode",
    ["📅 Day View", "📊 Week View", "📋 Task Catalog", "Daily Updates"] + (["Assign Task"] if can_assign else [])
)


# ----------------------
# ADD TASK FORM
# ----------------------
def save_assignment(name, tech, scheduled_date, start, hours, project, files):
    name = name.strip()
    if not name:
        st.error("Enter a task name.")
        return
    if files and not project:
        st.error("Enter a project name for these attachments.")
        return

    date_text = scheduled_date.isoformat()
    start_text = start.strftime("%H:%M")
    end = datetime.combine(scheduled_date, start) + timedelta(hours=hours)
    end_text = end.strftime("%H:%M")

    stage = "reading and checking the existing tasks"
    with assignment_lock():
        try:
            conflict, task = check_conflict(get_all(), tech, date_text, start_text, end_text)
            if conflict:
                st.error(f"Conflict with: {task}")
                return

            stage = "checking or writing the Tasks headers"
            headers = headers_for_write()
            task_id = str(uuid.uuid4())
            attachments = []
            if files:
                stage = "uploading the attachment to Google Drive"
                attachments = upload_files(files, tech, project, task_id)

            stage = "adding the task row to Google Sheets"
            append(
                [task_id, name, date_text, start_text, end_text, hours, tech, username, "#2D6FB0"],
                headers,
                project,
                attachments,
            )
        except AttachmentUploadError as exc:
            st.error(str(exc))
            return
        except Exception as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            if status is None:
                status = getattr(exc, "status", None)
            detail = type(exc).__name__
            if str(status).isdigit() and 100 <= int(status) <= 599:
                detail += f", HTTP {status}"
            st.error(f"Save stopped while {stage} ({detail}).")
            if isinstance(exc, ValueError) and stage == "reading and checking the existing tasks":
                st.caption(
                    "Check the start and end times on existing tasks for this technician and date."
                )
            return

    publish_assignment(tech, task_id, name, project, date_text, start_text)
    st.session_state.task_saved = True
    st.rerun()


if can_assign and view == "Assign Task":
    st.header("➕ Assign Task")

    with st.form("assign_task", enter_to_submit=False):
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
        save_assignment(name, tech, d, start, hours, project, files)


# ----------------------
# WEEK VIEW (like your HTML grid)
# ----------------------
def week_view():
    st.subheader("📊 Week Overview")

    week = [today + timedelta(days=i) for i in range(6)]

    for day in week:
        with st.container(border=True):
            st.write(day.strftime("%A, %d %B"))
            scheduled = df[df["date"] == day.isoformat()]
            for person in (TECHS if can_assign else [technician]):
                hours = scheduled.loc[scheduled["technician"] == person, "hours"].sum()
                st.text(f"{person} · {hours:g} h")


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

    if df.empty:
        st.caption("No tasks to display.")
    for task in df.to_dict("records"):
        with st.expander(f"{task.get('name', 'Task')} · {task.get('date', '')}"):
            st.write("Technician", task.get("technician", ""))
            st.write("Project", task.get("project") or "—")
            st.write("Time", f"{task.get('start', '')} – {task.get('end', '')}")
            st.write("Hours", task.get("hours", ""))
            st.write("Assigned by", task.get("assigned_by", ""))
            try:
                files = json.loads(task.get("attachments") or "[]")
            except (ValueError, TypeError):
                files = []
            for item in files:
                if item.get("id"):
                    st.link_button(item["name"], f"https://drive.google.com/open?id={item['id']}")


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
        with st.form("daily_update", enter_to_submit=False):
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
        for entry in reversed(history):
            with st.container(border=True):
                st.write(entry["status"])
                st.caption(f"{entry['date']} · {entry['username']}")
                if entry["notes"]:
                    st.text(entry["notes"])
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
