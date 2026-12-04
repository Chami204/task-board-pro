import streamlit as st
import pandas as pd
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import base64
import requests
import json
import uuid
from threading import Lock

from access import require_login
from attachments import AttachmentUploadError, upload_files
from notifications import notifications, publish_assignment
from sheets import get_all, append, headers_for_write, get_updates, append_update, get_users
from logic import check_conflict

st.set_page_config(page_title="R&D Alumex PLC", layout="centered", initial_sidebar_state="collapsed")

username, role, technician = require_login()
can_assign = role in {"manager", "engineer"}
today = datetime.now(ZoneInfo("Asia/Colombo")).date()
STATUSES = ["Pending", "Started", "Completed"]


@st.cache_resource
def assignment_lock():
    return Lock()


if can_assign:
    TECHS = sorted({
        account["technician"]
        for account in get_users().values()
        if account["technician"] and account["role"] in ("technician", "")
    }, key=str.casefold)
else:
    TECHS = [technician]
    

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

st.title(f"{role.title()} Dashboard")
st.caption(f"Signed in as {username}")
if st.session_state.pop("task_saved", False):
    st.success("Task added!")
    if warning := st.session_state.pop("assignment_comment_warning", ""):
        st.warning(warning)
if st.session_state.pop("update_saved", False):
    st.success("Your update and any attached files were saved successfully.")
views = ["Projects", "📅 Day View", "📊 Week View", "📋 Task Catalog"]
if can_assign:
    views.append("Assign Task")
view = st.radio("Dashboard view", views, horizontal=True, key=f"dashboard_{role}_{username}")


# ----------------------
# ADD TASK FORM
# ----------------------
def save_assignment(name, tech, scheduled_date, start, hours, project, files, comment):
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

        if comment.strip():
            record = {
                "task_id": task_id,
                "project": project,
                "date": today.isoformat(),
                "status": "Pending",
                "notes": comment.strip(),
                "username": username,
                "technician": tech,
                "saved_at": datetime.now(timezone.utc).isoformat(),
                "attachments": "[]",
            }
            try:
                append_update(record)
            except Exception:
                try:
                    found = any(
                        row.get("task_id") == task_id and row.get("saved_at") == record["saved_at"]
                        for row in get_updates()
                    )
                except Exception:
                    found = False
                if not found:
                    st.session_state.assignment_comment_warning = (
                        "The task was saved, but its comment could not be confirmed. "
                        "Open the task in Projects and check its history before posting the comment again."
                    )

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
        comment = st.text_area("Assignment comment (optional)", max_chars=2000)
        files = st.file_uploader("Attachments", accept_multiple_files=True)
        submitted = st.form_submit_button("Save Task")

    if submitted:
        save_assignment(name, tech, d, start, hours, project, files, comment)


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
            st.caption("Open Projects to download attachments.")


def drive_request(payload):
    config = st.secrets["drive_upload"]
    response = requests.post(config["web_app_url"], json={**payload, "secret": config["secret"]}, timeout=90)
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise ValueError(result.get("error", "Drive request failed."))
    return result


def show_files(record, tech, project, prefix, comment=False):
    try:
        items = json.loads(record.get("attachments") or "[]")
    except (TypeError, ValueError):
        items = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("id"):
            continue
        key = f"{prefix}-{index}-{item['id']}"
        name = item.get("name") or "Attachment"
        if st.button(f"Prepare download · {name}", key=key):
            try:
                result = drive_request({"action":"download", "technician": tech, "project": project,
                                        "commentFile": comment, "fileId": item["id"]})
                content = base64.b64decode(result["content"], validate=True)
                st.download_button(f"Download {name}", content, file_name=name,
                                   key=key + "-download", on_click="ignore")
            except Exception:
                st.error("Could not prepare the download. Check the Apps Script deployment and file location.")


def task_key(task):
    return str(task.get("id") or task.get("task_id") or "")


