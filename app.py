from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
import streamlit as st
from gspread.exceptions import APIError, SpreadsheetNotFound

from sheets import get_users


def require_login():
    try:
        accounts = get_users()
    except SpreadsheetNotFound:
        st.error("Google Sheets could not find TaskBoard using the service account.")
        st.stop()
    except APIError as exc:
        status = getattr(exc.response, "status_code", "unknown")
        st.error(f"Google rejected the Users setup request (HTTP {status}).")
        st.stop()
    except ValueError as exc:
        known_messages = {
            "The Users tab has data below a blank header row.",
            "The Users tab is missing account headers.",
            "Duplicate username in the Users tab.",
        }
        if str(exc) in known_messages:
            st.error(str(exc))
        else:
            st.error("Users setup stopped with a ValueError. Check that Streamlit Secrets contains the complete Google private key.")
        st.stop()
    except Exception as exc:
        st.error(f"Users setup stopped with {type(exc).__name__}.")
        st.stop()
    if not accounts:
        st.error("The Users tab is ready. Add a staff account using the setup instructions, then reload.")
        st.stop()

    username = st.session_state.get("username")
    if username in accounts:
        account = accounts[username]
        if st.sidebar.button("Sign out"):
            st.session_state.clear()
            st.rerun()
        role = account["role"] or ("technician" if account["technician"] else "")
        if role not in {"manager", "engineer", "technician"}:
            st.error("Ask your administrator to set your role in the Users tab.")
            st.stop()
        if role == "technician" and not account["technician"]:
            st.error("Ask your administrator to set your technician name in the Users tab.")
            st.stop()
        return username, role, account["technician"]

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
