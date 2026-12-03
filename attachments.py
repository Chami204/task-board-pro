import re

import streamlit as st
from supabase import create_client

MAX_BYTES = 10 * 1024 * 1024


def storage_bucket():
    settings = st.secrets.get("attachments", {})
    if not all(settings.get(key) for key in ("supabase_url", "supabase_key", "bucket")):
        raise ValueError("Add your Supabase settings to Streamlit Secrets.")
    client = create_client(settings["supabase_url"], settings["supabase_key"])
    return client.storage.from_(settings["bucket"])


def safe_path_part(value):
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", str(value))
    return cleaned.strip(" .")[:150].rstrip(" .") or "unnamed"


def upload_files(files, technician, project, task_id):
    if sum(file.size for file in files) > MAX_BYTES:
        raise ValueError("Attachments must total 10 MB or less per task.")

    bucket = storage_bucket()
    technician_folder = safe_path_part(technician)
    project_folder = safe_path_part(project)
    uploaded = []

    try:
        for index, file in enumerate(files, start=1):
            filename = safe_path_part(file.name)
            path = f"{technician_folder}/{project_folder}/{task_id}-{index}-{filename}"
            bucket.upload(
                path=path,
                file=file.getvalue(),
                file_options={"content-type": "application/octet-stream"},
            )
            uploaded.append({"name": file.name, "path": path})
    except Exception:
        if uploaded:
            try:
                bucket.remove([item["path"] for item in uploaded])
            except Exception:
                pass
        raise

    return uploaded


def attachment_url(path):
    return storage_bucket().create_signed_url(path, 300)["signedURL"]
