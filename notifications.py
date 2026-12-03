from collections import defaultdict, deque
from pathlib import Path
from threading import Lock

import streamlit as st

RING = Path(__file__).with_name("ring.wav")


@st.cache_resource
def notification_store():
    return Lock(), defaultdict(lambda: deque(maxlen=50))


def publish_assignment(technician, task_id, name, project, date, start):
    lock, events = notification_store()
    with lock:
        events[technician].append({
            "id": task_id,
            "name": name.strip() or "Untitled task",
            "project": project,
            "date": date,
            "start": start,
        })


@st.fragment(run_every="5s")
def notifications(technician):
    st.subheader("Notifications")
    sound = st.checkbox("Enable notification sound", key="notification_sound")
    test_ring = st.button("Test ring")

    lock, events = notification_store()
    with lock:
        recent = list(events.get(technician, ()))

    current_ids = {task["id"] for task in recent}
    seen_ids = st.session_state.get("notification_seen_ids", set())
    new_ids = current_ids - seen_ids
    unread = st.session_state.setdefault("notification_unread_ids", set())
    unread.update(new_ids)
    unread.intersection_update(current_ids)
    st.session_state.notification_seen_ids = current_ids

    if test_ring or (sound and new_ids):
        st.audio(RING, autoplay=True)

    if not unread:
        st.caption("No new assignments.")
        return

    st.info(f"{len(unread)} new assignment(s)")
    for task in reversed(recent):
        if task["id"] in unread:
            st.text(task["name"])
            st.caption(" · ".join(
                detail for detail in (task["project"], task["date"], task["start"]) if detail
            ))

    if st.button("Mark all as read"):
        unread.clear()
        st.rerun(scope="fragment")
