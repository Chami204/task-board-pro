import json
from datetime import time
from threading import Lock

import gspread
import streamlit as st
from google.oauth2.service_account import Credentials
from gspread.utils import rowcol_to_a1

TASK_COLUMNS = ["name", "date", "start", "end", "hours", "technician", "assigned_by"]
EXTRA = ["project", "attachments"]
USER_COLUMNS = ["username", "password_hash", "technician", "role"]
UPDATE_COLUMNS = ["task_id", "date", "status", "notes", "username", "technician", "saved_at"]


@st.cache_resource
def connect():
    credentials = Credentials.from_service_account_info(
        dict(st.secrets["gcp_service_account"]),
        scopes=[
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive",
        ],
    )
    return gspread.authorize(credentials)


def task_sheet():
    workbook = connect().open("TaskBoard")
    try:
        return workbook.worksheet("Tasks")
    except gspread.WorksheetNotFound:
        first = workbook.sheet1
        if first.title.casefold() not in {"users", "task updates"}:
            return first
        raise ValueError("Could not find the Tasks tab. Name your task worksheet Tasks.") from None


def get_all():
    rows = task_sheet().get_all_values()
    headers = task_headers(rows)
    records = []
    for row in rows[1:]:
        if not any(row) or valid_task_headers(row):
            continue
        records.append({
            header: row[index] if index < len(row) else ""
            for index, header in enumerate(headers)
        })
    return records


@st.cache_resource
def users_setup_lock():
    return Lock()


def get_users():
    with users_setup_lock():
        workbook = connect().open("TaskBoard")
        try:
            worksheet = workbook.worksheet("Users")
        except gspread.WorksheetNotFound:
            worksheet = workbook.add_worksheet(title="Users", rows=100, cols=3)

        headers = worksheet.row_values(1)
        if not headers:
            if worksheet.get_all_values():
                raise ValueError("The Users tab has data below a blank header row.")
            write_headers(worksheet, 1, USER_COLUMNS)
            headers = USER_COLUMNS
        if not set(USER_COLUMNS[:3]).issubset(headers):
            raise ValueError("The Users tab is missing account headers.")
        if "role" not in headers:
            write_headers(worksheet, len(headers) + 1, ["role"])
            headers.append("role")

        accounts = {}
        for row in worksheet.get_all_records(numericise_ignore=["all"]):
            username = str(row["username"]).strip()
            if not username:
                continue
            if username in accounts:
                raise ValueError("Duplicate username in the Users tab.")
            accounts[username] = {
                "password_hash": str(row["password_hash"]).strip(),
                "technician": str(row["technician"]).strip(),
                "role": str(row["role"]).strip().lower(),
            }

        if not accounts:
            rows = []
            for username, settings in st.secrets.get("users", {}).items():
                password_hash = str(settings.get("password_hash", "")).strip()
                if not username.strip() or not password_hash.startswith("$argon2id$"):
                    continue
