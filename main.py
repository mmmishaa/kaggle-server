import argparse
import logging
import os
import sys

from dotenv import load_dotenv

from client.client import KernelQueuedError
from client.session import (
    DEFAULT_IDLE_TIMEOUT,
    DEFAULT_MACHINE_SHAPE,
    DEFAULT_NTFY_SERVER,
    KaggleServer,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("KaggleClient")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run and query a temporary Kaggle FastAPI server.")
    parser.add_argument(
        "--local",
        action="store_true",
        help="Run server/service.py locally without Kaggle, Cloudflare, or ntfy.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Local port for --local mode (default: 8000).",
    )
    parser.add_argument(
        "--idle-timeout",
        type=int,
        default=DEFAULT_IDLE_TIMEOUT,
        help="Auto-shutdown server after N idle seconds; 0 disables (default: 600).",
    )
    parser.add_argument(
        "--queued-timeout",
        type=int,
        default=30,
        help="Abort and delete kernel if stuck in 'queued' for N seconds (default: 30).",
    )
    parser.add_argument(
        "--machine-shape",
        type=str,
        default=None,
        help="Override KAGGLE_MACHINE_SHAPE (default: NvidiaTeslaT4).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    load_dotenv("config.env")

    kaggle_username = os.getenv("KAGGLE_USERNAME")
    kaggle_api_token = os.getenv("KAGGLE_API_TOKEN")
    ntfy_server = os.getenv("NTFY_SERVER", DEFAULT_NTFY_SERVER)
    machine_shape = args.machine_shape or os.getenv("KAGGLE_MACHINE_SHAPE", DEFAULT_MACHINE_SHAPE)

    if not args.local and (not kaggle_username or not kaggle_api_token):
        logger.error("Missing KAGGLE_USERNAME or KAGGLE_API_TOKEN in config.env")
        sys.exit(1)

    try:
        with KaggleServer(
            kaggle_username=kaggle_username,
            kaggle_api_token=kaggle_api_token,
            ntfy_server=ntfy_server,
            machine_shape=machine_shape,
            idle_timeout=args.idle_timeout,
            queued_timeout=args.queued_timeout,
            local=args.local,
            local_port=args.port,
        ) as srv:
            logger.info("Sending test request to server...")
            response = srv.post("/echo", json={"word": "Hello, cloud server!"})
            response.raise_for_status()

            logger.info(f"Server response code: {response.status_code}")
            try:
                logger.info(f"Response body: {response.json()}")
            except ValueError:
                logger.warning(f"Non-JSON response body: {response.text[:300]}")
    except KernelQueuedError as e:
        logger.warning(str(e))
        sys.exit(1)
    except KeyboardInterrupt:
        logger.warning("Interrupted by user. Shutdown attempted.")


if __name__ == "__main__":
    main()
