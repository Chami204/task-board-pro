import streamlit as st
import pandas as pd
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from html import escape
from pathlib import Path
import base64
import requests
import json
import uuid
from threading import Lock

from access import require_login
from attachments import AttachmentUploadError, upload_files
from notifications import notifications, publish_assignment
from sheets import get_all, append, headers_for_write, get_updates, append_update, get_users
from sheets import task_sheet, task_headers
from gspread.utils import rowcol_to_a1

st.set_page_config(page_title="Project Records", layout="centered", initial_sidebar_state="collapsed")

def brand_header():
    logo_path = Path(__file__).with_name("alumex-logo.png")
    if logo_path.is_file():
        encoded = base64.b64encode(logo_path.read_bytes()).decode("ascii")
        brand = f'<img alt="Alumex" src="data:image/png;base64,{encoded}">'
    else:
        brand = '<span class="ax-wordmark">Alumex PLC</span>'
    st.html("""
    <style>
    .ax-banner {display:flex;align-items:center;justify-content:space-between;gap:1rem;
      background:linear-gradient(115deg,#102f46 0%,#194d64 70%,#216276 100%);
      color:white;padding:clamp(1rem,3vw,1.7rem);border-radius:14px;
      border-bottom:4px solid #79c6ba;margin-bottom:1rem}
    .ax-banner img {display:block;max-width:min(43vw,172px);max-height:58px;
      object-fit:contain;background:white;padding:8px 12px;border-radius:6px}
    .ax-wordmark {font:700 clamp(1.2rem,4vw,1.8rem)/1.2 system-ui;color:white}
    .ax-unit {font:550 clamp(.78rem,2.6vw,1rem)/1.3 system-ui;color:#edfaf8;text-align:right}
    .tb-scroll {border:1px solid #8292a570;border-radius:10px}
    </style>
    """ + f'<header class="ax-banner">{brand}<span class="ax-unit">Research &amp; Development</span></header>')


brand_header()
username, role, technician = require_login()
can_assign = role in {"manager", "engineer"}
today = datetime.now(ZoneInfo("Asia/Colombo")).date()
WORK_START = 5 * 60
WORK_END = 23 * 60 + 55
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
st.caption(f"{username} · {today:%A, %d %B %Y}")
if st.session_state.pop("edit_saved", False):
    st.success("Task changes saved.")
if st.session_state.pop("task_saved", False):
    st.success("Task added!")
    if warning := st.session_state.pop("assignment_comment_warning", ""):
        st.warning(warning)
if st.session_state.pop("update_saved", False):
    st.success("Your update and any attached files were saved successfully.")
views = ["Projects", "📅 Day View", "📊 Week View", "📋 Task Catalog"]
if can_assign:
    views.extend(["Assign Task", "Edit my tasks"])
    views.remove("📅 Day View")
    views.insert(0, "📅 Day View")
view = st.radio("Dashboard view", views, horizontal=True, key=f"dashboard_{role}_{username}")


# ----------------------
# ADD TASK FORM
# ----------------------
def clock_minutes(value):
    for fmt in ("%H:%M", "%H:%M:%S", "%I:%M %p"):
        try:
            parsed = datetime.strptime(str(value).strip().upper(), fmt)
            return parsed.hour * 60 + parsed.minute
        except ValueError:
            continue
    return None


def day_bookings(records, person, day):
    slots, unknown = [], []
    previous = (day - timedelta(days=1)).isoformat()
    for row in records:
        if row.get("technician") != person or row.get("date") not in (day.isoformat(), previous):
            continue
        start, end = clock_minutes(row.get("start")), clock_minutes(row.get("end"))
        if start is None or end is None or start == end:
            if row["date"] == day.isoformat():
                unknown.append(row)
            continue
        if end < start:
            end += 1440
        if row["date"] == previous:
            start -= 1440
            end -= 1440
        left, right = max(WORK_START, start), min(WORK_END, end)
        if left < right:
            slots.append((left, right, row))
    return sorted(slots, key=lambda item: item[:2]), unknown


