import hmac
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import requests
import uvicorn
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request

from routes import router as user_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("kaggle_service")

app = FastAPI(title="Kaggle Server")

server = None
API_KEY = os.getenv("API_KEY", "")
_last_activity = time.monotonic()


def detect_gpu() -> str | None:
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            names = [line.strip() for line in res.stdout.splitlines() if line.strip()]
            return ", ".join(names) if names else None
    except Exception:
        pass
    return None


GPU_NAME = detect_gpu()


def verify_api_key(x_api_key: str = Header(default="")) -> None:
    if not API_KEY:
        raise HTTPException(status_code=500, detail="Server API_KEY is not configured")
    if not hmac.compare_digest(x_api_key, API_KEY):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


@app.middleware("http")
async def track_activity(request: Request, call_next):
    global _last_activity
    if request.url.path not in ("/health", "/shutdown"):
        _last_activity = time.monotonic()
    return await call_next(request)


@app.get("/health")
def health_check():
    return {"status": "ok", "gpu": GPU_NAME}


app.include_router(user_router, dependencies=[Depends(verify_api_key)])


def delayed_shutdown():
    time.sleep(1)
    logger.info("Gracefully stopping Uvicorn server...")
    if server:
        server.should_exit = True


@app.post("/shutdown", dependencies=[Depends(verify_api_key)])
def shutdown(background_tasks: BackgroundTasks):
    logger.info("Shutdown signal received via API.")
    background_tasks.add_task(delayed_shutdown)
    return {"status": "shutting_down", "message": "Server will stop in 1s"}


CLOUDFLARED_URL = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"
)
BIN_PATH = Path("/kaggle/working/cloudflared")
URL_PATTERN = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


def download_cloudflared(timeout: int = 60) -> None:
    if BIN_PATH.exists():
        logger.info("The cloudflared binary already exists.")
        return

    BIN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = BIN_PATH.with_suffix(".tmp")

    logger.info("Downloading Cloudflared...")
    with requests.get(CLOUDFLARED_URL, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        with open(tmp_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    f.write(chunk)

    tmp_path.replace(BIN_PATH)
    os.chmod(str(BIN_PATH), 0o755)
    logger.info("Cloudflared downloaded successfully.")


def _drain_stderr(pipe, url_found: threading.Event, result: dict, recent_lines: deque) -> None:
    try:
        for line in pipe:
            recent_lines.append(line.rstrip())
            if not url_found.is_set():
                match = URL_PATTERN.search(line)
                if match:
                    result["url"] = match.group(0)
                    url_found.set()
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def start_tunnel(port: int = 8000, timeout: int = 60):
    download_cloudflared()

    cmd = [str(BIN_PATH), "tunnel", "--url", f"http://127.0.0.1:{port}"]
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    logger.info("Cloudflared process started, waiting for URL...")

    url_found = threading.Event()
    result: dict = {"url": None}
    recent_lines: deque = deque(maxlen=25)

    reader = threading.Thread(
        target=_drain_stderr,
        args=(process.stderr, url_found, result, recent_lines),
        daemon=True,
    )
    reader.start()

    if not url_found.wait(timeout=timeout) or not result["url"]:
        logs = "\n".join(recent_lines)
        stop_process(process)
        raise RuntimeError(f"Failed to obtain Cloudflare tunnel URL.\nCloudflared output:\n{logs}")

    tunnel_url = result["url"]
    logger.info("Cloudflare tunnel established: %s", tunnel_url)
    return process, tunnel_url


def stop_process(process) -> None:
    if not process or process.poll() is not None:
        return
    try:
        process.terminate()
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
    except Exception as e:
        logger.warning("Error stopping cloudflared process: %s", e)


def notify_ntfy(
    ntfy_server: str,
    topic: str,
    status: str,
    tunnel_url: str = None,
    error: str = None,
) -> None:
    if not topic:
        return

    endpoint = f"{ntfy_server.rstrip('/')}/{topic}"
    payload = {
        "status": status,
        "url": tunnel_url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if error:
        payload["error"] = error[:500]

    logger.info("Publishing status '%s' to ntfy...", status)
    try:
        response = requests.post(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            timeout=10,
        )
        response.raise_for_status()
    except Exception as e:
        logger.warning("Failed to notify ntfy: %s", e)


def wait_for_local_server(host: str, port: int, timeout: int = 30) -> None:
    url = f"http://{host}:{port}/health"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            resp = requests.get(url, timeout=2)
            if resp.status_code == 200:
                return
        except requests.exceptions.RequestException:
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Local Uvicorn server did not become ready on {url} within {timeout}s.")


def start_idle_watchdog(idle_timeout: int) -> None:
    if idle_timeout <= 0:
        return

    def _watch() -> None:
        check_interval = min(10.0, max(1.0, idle_timeout / 4))
        while server is None or not server.should_exit:
            time.sleep(check_interval)
            idle_for = time.monotonic() - _last_activity
            if idle_for >= idle_timeout:
                logger.warning(
                    "No requests received for %.0fs (limit %ds). Shutting down...",
                    idle_for,
                    idle_timeout,
                )
                if server:
                    server.should_exit = True
                return

    threading.Thread(target=_watch, daemon=True).start()


if __name__ == "__main__":
    HOST = os.getenv("HOST", "127.0.0.1")
    PORT = int(os.getenv("PORT", "8000"))
    NTFY_SERVER = os.getenv("NTFY_SERVER", "https://ntfy.sh")
    NTFY_TOPIC = os.getenv("NTFY_TOPIC", "")
    IDLE_TIMEOUT = int(os.getenv("IDLE_TIMEOUT", "600"))
    SKIP_TUNNEL = os.getenv("SKIP_TUNNEL", "0") == "1"

    state = {"tunnel_proc": None, "error": None}

    def bootstrap_tunnel() -> None:
        try:
            wait_for_local_server(HOST, PORT)
            tunnel_proc, public_url = start_tunnel(port=PORT)
            state["tunnel_proc"] = tunnel_proc
            notify_ntfy(
                ntfy_server=NTFY_SERVER,
                topic=NTFY_TOPIC,
                status="online",
                tunnel_url=public_url,
            )
        except Exception as exc:
            logger.exception("Failed to bootstrap tunnel: %s", exc)
            state["error"] = exc
            notify_ntfy(
                ntfy_server=NTFY_SERVER,
                topic=NTFY_TOPIC,
                status="error",
                error=str(exc),
            )
            if server:
                server.should_exit = True

    try:
        config = uvicorn.Config(app=app, host=HOST, port=PORT, log_level="info")
        server = uvicorn.Server(config)

        start_idle_watchdog(IDLE_TIMEOUT)
        if not SKIP_TUNNEL:
            threading.Thread(target=bootstrap_tunnel, daemon=True).start()
        else:
            logger.info("Running in local mode (tunnel and ntfy disabled).")

        logger.info("Starting Uvicorn server on %s:%d (GPU: %s)...", HOST, PORT, GPU_NAME or "none")
        server.run()
    finally:
        logger.info("Cleaning up server resources...")
        if state["tunnel_proc"]:
            logger.info("Stopping Cloudflare tunnel...")
            stop_process(state["tunnel_proc"])
        if not SKIP_TUNNEL and NTFY_TOPIC and state["error"] is None:
            notify_ntfy(
                ntfy_server=NTFY_SERVER,
                topic=NTFY_TOPIC,
                status="offline",
            )

    if state["error"] is not None:
        raise SystemExit(1)