def daily_updates():
    st.subheader("Projects")
    records = [t for t in df.to_dict("records") if task_key(t)]
    if not records:
        st.info("No assigned projects yet.")
        return
    def project_name(t):
        return t.get("project") or f"Task {task_key(t)}"
    project = st.selectbox("Open project", sorted({project_name(t) for t in records}), index=0)
    if project is None:
        return
    tasks = {task_key(t): t for t in records if project_name(t) == project}
    try:
        updates = [u for u in get_updates() if str(u.get("task_id")) in tasks]
    except Exception:
        st.error("Could not read daily updates. Refresh the dashboard to retry.")
        return
    st.markdown("#### Project attachments")
    for key, task in tasks.items():
        show_files(task, task["technician"], project, "task-" + key)
    if can_assign:
        for index, entry in enumerate(updates):
            show_files(
                entry,
                entry["technician"],
                entry.get("project") or project,
                f"comment-{index}",
                comment=True,
            )
    selected_id = st.selectbox("Task", list(tasks), format_func=lambda k: (
        f"{tasks[k].get('name', '')} · {tasks[k].get('date', '')} · {tasks[k].get('technician', '')}"
    ))
    history = [u for u in updates if str(u.get("task_id")) == selected_id]
    if can_assign:
        st.subheader("Manager / Engineer Comment")
        with st.form(f"staff_comment_{selected_id}", enter_to_submit=False):
            comment = st.text_area("Manager or engineer comment", max_chars=2000)
            save_comment = st.form_submit_button("Post comment")

        if save_comment:
            if not comment.strip():
                st.warning("Enter a comment before saving.")
            else:
                try:
                    with assignment_lock():
                        # Read the latest status in case the technician just updated it.
                        current = [
                            row for row in get_updates()
                            if str(row.get("task_id")) == selected_id
                        ]
                        status = current[-1]["status"] if current else "Pending"

                        append_update({
                            "task_id": selected_id,
                            "project": project,
                            "date": today.isoformat(),
                            "status": status,
                            "notes": comment.strip(),
                            "username": username,
                            "technician": tasks[selected_id]["technician"],
                            "saved_at": datetime.now(timezone.utc).isoformat(),
                            "attachments": "[]",
                        })
                except Exception:
                    st.error("Could not confirm the save. Check the task history before retrying.")
                else:
                    st.session_state["staff_comment_saved"] = True
                    st.rerun()

        if st.session_state.pop("staff_comment_saved", False):
            st.success("Your comment was saved to Task Updates.")
    if role == "technician":
        with st.form(f"daily_update_{selected_id}", clear_on_submit=True, enter_to_submit=False):
            update_date = st.date_input("Update date", today, max_value=today)
            status = st.radio("Status", STATUSES, index=None, horizontal=True)
            notes = st.text_area("Technician comment", max_chars=2000)
            files = st.file_uploader("Attach photos or documents", accept_multiple_files=True)
            submitted = st.form_submit_button("Save daily update")
        if submitted and (status is None or sum(f.size for f in files) > 10 * 1024 * 1024):
            st.error("Select a status and keep attachments within 10 MB total.")
        elif submitted:
            with assignment_lock():
                try:
                    owns_task = any(
                        task_key(task) == selected_id and task.get("technician") == technician and project_name(task) == project
                        for task in get_all()
                    )
                    if not owns_task:
                        st.error("This task is no longer assigned to you.")
                    else:
                        response = drive_request({
                            "action": "comment", "technician": technician, "project": project,
                            "task_id": f"{selected_id}-{uuid.uuid4()}", "username": username,
                            "date": update_date.isoformat(), "status": status, "notes": notes.strip(),
                            "files": [{"name": f.name, "type": f.type or "application/octet-stream",
                                       "content": base64.b64encode(f.getvalue()).decode("ascii")} for f in files],
                        })
                        uploaded = response.get("attachments")
                        if (
                            not isinstance(uploaded, list)
                            or len(uploaded) != len(files)
                            or not all(isinstance(f, dict) and f.get("id") for f in uploaded)
                        ):
                            raise ValueError("Drive did not confirm every attachment.")
                            
                        append_update({
                            "attachments": json.dumps(response["attachments"]),
                            "project": project,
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

    if history:
        st.caption(f"Latest update: {history[-1]['status']}")
        for entry in reversed(history):
            with st.container(border=True):
                st.write(entry["status"])
                st.caption(f"{entry['date']} · Comment by {entry['username']}")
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

elif view == "Projects":
    daily_updates()


st.button("Refresh dashboard")
if role == "technician":
    notifications(technician)
