from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
import streamlit as st

from sheets import get_users


def require_login():
    try:
        accounts = get_users()
    except Exception:
        st.error("Could not set up the Users tab in TaskBoard. Check the spreadsheet name and confirm the service account can edit it.")
        st.stop()
    if not accounts:
        st.error("The Users tab is ready. Add a staff account using the setup instructions, then reload.")
        st.stop()

    username = st.session_state.get("username")
    if username in accounts:
        if st.sidebar.button("Sign out"):
            st.session_state.clear()
            st.rerun()
        return accounts[username].get("technician", "")

    st.title("Technician Task Board")
    with st.form("login", clear_on_submit=True):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign in")

    if submitted:
        account = accounts.get(username.strip())
        if account:
            try:
                PasswordHasher().verify(account.get("password_hash", ""), password)
            except (InvalidHashError, VerificationError):
                pass
            else:
                st.session_state.username = username.strip()
                st.rerun()
        st.error("Invalid username or password.")
    st.stop()
