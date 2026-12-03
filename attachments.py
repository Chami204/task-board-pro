import base64
import json
import re
from mimetypes import guess_type
from urllib.parse import quote

import requests
import streamlit as st

MAX_BYTES = 10 * 1024 * 1024


class AttachmentUploadError(Exception):
    pass


def safe_error_detail(value, api_key):
    if not isinstance(value, str):
        return ""
    if api_key:
        value = value.replace(api_key, "[redacted]")
    value = re.sub(
        r"(?i)https?://\S+|(?:sb_secret_|sb_publishable_|eyJ)[A-Za-z0-9._-]+",
        "[redacted]",
        value,
    )
    return " ".join(value.split())[:240]


def check_upload_response(response, api_key=""):
    if 200 <= response.status_code < 300:
        return

    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    code = str(body.get("code", "")).casefold()
    legacy_status = str(body.get("statusCode", ""))
    message = f"{body.get('error', '')} {body.get('message', '')}".casefold()

    if code in {"invalidmimetype", "invalidcontenttype"} or "mime type" in message:
        reason = "The bucket does not allow this file type. Check its allowed MIME types."
    elif code in {"nosuchbucket", "bucketnotfound"} or "bucket not found" in message:
        reason = "The bucket was not found. Check the bucket name and project URL."
    elif code in {"accessdenied", "unauthorized", "invalidjwt"} or legacy_status in {"401", "403"} or any(
        text in message for text in ("row-level security", "access denied", "unauthorized", "invalid api key")
    ):
        reason = "Supabase denied access."
        detail = safe_error_detail(body.get("message"), api_key)
        if detail:
            reason = f"{reason} {detail}"
    elif code in {"entitytoolarge", "payloadtoolarge"} or "maximum allowed size" in message:
        reason = "The file exceeds the bucket upload limit."
    elif code in {"invalidkey", "invalidobjectname"} or "invalid key" in message:
        reason = "Supabase rejected the file path. Try a shorter file and project name."
    elif code in {"resourcealreadyexists", "keyalreadyexists"} or "already exists" in message:
        reason = "A file already exists at that storage path."
    else:
        reason = safe_error_detail(body.get("message"), api_key)
        if not reason:
            reason = safe_error_detail(body.get("error"), api_key)
        if not reason:
            reason = "Supabase did not return a readable error message."

        error_code = body.get("code") or response.headers.get("sb-error-code", "")
        if isinstance(error_code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", error_code):
            reason = f"{safe_error_detail(error_code, api_key)}. {reason}"

    request_id = response.headers.get("sb-request-id", "")
    if not re.fullmatch(r"[a-fA-F0-9-]{16,64}", request_id):
        request_id = ""
    reference = f" Request ID {request_id}." if request_id else ""
    raise AttachmentUploadError(
        f"Supabase upload failed (HTTP {response.status_code}). {reason}{reference}"
    )


def safe_path_part(value):
    cleaned = re.sub(r"[^A-Za-z0-9._ -]", "_", str(value))
    return cleaned.strip(" .")[:150].rstrip(" .") or "unnamed"


def is_legacy_service_role(key):
    try:
        _, encoded, signature = key.split(".")
        claims = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    except (ValueError, TypeError):
        return False
    return bool(signature) and isinstance(claims, dict) and claims.get("role") == "service_role"


def storage_settings():
    settings = st.secrets.get("attachments", {})
    url = str(settings.get("supabase_url", "")).strip().rstrip("/")
    key = str(settings.get("supabase_key", "")).strip()
    bucket = str(settings.get("bucket", "")).strip()

    if not url.startswith("https://") or not bucket:
        raise AttachmentUploadError("Set the Supabase project URL and bucket name in Streamlit Secrets.")
    if not (key.startswith("sb_secret_") or is_legacy_service_role(key)):
        raise AttachmentUploadError(
            "Set a Supabase secret key or the legacy service_role key in Streamlit Secrets."
        )

    headers = {"apikey": key, "Authorization": f"Bearer {key}"}
    return f"{url}/storage/v1", headers, quote(bucket, safe="")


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
            content_type = guess_type(filename)[0] or "application/octet-stream"
            response = requests.post(
                f"{object_url}/{quote(path, safe='/')}",
                headers=headers,
                files={"file": (filename, file.getvalue(), content_type)},
                timeout=30,
                allow_redirects=False,
            )
            check_upload_response(response, headers['apikey'])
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
