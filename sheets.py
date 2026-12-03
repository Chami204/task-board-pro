import json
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
    return connect().open("TaskBoard").sheet1


def get_all():
    return task_sheet().get_all_records(numericise_ignore=["all"])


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
                account = {
                    "username": username.strip(),
                    "password_hash": password_hash,
                    "technician": str(settings.get("technician", "")).strip(),
                    "role": str(settings.get("role", "")).strip().lower(),
                }
                rows.append([account.get(header, "") for header in headers])
                accounts[account["username"]] = account
            if rows:
                worksheet.append_rows(rows, value_input_option="RAW")

        return accounts


def headers_for_write():
    sheet = task_sheet()
    headers = sheet.row_values(1)
    if not headers:
        if sheet.get_all_values():
            raise ValueError("This tab contains data below an empty first row. Restore the original headers.")
        headers = ["id", *TASK_COLUMNS, "color", *EXTRA]
        write_headers(sheet, 1, headers)
        return headers

    if (
        len(headers) < 9
        or "" in headers
        or len(set(headers)) != len(headers)
        or headers[0] not in {"id", "task_id"}
        or not set(TASK_COLUMNS).issubset(headers[:9])
        or set(EXTRA).intersection(headers[:9])
    ):
        raise ValueError("Check the existing task headers against SETUP.md.")

    missing = [column for column in EXTRA if column not in headers]
    if missing:
        write_headers(sheet, len(headers) + 1, missing)
    return headers + missing


def write_headers(sheet, start, values):
    end = start + len(values) - 1
    if end > sheet.col_count:
        sheet.add_cols(end - sheet.col_count)
    sheet.update(
        range_name=f"{rowcol_to_a1(1, start)}:{rowcol_to_a1(1, end)}",
        values=[values],
        value_input_option="RAW",
    )


def append(row, headers, project, attachments):
    color_column = next(
        header for header in headers[:9] if header not in TASK_COLUMNS and header != headers[0]
    )
    task_id, name, date, start, end, hours, technician, assigned_by, color = row
    values = {
        headers[0]: task_id,
        "name": name,
        "date": date,
        "start": start,
        "end": end,
        "hours": hours,
        "technician": technician,
        "assigned_by": assigned_by,
        color_column: color,
        "project": project,
        "attachments": json.dumps(attachments, ensure_ascii=False),
    }
    task_sheet().append_row([values.get(key, "") for key in headers], value_input_option="RAW")


def update_sheet(create=False):
    workbook = connect().open("TaskBoard")
    try:
        sheet = workbook.worksheet("Task Updates")
    except gspread.WorksheetNotFound:
        if not create:
            return None
        sheet = workbook.add_worksheet(title="Task Updates", rows=1000, cols=len(UPDATE_COLUMNS))
    if create:
        headers = sheet.row_values(1)
        if not headers and not sheet.get_all_values():
            write_headers(sheet, 1, UPDATE_COLUMNS)
        elif headers != UPDATE_COLUMNS:
            raise ValueError("Check the headers in Task Updates.")
    return sheet


def get_updates():
    sheet = update_sheet()
    return [] if sheet is None else sheet.get_all_records(numericise_ignore=["all"])


def append_update(record):
    update_sheet(create=True).append_row(
        [record[key] for key in UPDATE_COLUMNS], value_input_option="RAW"
    )
