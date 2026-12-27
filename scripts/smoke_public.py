"""Exercise the real public image on a runner without granting network access."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter, sleep
from urllib.error import HTTPError
from urllib.request import Request, urlopen

PORT = "10000"
TOTAL = 1_912_770


def call(path, status=200, method="GET"):
    request = Request(f"http://127.0.0.1:{PORT}{path}", method=method)
    try:
        response = urlopen(request, timeout=4)
    except HTTPError as error:
        response = error
    with response:
        assert response.code == status, (path[:100], response.code, status)
        return json.load(response)


def probe():
    assert os.getuid() == 10001
    assert Path("/proc/1/comm").read_text().strip() == "python"
    for path in ("/app/data", "/app/output", "/app/ComplaintIQ.Report", "/app/.git", "/app/.env"):
        assert not Path(path).exists(), path
    assert call("/health")["status"] == "ok"
    assert call("/ready") == {"status": "ready", "inference": False, "analytics": True}
    assert call("/v1/ui/config")["profile"] == "public"
    kpi_path = "/v1/analytics/kpis"
    kpi = call(kpi_path)
    assert (kpi["complaint_count"], kpi["timely_response_count"], kpi["untimely_response_count"],
            kpi["unknown_response_count"]) == (TOTAL, 1_904_324, 8_446, 0)
    assert abs(kpi["timely_response_rate"] - 1_904_324 / TOTAL) < 1e-10
    assert call("/v1/analytics/quality")["missing_state_count"] == 2_339
    assert [row["complaint_count"] for row in call("/v1/analytics/trends")] == [619_940, 620_794, 672_036]
    for dim in ("product", "state", "submission_channel"):
        assert sum(row["complaint_count"] for row in call(f"/v1/analytics/distributions?dimension={dim}")) == TOTAL
    for query in ("state=CA", "product=CREDIT_CARD", "start_date=2026-06-01", "submission_channel=WEB"):
        assert call(f"{kpi_path}?{query}", 422)["code"] == "unavailable_public_breakdown"
    call("/v1/analytics/trends?grain=daily", 422)
    call(f"{kpi_path}?q=" + "x" * 2048, 414)
    call("/v1/classify", 503, "POST")
    call("/v1/assistant/query", 503, "POST")
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(call, [kpi_path] * 24))
    assert all(row == kpi for row in results)
    print(f"Concurrent workload: 24 requests at up to 6 in flight in {perf_counter() - start:.3f} s")
    cap = int(Path("/sys/fs/cgroup/memory.max").read_text())
    peak = int(Path("/sys/fs/cgroup/memory.peak").read_text())
    assert cap == 512 * 1024**2 and 0 < peak < cap
    memory_events = dict(line.split() for line in Path("/sys/fs/cgroup/memory.events").read_text().splitlines())
    assert int(memory_events["oom_kill"]) == 0
    print(f"Container cgroup peak (including probe): {peak / 1024**2:.2f} MiB; hard cap {cap / 1024**2:.0f} MiB")


def docker(*args, **kwargs):
    return subprocess.run(["docker", *args], check=True, text=True, **kwargs)


def main(image):
    started = perf_counter()
    cid = docker("run", "-d", "--network", "none", "--memory", "512m", "--memory-swap", "512m",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "-e", f"PORT={PORT}", image,
                 capture_output=True).stdout.strip()
    try:
        readiness = (
            "from urllib.request import urlopen; "
            f"assert urlopen('http://127.0.0.1:{PORT}/ready', timeout=1).status == 200"
        )
        while perf_counter() - started < 20:
            if subprocess.run(["docker", "exec", cid, "python", "-c", readiness], capture_output=True,
                              timeout=4).returncode == 0:
                break
            sleep(.2)
        else:
            raise RuntimeError("Public container did not reach readiness")
        print(f"Start to readiness observed: {perf_counter() - started:.3f} s", flush=True)
        docker("exec", "-i", cid, "python", "-", "--inside", input=Path(__file__).read_text(encoding="utf-8"),
               timeout=30)
        docker("stop", "--time", "12", cid, capture_output=True, timeout=16)
        state = json.loads(docker("inspect", "--format", "{{json .State}}", cid, capture_output=True).stdout)
        # uvicorn can propagate the initiating SIGTERM after graceful shutdown.
        logs = subprocess.run(["docker", "logs", cid], capture_output=True, text=True, check=True)
        assert not state["OOMKilled"] and state["ExitCode"] in (0, 143)
        assert "Application shutdown complete" in logs.stderr
        print(f"Graceful shutdown confirmed (exit {state['ExitCode']}, OOMKilled=false)")
    finally:
        docker("rm", "-f", cid, capture_output=True)


if __name__ == "__main__":
    if sys.argv[1] == "--inside":
        probe()
    else:
        main(sys.argv[1])
