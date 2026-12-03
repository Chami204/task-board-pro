import streamlit as st
from pathlib import Path

from sheets import get_all

RING = Path(__file__).with_name("ring.wav")


@st.fragment(run_every="15s")
def notifications(technician):
    if not technician:
        return

    st.subheader("Notifications")
    sound = st.checkbox("Enable notification sound", key="notification_sound")
    if st.button("Test ring"):
        st.audio(RING, autoplay=True)
    try:
        tasks = [t for t in get_all() if t.get("technician") == technician]
    except Exception:
        st.caption("Could not check for assignments. The app will try again.")
        return

    by_id = {
        str(t.get("id") or t.get("task_id")): t
        for t in tasks
        if t.get("id") or t.get("task_id")
    }
    seen = st.session_state.setdefault("seen_assignments", set(by_id))
    unread = st.session_state.setdefault("unread_assignments", set())
    new = set(by_id) - seen
    unread.update(new)
    seen.update(by_id)
    unread.intersection_update(by_id)
    if new and sound:
        st.audio(RING, autoplay=True)

    if unread:
        st.info(f"{len(unread)} new assignment(s)")
        for task_id, task in reversed(list(by_id.items())):
            if task_id in unread:
                st.write(task["name"], task.get("project", ""), task["date"], task["start"])
        if st.button("Mark all as read"):
            unread.clear()
            st.rerun(scope="fragment")
    else:
        st.caption("No new assignments this session.")
    if tasks:
        with st.expander("Recent assignments"):
            for task in reversed(tasks[-5:]):
                st.write(task["name"], task.get("project", ""), task["date"], task["start"])
