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