def free_windows(slots):
    cursor = WORK_START
    free = []
    for start, end, _ in slots:
        if cursor < start:
            free.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < WORK_END:
        free.append((cursor, WORK_END))
    return free


def check_slot(records, person, day, start, end):
    slots, unknown = day_bookings(records, person, day)
    if unknown:
        raise ValueError("A task has unreadable times for this technician and day. Check its schedule first.")
    for left, right, task in slots:
        if start < right and left < end:
            raise ValueError(f"Time conflict with {task.get('name') or 'an existing task'}.")


def notify_assignee(tech, task_id, name, project, date_text, start_text):
    publish_assignment(tech, task_id, name, project, date_text, start_text)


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
    if (start.hour * 60 + start.minute < WORK_START or end.date() != scheduled_date
            or end.hour * 60 + end.minute > WORK_END):
        st.error("Schedule the entire task between 5:00 AM and 11:55 PM on the selected day.")
        return
    end_text = end.strftime("%H:%M")

    stage = "reading and checking the existing tasks"
    with assignment_lock():
        try:
            try:
                check_slot(get_all(), tech, scheduled_date, clock_minutes(start_text), clock_minutes(end_text))
            except ValueError as exc:
                st.error(str(exc))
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

    notify_assignee(tech, task_id, name, project, date_text, start_text)
    st.session_state.task_saved = True
    st.rerun()


if can_assign and view == "Assign Task":
    st.header("➕ Assign Task")

    with st.form("assign_task", enter_to_submit=False):
        name = st.text_input("Task Name")
        tech = st.selectbox("Technician", TECHS)
        d = st.date_input("Date", today)
        start = st.time_input("Start", value=datetime.strptime("08:00", "%H:%M").time(), step=300)
        hours = st.number_input("Hours", 0.5, 12.0, step=0.5)
        st.caption(f"Assigned by {username}")
        project = st.text_input("Project Name", max_chars=150).strip()
        comment = st.text_area("Assignment comment (optional)", max_chars=2000)
        files = st.file_uploader("Attachments", accept_multiple_files=True)
        submitted = st.form_submit_button("Save Task")

    if submitted:
        save_assignment(name, tech, d, start, hours, project, files, comment)




def clock_label(minutes):
    hour, minute = divmod(minutes, 60)
    return f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def task_card(row):
    start, end = clock_minutes(row.get("start")), clock_minutes(row.get("end"))
    times = " – ".join(clock_label(m) for m in (start, end) if m is not None)
    labels = [times, str(row.get("technician") or ""), str(row.get("project") or "")]
    detail = " · ".join(escape(part) for part in labels if part)
    return (f'<div class="tb-event"><strong>{escape(str(row.get("name") or "Untitled task"))}</strong>'
            f'<br><small>{detail}</small></div>')


def schedule_table(headers, body, caption, width):
    headings = "".join(f'<th scope="col">{escape(h)}</th>' for h in headers)
    st.html(f"""
    <style>
    .tb-scroll {{overflow:auto; max-width:100%; max-height:65vh; max-height:65dvh; isolation:isolate;}}
    .tb-schedule {{border-collapse:separate;border-spacing:0;width:100%;font-size:.9rem;}}
    .tb-schedule th,.tb-schedule td {{padding:.5rem;border:1px solid #8292a570;vertical-align:top;text-align:left;}}
    .tb-schedule thead th {{position:sticky;top:0;z-index:2;background:#17455b;color:white;}}
    .tb-schedule thead th:first-child {{left:0;z-index:3;}}
    .tb-schedule tbody th[scope='row'] {{position:sticky;left:0;z-index:1;background:#17455b;color:white;white-space:nowrap;}}
    .tb-event {{border-inline-start:3px solid #319b92;padding:.2rem .4rem;margin-bottom:.4rem;overflow-wrap:anywhere;}}
    </style>
    <div class="tb-scroll" tabindex="0" role="region" aria-label="{escape(caption)}">
    <table class="tb-schedule" style="min-width:{int(width)}px">
    <thead><tr>{headings}</tr></thead><tbody>{body}</tbody></table></div>
    """)


