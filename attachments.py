import re
from urllib.parse import quote

import requests
import streamlit as st

MAX_BYTES = 10 * 1024 * 1024


def safe_path_part(value):
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", str(value))
    return cleaned.strip(" .")[:150].rstrip(" .") or "unnamed"


def storage_settings():
    settings = st.secrets.get("attachments", {})
    url = str(settings.get("supabase_url", "")).strip().rstrip("/")
    key = str(settings.get("supabase_key", "")).strip()
    bucket = str(settings.get("bucket", "")).strip()

    if not url.startswith("https://") or not bucket or not key.startswith("sb_secret_"):
        raise ValueError(
            "Set the Supabase project URL, private bucket name and sb_secret_ key "
            "in Streamlit Secrets."
        )

    return f"{url}/storage/v1", {"apikey": key}, quote(bucket, safe="")


def upload_files(files, technician, project, task_id):
    if sum(file.size for file in files) > MAX_BYTES:
        raise ValueError("Attachments must total 10 MB or less per task.")

    base, headers, bucket = storage_settings()
    object_url = f"{base}/object/{bucket}"
    technician_folder = safe_path_part(technician)
    project_folder = safe_path_part(project)
    uploaded = []

    try:
        for index, file in enumerate(files, start=1):
            filename = safe_path_part(file.name)
            path = f"{technician_folder}/{project_folder}/{task_id}-{index}-{filename}"
            response = requests.post(
                f"{object_url}/{quote(path, safe='/')}",
                headers={**headers, "Content-Type": "application/octet-stream"},
                data=file.getvalue(),
                timeout=30,
                allow_redirects=False,
            )
            response.raise_for_status()
            if response.is_redirect:
                raise ValueError("The Supabase upload endpoint redirected unexpectedly.")
            uploaded.append({"name": file.name, "path": path})
    except Exception:
        if uploaded:
            try:
                requests.delete(
                    object_url,
                    headers=headers,
                    json={"prefixes": [item["path"] for item in uploaded]},
                    timeout=15,
                    allow_redirects=False,
                )
            except requests.RequestException:
                pass
        raise

    return uploaded


def attachment_url(path):
    base, headers, bucket = storage_settings()
    response = requests.post(
        f"{base}/object/sign/{bucket}/{quote(path, safe='/')}",
        headers=headers,
        json={"expiresIn": 300},
        timeout=15,
        allow_redirects=False,
    )
    response.raise_for_status()
    signed_path = response.json()["signedURL"]
    if signed_path.startswith("/object/sign/"):
        return f"{base}{signed_path}"
    if signed_path.startswith("/storage/v1/object/sign/"):
        return f"{base.removesuffix('/storage/v1')}{signed_path}"
    raise ValueError("Supabase returned an unexpected attachment link.")
