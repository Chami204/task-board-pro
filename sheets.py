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
UPDATE_COLUMNS = ["task_id", "date", "status", "notes", "username", "technician", "saved_at", "attachments", "project"]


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


def populated_cells(row):
    end = len(row)
    while end and row[end - 1] == "":
        end -= 1
    return row[:end]


def valid_task_headers(headers):
    headers = populated_cells(headers)
    return (
        len(headers) >= 9
        and all(headers)
        and len(set(headers)) == len(headers)
        and headers[0] in {"id", "task_id"}
        and set(TASK_COLUMNS).issubset(headers[:9])
        and not set(EXTRA).intersection(headers[:9])
    )


def has_task_layout(row):
    row = populated_cells(row)
    if len(row) < 7 or len(row) > 11 or not all(row[index] for index in (0, 2, 6)):
        return False
    try:
        time.fromisoformat(str(row[3]).zfill(5))
        time.fromisoformat(str(row[4]).zfill(5))
        return float(row[5]) > 0
    except (TypeError, ValueError):
        return False


def task_headers(rows):
    first = populated_cells(rows[0]) if rows else []
    if any(first):
        if not valid_task_headers(first):
            raise ValueError("Check the first row of the Tasks tab against SETUP.md.")
        return first

    populated = [row for row in rows[1:] if any(row)]
    if populated and valid_task_headers(populated[0]):
        return populated_cells(populated[0])
    if all(has_task_layout(row) for row in populated):
        return ["id", *TASK_COLUMNS, "color", *EXTRA]

    raise ValueError(
        "The Tasks tab has a blank first row and its existing columns could not "
        "be identified safely. See the expected header order in SETUP.md."
    )


def headers_for_write():
    sheet = task_sheet()
    rows = sheet.get_all_values()
    headers = task_headers(rows)
    missing = [column for column in EXTRA if column not in headers]
    if not rows or not any(rows[0]):
        write_headers(sheet, 1, headers + missing)
    elif missing:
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
    task_sheet().append_row(
        [values.get(key, "") for key in headers],
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS",
        table_range="A1",
    )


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
        elif headers == UPDATE_COLUMNS[:7]:
            write_headers(sheet, 8, UPDATE_COLUMNS[7:])
        elif headers != UPDATE_COLUMNS:
            raise ValueError("Check the headers in Task Updates.")
    return sheet


def get_updates():
    sheet = update_sheet()
    return [] if sheet is None else sheet.get_all_records(numericise_ignore=["all"])


def append_update(record):
    sheet = connect().open("TaskBoard").worksheet("Task Updates")
    headers = sheet.row_values(1)

    # Keep the existing columns and add any missing update fields.
    fields = [
        "task_id", "date", "status", "notes", "username",
        "technician", "saved_at", "attachments", "project",
    ]

    files = json.loads(record.get("attachments") or "[]")
    values = dict(record)

    for index, file in enumerate(files, start=1):
        if file.get("id"):
            column = f"attachment_{index}_link"
            fields.append(column)
            values[column] = f"https://drive.google.com/open?id={file['id']}"

    missing = [field for field in fields if field not in headers]
    if missing:
        write_headers(sheet, len(headers) + 1, missing)
        headers.extend(missing)

    sheet.append_row(
        [values.get(column, "") for column in headers],
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS",
        table_range="A1",
    )
