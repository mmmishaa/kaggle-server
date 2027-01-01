import json
import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

from client.client import (
    KernelQueuedError,
    delete_kernel,
    ping_server_health,
    stop_server,
    wait_for_kernel_completion,
    wait_for_server_url,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("KaggleClient")

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
DEFAULT_MACHINE_SHAPE = "NvidiaTeslaT4"


def run_command(cmd: list, timeout: int = 60) -> tuple[bool, str]:
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        output = res.stdout.strip() if res.returncode == 0 else (res.stderr.strip() or res.stdout.strip())
        return res.returncode == 0, output
    except Exception as e:
        return False, str(e)


def build_kernel_payload(
    kernel_dir: Path,
    kaggle_username: str,
    ntfy_server: str,
    ntfy_topic: str,
    api_key: str,
    machine_shape: str = DEFAULT_MACHINE_SHAPE,
) -> str:
    kernel_dir.mkdir(exist_ok=True, parents=True)
    kernel_slug = f"{kaggle_username}/kaggle-server"

    metadata = {
        "id": kernel_slug,
        "title": "Kaggle Server",
        "code_file": "service.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": True,
        "machine_shape": machine_shape,
        "enable_internet": True,
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
    }

    with open(kernel_dir / "kernel-metadata.json", "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    source_service_file = Path("server/service.py")
    if not source_service_file.exists():
        raise FileNotFoundError("Source file 'server/service.py' not found!")

    clean_code = source_service_file.read_text(encoding="utf-8")

    injected_header = (
        "import os\n"
        f"os.environ['NTFY_SERVER'] = {json.dumps(ntfy_server)}\n"
        f"os.environ['NTFY_TOPIC'] = {json.dumps(ntfy_topic)}\n"
        f"os.environ['API_KEY'] = {json.dumps(api_key)}\n\n"
    )

    target_service_file = kernel_dir / "service.py"
    target_service_file.write_text(injected_header + clean_code, encoding="utf-8")

    logger.info("Kernel payload successfully built from 'server/service.py'.")
    return kernel_slug


def main() -> None:
    load_dotenv("config.env")

    kaggle_username = os.getenv("KAGGLE_USERNAME")
    kaggle_api_token = os.getenv("KAGGLE_API_TOKEN")
    ntfy_server = os.getenv("NTFY_SERVER", DEFAULT_NTFY_SERVER)
    machine_shape = os.getenv("KAGGLE_MACHINE_SHAPE", DEFAULT_MACHINE_SHAPE)

    if not kaggle_username or not kaggle_api_token:
        logger.error("Missing KAGGLE_USERNAME or KAGGLE_API_TOKEN in config.env")
        sys.exit(1)

    os.environ["KAGGLE_USERNAME"] = kaggle_username
    os.environ["KAGGLE_KEY"] = kaggle_api_token
    os.environ["KAGGLE_API_TOKEN"] = kaggle_api_token

    ntfy_topic = f"kgl-{secrets.token_urlsafe(24)}"
    api_key = secrets.token_urlsafe(32)
    kernel_folder = Path("./kernel_folder")

    slug = build_kernel_payload(
        kernel_dir=kernel_folder,
        kaggle_username=kaggle_username,
        ntfy_server=ntfy_server,
        ntfy_topic=ntfy_topic,
        api_key=api_key,
        machine_shape=machine_shape,
    )

    logger.info(f"Pushing kernel '{slug}' to Kaggle...")
    success, out = run_command(["kaggle", "kernels", "push", "-p", str(kernel_folder)])
    if not success:
        logger.error(f"Push failed: {out}")
        sys.exit(1)
    logger.info(f"Push success: {out}")

    remote_url = None
    try:
        remote_url = wait_for_server_url(ntfy_server, ntfy_topic, slug, queued_timeout=30)
        ping_server_health(remote_url)

        logger.info("Sending test request to Kaggle server...")
        payload = {"word": "Hello, cloud server!"}
        response = requests.post(
            f"{remote_url}/echo",
            json=payload,
            headers={"X-API-Key": api_key},
            timeout=15,
        )
        response.raise_for_status()

        logger.info(f"Server response code: {response.status_code}")
        try:
            logger.info(f"Response body: {response.json()}")
        except ValueError:
            logger.warning(f"Non-JSON response body: {response.text[:300]}")
    except KernelQueuedError as e:
        logger.warning(str(e))
        delete_kernel(slug)
        sys.exit(1)
    except KeyboardInterrupt:
        logger.warning("Interrupted by user. Attempting graceful shutdown...")
    finally:
        if remote_url:
            if stop_server(remote_url, api_key):
                wait_for_kernel_completion(slug)
            logger.info("Session finished. Shutdown request sent.")


if __name__ == "__main__":
    main()
