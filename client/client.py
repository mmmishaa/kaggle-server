import json
import logging
import re
import subprocess
import time
import requests

logger = logging.getLogger("KaggleClient")

TUNNEL_URL_RE = re.compile(r"^https://[a-zA-Z0-9-]+\.trycloudflare\.com$")


class KernelQueuedError(TimeoutError):
    pass


def delete_kernel(kernel_slug: str, timeout: int = 30) -> bool:
    logger.warning(f"Deleting stuck kernel '{kernel_slug}'...")
    try:
        res = subprocess.run(
            ["kaggle", "kernels", "delete", "-y", kernel_slug],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        if res.returncode == 0:
            logger.info(f"Kernel '{kernel_slug}' deleted.")
            return True
        detail = res.stderr.strip() or res.stdout.strip()
        logger.warning(f"Failed to delete kernel '{kernel_slug}': {detail}")
    except Exception as e:
        logger.warning(f"Error deleting kernel '{kernel_slug}': {e}")
    return False


def wait_for_kernel_completion(
    kernel_slug: str,
    timeout: int = 30,
    poll_interval: int = 3,
) -> bool:
    deadline = time.time() + timeout
    logger.info("Confirming kernel shutdown on Kaggle...")

    while time.time() < deadline:
        k_status = check_kernel_status(kernel_slug)
        if k_status:
            if "complete" in k_status:
                logger.info(f"Kernel confirmed stopped: {k_status}")
                return True
            if "error" in k_status or "cancel" in k_status:
                logger.warning(f"Kernel ended with status: {k_status}")
                return False
        time.sleep(poll_interval)

    logger.warning("Timed out confirming kernel completion status.")
    return False


def check_kernel_status(kernel_slug: str) -> str:
    try:
        res = subprocess.run(
            ["kaggle", "kernels", "status", kernel_slug],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if res.returncode == 0:
            return res.stdout.strip().lower()
    except Exception:
        pass
    return ""


def _parse_ntfy_messages(body: str) -> list[dict]:
    messages = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("event") != "message":
            continue
        raw_message = event.get("message", "")
        try:
            payload = json.loads(raw_message)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            messages.append(payload)
    return messages


def wait_for_server_url(
    ntfy_server: str,
    topic: str,
    kernel_slug: str,
    timeout: int = 300,
    queued_timeout: int = 30,
    poll_interval: int = 5,
) -> str:
    url = f"{ntfy_server.rstrip('/')}/{topic}/json"
    params = {"poll": "1", "since": "all"}

    start_time = time.time()
    queued_since = None
    last_status = None
    logger.info("Waiting for Cloudflare URL via ntfy topic...")

    while time.time() - start_time < timeout:
        try:
            res = requests.get(url, params=params, timeout=10)
            if res.status_code == 200:
                for payload in reversed(_parse_ntfy_messages(res.text)):
                    status = payload.get("status")
                    if status == "error":
                        detail = payload.get("error", "unknown error")
                        raise RuntimeError(f"Kaggle server reported error: {detail}")
                    server_url = (payload.get("url") or "").strip().rstrip("/")
                    if status == "online" and server_url:
                        if not TUNNEL_URL_RE.match(server_url):
                            logger.warning(f"Ignoring unexpected tunnel URL: {server_url}")
                            continue
                        logger.info(f"Server is online: {server_url}")
                        return server_url
            else:
                logger.warning(f"Unexpected ntfy HTTP status: {res.status_code}")
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning(f"Error polling ntfy: {e}")

        k_status = check_kernel_status(kernel_slug)
        if k_status:
            if k_status != last_status:
                logger.info(f"Kernel status: {k_status}")
                last_status = k_status
            if "error" in k_status or "cancel" in k_status:
                raise RuntimeError(f"Kaggle kernel failed with status: {k_status}")
            if "complete" in k_status:
                raise RuntimeError("Kaggle kernel finished unexpectedly without going online.")
            if "queued" in k_status:
                if queued_since is None:
                    queued_since = time.time()
                elif time.time() - queued_since >= queued_timeout:
                    raise KernelQueuedError(
                        f"Kaggle kernel stayed in 'queued' status for over {queued_timeout}s."
                    )
            else:
                queued_since = None

        time.sleep(poll_interval)

    raise TimeoutError("Timed out waiting for server to publish URL via ntfy.")


def ping_server_health(server_url: str, max_retries: int = 15, delay: int = 3) -> bool:
    health_url = f"{server_url.rstrip('/')}/health"
    logger.info("Verifying server healthcheck...")

    for attempt in range(1, max_retries + 1):
        try:
            res = requests.get(health_url, timeout=5)
            if res.status_code == 200 and res.json().get("status") == "ok":
                logger.info("Server is fully healthy and ready to accept requests.")
                return True
        except (requests.exceptions.RequestException, ValueError):
            logger.info(f"Warming up tunnel (attempt {attempt}/{max_retries})...")

        time.sleep(delay)

    raise TimeoutError("Server healthcheck failed after multiple attempts.")


def stop_server(server_url: str, api_key: str, timeout: int = 10) -> bool:
    try:
        logger.info("Sending shutdown request to server...")
        headers = {"X-API-Key": api_key}
        res = requests.post(
            f"{server_url.rstrip('/')}/shutdown",
            headers=headers,
            timeout=timeout,
        )
        if res.status_code == 200:
            logger.info("Shutdown command accepted by Kaggle server.")
            return True
        logger.warning(f"Shutdown returned HTTP {res.status_code}: {res.text}")
    except Exception as e:
        logger.warning(f"Failed to cleanly shutdown server via HTTP: {e}")
    return False
