"""
Bulk ingest script — edit the TURNS list below and run:

    uv run python scripts/ingest_turns.py

Sends each turn to the PersisTag API and prints each job response.
The test user is created automatically on first ingest (the API upserts users
by external_id), but this script also calls GET /api/v1/admin/stats/{user_id}
upfront to confirm the user exists and the service is reachable — failing fast
with a clear error if the stack is not running.
"""
import asyncio
import uuid
from datetime import datetime, timezone

import httpx

# ── Configuration ────────────────────────────────────────────
BASE_URL   = "http://localhost:8005"
USER_ID    = "test-user"
SESSION_ID = str(uuid.uuid4())   # new session each run; set a fixed value to reuse

# ── Turns to ingest ──────────────────────────────────────────
# Add as many as you like. turn_index is optional — auto-increments if omitted.
TURNS = [
    {"role": "user",      "content": "Hi! My name is John. Who are you?"},
    {"role": "assistant", "content": "Nice to meet you, John! I'm an AI assistant."},
    {"role": "user",      "content": "I'm a software engineer working on a Discord bot called StoryBot. It's a Python project using discord.py, NATS, and Postgres with Alembic for migrations."},
    # {"role": "assistant", "content": "That sounds fun! What does StoryBot do?"},
    # {"role": "user",      "content": "I prefer working late at night and I drink way too much coffee."},
    # {"role": "user", "content": "My name isn't john it's jerry now all the sudden"},
]


async def ensure_user_exists(client: httpx.AsyncClient) -> None:
    """
    Verify the service is reachable and the test user record exists.
    The first ingest call creates the user automatically (upsert by external_id),
    but we trigger it explicitly here so any connection errors are reported
    before turn ingestion begins.
    """
    # A quick liveness check first
    try:
        resp = await client.get("/health")
        resp.raise_for_status()
    except httpx.ConnectError:
        raise SystemExit(
            f"ERROR: Cannot reach PersisTag at {BASE_URL}. "
            "Is the service running? Try: uv run uvicorn persistag.main:app --reload"
        )

    # Ingest a zero-content "ping" turn — the API upserts the user on first write.
    # We use a throwaway session so it doesn't pollute the real session.
    ping_payload = {
        "user_id":    USER_ID,
        "session_id": f"__init_{USER_ID}__",
        "role":       "system",
        "content":    "__user_init__",
    }
    resp = await client.post("/api/v1/ingest/turn", json=ping_payload)
    if resp.status_code not in (200, 202):
        raise SystemExit(
            f"ERROR: Could not initialize user '{USER_ID}': "
            f"HTTP {resp.status_code} — {resp.text}"
        )

    # Confirm via stats endpoint
    resp = await client.get(f"/api/v1/admin/stats/{USER_ID}")
    if resp.status_code == 200:
        stats = resp.json()
        print(f"User '{USER_ID}' confirmed — "
              f"{stats.get('total_turns_ingested', 0)} turns ingested so far.\n")
    else:
        # Stats endpoint may not be implemented yet — not fatal
        print(f"User '{USER_ID}' initialized (stats endpoint not yet available).\n")


async def main() -> None:
    now = datetime.now(timezone.utc)

    async with httpx.AsyncClient(base_url=BASE_URL, timeout=30) as client:
        await ensure_user_exists(client)

        print(f"Session: {SESSION_ID}\n")

        for i, turn in enumerate(TURNS):
            payload = {
                "user_id":    USER_ID,
                "session_id": SESSION_ID,
                # turn_index omitted — server auto-increments
                "role":       turn["role"],
                "content":    turn["content"],
                "timestamp":  now.isoformat(),
            }

            resp = await client.post("/api/v1/ingest/turn", json=payload)
            resp.raise_for_status()
            data = resp.json()

            status = "SKIPPED" if data.get("skipped") else data["status"].upper()
            print(f"[{i:2d}] {turn['role']:<10} {status:<8}  job={data['job_id']}")
            print(f"      {turn['content'][:80]}")

        print(f"\nDone — {len(TURNS)} turns submitted.")


if __name__ == "__main__":
    asyncio.run(main())