def week_view():
    st.subheader("Weekly calendar")
    selected = st.date_input("Choose a date in the week", today)
    monday = selected - timedelta(days=selected.weekday())
    days = [monday + timedelta(days=i) for i in range(7)]
    st.caption(f"{days[0]:%d %b %Y} – {days[-1]:%d %b %Y} · Sri Lanka time")
    records = df.to_dict("records")
    people = list(dict.fromkeys([*TECHS, *(r["technician"] for r in records if r.get("date") in {d.isoformat() for d in days})]))
    body = []
    for person in people:
        cells = [f'<th scope="row">{escape(str(person))}</th>']
        for day in days:
            slots, unknown = day_bookings(records, person, day)
            free = free_windows(slots)
            minutes = sum(b - a for a, b in free)
            summary = "Check times" if unknown else f"{minutes // 60}h {minutes % 60:02d}m free"
            details = "".join(task_card(row) for _, _, row in slots)
            cells.append(f"<td><b>{summary}</b>{details}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    schedule_table(["Technician", *[day.strftime("%a %d %b") for day in days]],
                   "".join(body), "Weekly availability calendar", 1020)


def day_view():
    st.subheader("Daily availability")
    day = st.date_input("Choose day", today)
    st.caption("Scheduled availability · 5:00 AM – 11:55 PM · Sri Lanka time")
    records = df.to_dict("records")
    people = list(dict.fromkeys([*TECHS, *(r["technician"] for r in records if r.get("date") == day.isoformat())]))
    bookings = {person: day_bookings(records, person, day) for person in people}
    cuts = set(range(WORK_START, WORK_END, 60)) | {WORK_END}
    for slots, _ in bookings.values():
        for start, end, _ in slots:
            cuts.update([start, end])
    cuts = sorted(cuts)
    rows = []
    for left, right in zip(cuts, cuts[1:]):
        cells = [f'<th scope="row">{clock_label(left)} – {clock_label(right)}</th>']
        for slots, unknown in bookings.values():
            active = [task for start, end, task in slots if start <= left < end]
            if active:
                cells.append("<td><b>Booked</b>" + "".join(task_card(task) for task in active) + "</td>")
            elif unknown:
                cells.append("<td>Check times</td>")
            else:
                cells.append('<td style="background:#15803d19">Available</td>')
        rows.append("<tr>" + "".join(cells) + "</tr>")
    schedule_table(["Time", *people], "".join(rows), "Daily technician availability", 165 + 155 * len(people))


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
                result = drive_request({"action":"download", "technician": item.get("drive_technician", tech), "project": item.get("drive_project", project),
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


def edit_my_tasks():
    st.subheader("Edit my tasks")
    mine = {task_key(t): t for t in get_all() if task_key(t) and t.get("assigned_by") == username}
    if not mine:
        st.info("No tasks were created under your username.")
        return
    projects = {}
    for key, row in mine.items():
        project_name = (row.get("project") or "").strip()
        projects.setdefault(project_name, []).append((key, row))

    selected = st.selectbox(
        "Choose a project to edit",
        sorted(projects, key=str.casefold),
        index=None,
        format_func=lambda value: value or "(No project assigned)",
    )
    if selected is None:
        return
    assignments = projects[selected]
    for key, row in assignments:
        label = f"{row['name']} · {row['technician']} · {row['date']} · {row['start']}"
        with st.expander(label, expanded=len(assignments) == 1):
            edit_assignment(key, row)


def edit_assignment(key, row):
    state_key = f"edit_snapshot_{username}_{key}"
    if state_key not in st.session_state:
        st.session_state[state_key] = {"row": row}
    original = st.session_state[state_key]["row"]
    if st.button("Reload this assignment", key=f"reload_{key}"):
        del st.session_state[state_key]
        st.session_state[state_key + "_version"] = st.session_state.get(state_key + "_version", 0) + 1
        st.rerun()
    roster = list(dict.fromkeys([*TECHS, original["technician"]]))
    try:
        initial_date = datetime.fromisoformat(original["date"]).date()
        initial_start = clock_minutes(original["start"])
        initial_hours = float(original["hours"])
        if initial_start is None or not 0.5 <= initial_hours <= 12:
            raise ValueError()
    except (TypeError, ValueError):
        st.error("Check this task's date, start time, and duration in the Tasks sheet.")
        return
    with st.form(f"edit_task_{key}_{st.session_state.get(state_key + '_version', 0)}", enter_to_submit=False):
        name = st.text_input("Task name", original["name"]).strip()
        project = st.text_input("Project", original.get("project", "")).strip()
        person = st.selectbox("Technician", roster, index=roster.index(original["technician"]))
        day = st.date_input("Scheduled date", initial_date)
        start = st.time_input("Starts at", datetime.strptime(f"{initial_start//60}:{initial_start%60}", "%H:%M").time(), step=300)
        hours = st.number_input("Duration in hours", 0.5, 12.0, initial_hours, step=0.5)
        submitted = st.form_submit_button("Save changes")
    if not submitted:
        return
    left = start.hour * 60 + start.minute
    right = left + round(hours * 60)
    if not name or left < WORK_START or right > WORK_END:
        st.error("Enter a name and schedule the full task within working hours.")
        return
    try:
        with assignment_lock():
            account = get_users().get(username, {})
            if account.get("role") not in {"engineer", "manager"}:
                raise ValueError("Only managers and engineers can edit tasks.")
            sheet = task_sheet()
            rows = sheet.get_all_values()
            headers = task_headers(rows)
            indexed = [(i, dict(zip(headers, row))) for i, row in enumerate(rows[1:], 2) if any(row)]
            matches = [(i, t) for i, t in indexed if task_key(t) == key]
            if len(matches) != 1 or matches[0][1].get("assigned_by") != username:
                raise ValueError("This task is missing or belongs to another creator.")
            row_number, current = matches[0]
            if any(current.get(k, "") != original.get(k, "") for k in headers):
                raise ValueError("The task has changed. Reload the selected task before editing.")
            check_slot([t for _, t in indexed if task_key(t) != key], person, day, left, right)
            changes = dict(name=name, technician=person, date=day.isoformat(), start=start.strftime("%H:%M"),
                           end=f"{right//60:02d}:{right%60:02d}", hours=hours, project=project)
            if "project" not in headers and project:
                headers = headers_for_write()
            if (person, project) != (original["technician"], original.get("project", "")):
                files = json.loads(original.get("attachments") or "[]")
                for item in files:
                    item.setdefault("drive_technician", original["technician"])
                    item.setdefault("drive_project", original.get("project", ""))
                if files:
                    changes["attachments"] = json.dumps(files)
            edits = [{"range": rowcol_to_a1(row_number, headers.index(k)+1), "values": [[v]]}
                     for k, v in changes.items() if k in headers and str(current.get(k, "")) != str(v)]
            if edits:
                sheet.batch_update(edits, value_input_option="RAW")
    except ValueError as exc:
        st.error(str(exc))
        return
    except Exception:
        st.error("Could not confirm the edit. Reload the selected task before retrying.")
        return
    if person != original["technician"]:
        notify_assignee(person, key, name, project, day.isoformat(), start.strftime("%H:%M"))
    del st.session_state[state_key]
    st.session_state[state_key + "_version"] = st.session_state.get(state_key + "_version", 0) + 1
    st.session_state.edit_saved = True
    st.rerun()


# ----------------------
# ROUTER
# ----------------------
if view == "📊 Week View":
    week_view()

elif view == "📅 Day View":
    day_view()

elif view == "📋 Task Catalog":
    catalog_view()

elif view == "Edit my tasks" and can_assign:
    edit_my_tasks()

elif view == "Projects":
    daily_updates()


st.button("Refresh dashboard")
if role == "technician":
    notifications(technician)
