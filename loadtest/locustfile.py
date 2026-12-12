"""Load test (BUILD_PLAN phase 11, targets in ARCHITECTURE §19): phones that each sync a finished 40-set
workout (C1 + C2, as the phone's sync engine sends them) and read the catalogue and their history.

    uv run python -m scripts.loadtest_users 200 build/loadtest_tokens.json
    LOADTEST_TOKENS=build/loadtest_tokens.json uv run locust -f loadtest/locustfile.py --headless \\
        --host http://localhost:8000 --users 200 --spawn-rate 20 --run-time 2m

Each simulated phone sends its own X-Forwarded-For address, as separate phones would; the server must trust
it only from the load balancer (FORWARDED_ALLOW_IPS: 127.0.0.1 locally, the ALB's subnets on AWS).

On staging that header is not believed (the load balancer adds the real address, and only its own entry
counts), so every simulated phone shares the load-test machine's one IP and meets the per-IP rate limits
together (ARCHITECTURE §9): expect 429s that real phones, each on its own IP, wouldn't get. Count them apart
from errors, or spread the run over several machines.
"""

import json
import os
import uuid
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

from locust import FastHttpUser, between, task

TOKENS = json.loads(Path(os.environ.get("LOADTEST_TOKENS", "build/loadtest_tokens.json")).read_text())
PHONES = count()
# Eight seed exercises, five sets each.
EXERCISES = [
    "flat_bench_press", "incline_bench_press", "dumbbell_bench_press", "dumbbell_fly",
    "cable_fly", "pec_deck", "push_up", "chest_dip",
]  # fmt: skip


def forty_set_workout() -> dict[str, Any]:
    """A finished workout like the phone's `payload()` (tests/contract/fixtures/sync/manual.json)."""
    started = datetime.now(UTC) - timedelta(hours=1)
    return {
        "id": f"w_{uuid.uuid4().hex[:12]}",
        "client_uuid": str(uuid.uuid4()),
        "routine_id": None,
        "name": "Load test chest day",
        "started_at": started.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "duration_s": 3000,
        "notes": None,
        "exercises": [
            {
                "exercise_id": exercise,
                "sets": [
                    {
                        "client_uuid": str(uuid.uuid4()),
                        "kg": 40.0 + set_number * 2.5,
                        "reps": 10 - set_number,
                        "done": True,
                        "method": "manual",
                        "confidence": None,
                        "corrected": False,
                        "auto_reps": None,
                    }
                    for set_number in range(5)
                ],
            }
            for exercise in EXERCISES
        ],
    }


class Phone(FastHttpUser):
    wait_time = between(1, 3)

    def on_start(self) -> None:
        number = next(PHONES)
        self.auth = {
            "Authorization": f"Bearer {TOKENS[number % len(TOKENS)]}",
            "X-Forwarded-For": f"10.99.{number // 250}.{number % 250 + 1}",
            "X-App-Version": "loadtest",
        }
        self.sync_workout()

    @task(1)
    def sync_workout(self) -> None:
        workout = forty_set_workout()
        path = f"/api/v1/workouts/{workout['client_uuid']}"
        sets = [{**done, "exercise_id": x["exercise_id"]} for x in workout["exercises"] for done in x["sets"]]
        headers = self.auth | {"Idempotency-Key": workout["client_uuid"]}
        self.client.put(path, json=workout, headers=headers, name="PUT /workouts/{id}")
        self.client.put(f"{path}/sets", json=sets, headers=self.auth, name="PUT /workouts/{id}/sets (40)")

    @task(5)
    def browse_catalogue(self) -> None:
        self.client.get("/api/v1/exercises?limit=20", headers=self.auth, name="GET /exercises")
        self.client.get("/api/v1/exercises/flat_bench_press", headers=self.auth, name="GET /exercises/{id}")
        self.client.get("/api/v1/muscles?limit=50", headers=self.auth, name="GET /muscles")

    @task(2)
    def history(self) -> None:
        self.client.get("/api/v1/workouts?limit=20", headers=self.auth, name="GET /workouts")
