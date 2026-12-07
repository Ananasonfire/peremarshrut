import json
import os
import time
from pathlib import Path
from urllib.request import Request, urlopen


def main() -> None:
    token = os.environ.get("SMOKE_TOKEN")
    if token is None:
        settings = dict(
            line.split("=", 1)
            for line in Path(".env").read_text(encoding="utf-8").splitlines()
            if "=" in line
        )
        token = settings["DISPATCHER_TOKEN"]
    port = int(os.environ.get("SMOKE_PORT", "8000"))

    def request(path: str, body: dict | None = None):
        url = f"http://127.0.0.1:{port}/api/v1{path}"
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        payload = json.dumps(body).encode() if body is not None else None
        with urlopen(Request(url, payload, headers), timeout=5) as response:
            return json.load(response)

    shift = request("/shifts/demo", {})
    path = f"/shifts/{shift['id']}"
    job = request(f"{path}/plans", {"revision": 1, "strategy": "optimize"})
    for _ in range(40):
        result = next(item for item in request(f"{path}/plans") if item["id"] == job["id"])
        if result["status"] == "ready":
            accepted = request(
                f"{path}/plans/{job['id']}/decision", {"revision": 1, "accept": True}
            )
            assert accepted["revision"] == 2
            assert any(accepted["shift"]["routes"].values())
            advanced = request(
                f"{path}/incidents",
                {"revision": 2, "minute": 20, "kind": "close_road", "target": "northern_bridge"},
            )
            assert advanced["shift"]["closed"] == ["northern_bridge", "northern_bridge_back"]
            assert request(f"{path}/replay", {})["runs"]["keep"]["orders"] == 30
            print("Smoke: API, worker, approval, incident and replay passed")
            return
        if result["status"] in {"stale", "failed"}:
            break
        time.sleep(0.5)
    raise SystemExit("Planning job did not become ready")


if __name__ == "__main__":
    main()
