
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
