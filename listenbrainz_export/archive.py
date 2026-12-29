import json
import random
import re
import time
from collections.abc import Iterator
from datetime import datetime, timezone
from tempfile import TemporaryFile
from typing import Any
from zipfile import ZipFile

import requests

API = "https://api.listenbrainz.org/1/export/"
PENDING = ("waiting", "in_progress")


def _get(session: requests.Session, path: str, *, stream: bool = False) -> requests.Response:
    attempt = 0
    while True:
        delay = 5.0 * 2**attempt
        try:
            response = session.get(API + path, stream=stream, timeout=60)
        except (requests.ConnectionError, requests.Timeout):
            if attempt == 2:
                raise
        else:
            if response.ok:
                return response
            response.close()
            if response.status_code not in (429, 502, 503, 504) or attempt == 2:
                response.raise_for_status()
            delay = max(delay, float(response.headers.get("X-RateLimit-Reset-In", 0)))
        time.sleep(delay)
        attempt += 1


def _wait_for_export(
    session: requests.Session, bounds: dict[str, int], fresh: bool
) -> int:
    jobs = _get(session, "list").json()
    other_pending = False
    completed = None
    for job in jobs:
        if any(job.get(key) != bounds.get(key) for key in ("start_time", "end_time")):
            if job["status"] in PENDING:
                other_pending = True
            continue
        if job["status"] in PENDING:
            break
        if not fresh and job["status"] == "completed" and job["available_until"]:
            expiry = datetime.fromisoformat(job["available_until"].replace("Z", "+00:00"))
            if expiry > datetime.now(timezone.utc) and completed is None:
                completed = int(job["export_id"])
    else:
        if completed is not None:
            return completed
        if other_pending:
            raise ValueError("An export for another time range is pending. Try again later.")
        # Don't retry a POST on timeout: the next invocation will list jobs first.
        response = session.post(API, json=bounds or None, timeout=60)
        response.raise_for_status()
        job = response.json()

    export_id = int(job["export_id"])
    delay = 30
    polls = 0
    while job["status"] != "completed":
        if job["status"] not in PENDING:
            raise ValueError(f"Export {export_id} returned status {job['status']}")
        if polls >= 60:
            raise ValueError(f"Export {export_id} is still pending. Run again to resume.")
        time.sleep(random.uniform(delay, delay + 10))
        delay = min(110, delay * 2)
        job = _get(session, str(export_id)).json()
        polls += 1
    return export_id


def _listens(archive: ZipFile) -> Iterator[dict[str, Any]]:
    username = json.loads(archive.read("user.json"))["username"]
    # Months are not zero-padded. Buffer only one month to emit newest first.
    months = {}
    for name in archive.namelist():
        match = re.fullmatch(r"listens/(\d+)/(\d+)\.jsonl", name)
        if match:
            months[int(match[1]), int(match[2])] = name
    for month in sorted(months, reverse=True):
        with archive.open(months[month]) as file:
            listens = [json.loads(line) for line in file if line.strip()]
        listens.sort(key=lambda item: item["listened_at"], reverse=True)
        for listen in listens:
            listen["user_name"] = username
            yield listen


def request_archive(
    token: str,
    *,
    start_time: int | None = None,
    end_time: int | None = None,
    fresh: bool = False,
) -> Iterator[dict[str, Any]]:
    """Yield the token owner's listens from a matching history export."""
    bounds = {}
    if start_time is not None:
        bounds["start_time"] = start_time
    if end_time is not None:
        bounds["end_time"] = end_time
    if start_time is not None and end_time is not None and start_time > end_time:
        raise ValueError("start_time must not exceed end_time")

    with requests.Session() as session, TemporaryFile() as file:
        session.headers.update({
            "Authorization": f"Token {token}",
            "User-Agent": "listenbrainz_export (https://github.com/purarue/listenbrainz_export)",
        })
        export_id = _wait_for_export(session, bounds, fresh)
        with _get(session, f"{export_id}/download", stream=True) as response:
            if response.headers.get("Content-Type", "").split(";")[0] != "application/zip":
                raise ValueError("Expected a ListenBrainz ZIP archive")
            for chunk in response.iter_content(chunk_size=64 * 1024):
                file.write(chunk)
        with ZipFile(file) as archive:
            yield from _listens(archive)
