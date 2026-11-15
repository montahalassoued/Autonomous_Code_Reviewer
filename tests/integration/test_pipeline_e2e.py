import hashlib
import hmac
import json
import os
import time
import urllib.request
import uuid
from typing import Callable

import psycopg
from dotenv import load_dotenv

from app.jobs.factory import build_queue, build_review_status
from app.jobs.models import ReviewJob
from app.jobs.queue import JobQueue
from app.jobs.review_status import ReviewCost
from app.jobs.review_status import ReviewStatusStore
from app.worker import process_one


load_dotenv()

WEBHOOK_URL = os.environ.get("E2E_WEBHOOK_URL", "http://127.0.0.1:8000/webhook/github")
WEBHOOK_SECRET = os.environ.get("GITHUB_WEBHOOK_SECRET", "test-secret")
REPOSITORY = os.environ.get("E2E_REPOSITORY", "test-owner/test-repo")
DATABASE_URL = os.environ["DATABASE_URL"]
HEAD_SHA = uuid.uuid4().hex + uuid.uuid4().hex[:8]
DELIVERY_ID = f"e2e-{uuid.uuid4().hex}"


def signed_push_payload() -> bytes:
    payload = {
        "ref": "refs/heads/e2e",
        "before": "a" * 40,
        "after": HEAD_SHA,
        "repository": {"full_name": REPOSITORY},
        "deleted": False,
        "commits": [{"added": ["app/e2e.py"], "modified": [], "removed": []}],
    }
    return json.dumps(payload).encode()


def post_webhook(body: bytes) -> dict:
    signature = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
    request = urllib.request.Request(
        WEBHOOK_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": "push",
            "X-GitHub-Delivery": DELIVERY_ID,
            "X-Hub-Signature-256": f"sha256={signature}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 202
        return json.loads(response.read())


def wait_for_queued_message(queue: JobQueue) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        messages = queue.receive(max_messages=1, visibility_timeout_s=60)
        if messages:
            message = messages[0]
            assert message.job.head_sha == HEAD_SHA
            queue.delete(message)
            queue.enqueue(message.job)
            return
        time.sleep(1)
    raise AssertionError("webhook job did not reach the queue")


def fake_review(status_store: ReviewStatusStore) -> Callable[[ReviewJob], None]:
    def review(job: ReviewJob) -> None:
        status_store.mark_running(job.dedupe_key)
        status_store.mark_posted(job.dedupe_key, 1, [], cost=ReviewCost())

    return review


def test_webhook_queue_worker_and_postgres_lifecycle():
    response = post_webhook(signed_push_payload())
    assert response["status"] == "queued"

    queue = build_queue()
    status_store = build_review_status()
    try:
        wait_for_queued_message(queue)
        assert process_one(queue, fake_review(status_store), status_store=status_store)
    finally:
        status_store.close()

    with psycopg.connect(DATABASE_URL) as connection:
        row = connection.execute(
            "SELECT status FROM reviews JOIN repos ON repos.id = reviews.repo_id "
            "WHERE repos.full_name = %s AND head_sha = %s",
            (REPOSITORY, HEAD_SHA),
        ).fetchone()
    assert row == ("posted",)
