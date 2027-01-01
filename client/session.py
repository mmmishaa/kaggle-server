import base64
import io
import json
import logging
import os
import secrets
import subprocess
import sys
import zipfile
from pathlib import Path

import requests

from client.client import (
    KernelQueuedError,
    delete_kernel,
    ping_server_health,
    stop_server,
    wait_for_kernel_completion,
    wait_for_server_url,
)

logger = logging.getLogger("KaggleClient")

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
DEFAULT_MACHINE_SHAPE = "NvidiaTeslaT4"
DEFAULT_IDLE_TIMEOUT = 600
IGNORED_PARTS = {"__pycache__", ".DS_Store"}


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


def pack_server_dir(server_dir: Path) -> str:
    if not server_dir.is_dir():
        raise FileNotFoundError(f"Server directory '{server_dir}' not found!")

    buf = io.BytesIO()
    file_count = 0
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(server_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(server_dir)
            if any(part in IGNORED_PARTS for part in rel.parts) or path.suffix == ".pyc":
                continue
            zf.write(path, arcname=rel.as_posix())
            file_count += 1

    if file_count == 0:
        raise ValueError(f"Server directory '{server_dir}' contains no files to bundle!")

    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    logger.info(
        f"Bundled {file_count} file(s) from '{server_dir}' ({len(buf.getvalue())} bytes zip)."
    )
    return encoded


def build_kernel_payload(
    kernel_dir: Path,
    kaggle_username: str,
    ntfy_server: str,
    ntfy_topic: str,
    api_key: str,
    machine_shape: str = DEFAULT_MACHINE_SHAPE,
    idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
    server_dir: Path = Path("server"),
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

    bundle_b64 = pack_server_dir(server_dir)

    bootstrap = (
        "import base64\n"
        "import io\n"
        "import os\n"
        "import runpy\n"
        "import shutil\n"
        "import sys\n"
        "import zipfile\n"
        "from pathlib import Path\n\n"
        f"os.environ['NTFY_SERVER'] = {json.dumps(ntfy_server)}\n"
        f"os.environ['NTFY_TOPIC'] = {json.dumps(ntfy_topic)}\n"
        f"os.environ['API_KEY'] = {json.dumps(api_key)}\n"
        f"os.environ['IDLE_TIMEOUT'] = {json.dumps(str(idle_timeout))}\n\n"
        "APP_DIR = Path('/kaggle/working/app')\n"
        "if APP_DIR.exists():\n"
        "    shutil.rmtree(APP_DIR)\n"
        "APP_DIR.mkdir(parents=True, exist_ok=True)\n\n"
        f"BUNDLE_B64 = {json.dumps(bundle_b64)}\n"
        "with zipfile.ZipFile(io.BytesIO(base64.b64decode(BUNDLE_B64)), 'r') as zf:\n"
        "    zf.extractall(APP_DIR)\n\n"
        "sys.path.insert(0, str(APP_DIR))\n"
        "os.chdir(APP_DIR)\n"
        "runpy.run_path(str(APP_DIR / 'service.py'), run_name='__main__')\n"
    )

    (kernel_dir / "service.py").write_text(bootstrap, encoding="utf-8")
    logger.info("Kernel payload successfully built.")
    return kernel_slug


class KaggleServer:
    def __init__(
        self,
        kaggle_username: str | None = None,
        kaggle_api_token: str | None = None,
        ntfy_server: str = DEFAULT_NTFY_SERVER,
        machine_shape: str = DEFAULT_MACHINE_SHAPE,
        idle_timeout: int = DEFAULT_IDLE_TIMEOUT,
        queued_timeout: int = 30,
        startup_timeout: int = 300,
        local: bool = False,
        local_port: int = 8000,
        server_dir: Path = Path("server"),
        kernel_dir: Path = Path("./kernel_folder"),
    ):
        self.kaggle_username = kaggle_username
        self.kaggle_api_token = kaggle_api_token
        self.ntfy_server = ntfy_server
        self.machine_shape = machine_shape
        self.idle_timeout = idle_timeout
        self.queued_timeout = queued_timeout
        self.startup_timeout = startup_timeout
        self.local = local
        self.local_port = local_port
        self.server_dir = Path(server_dir)
        self.kernel_dir = Path(kernel_dir)

        self.api_key = secrets.token_urlsafe(32)
        self.ntfy_topic = f"kgl-{secrets.token_urlsafe(24)}"
        self.url: str | None = None
        self.slug: str | None = None
        self._local_proc: subprocess.Popen | None = None

    @property
    def headers(self) -> dict[str, str]:
        return {"X-API-Key": self.api_key}

    def start(self) -> "KaggleServer":
        if self.local:
            return self._start_local()
        return self._start_remote()

    def _start_local(self) -> "KaggleServer":
        service_script = self.server_dir / "service.py"
        if not service_script.exists():
            raise FileNotFoundError(f"Server entrypoint '{service_script}' not found!")

        env = os.environ.copy()
        env["SKIP_TUNNEL"] = "1"
        env["HOST"] = "127.0.0.1"
        env["PORT"] = str(self.local_port)
        env["API_KEY"] = self.api_key
        env["IDLE_TIMEOUT"] = str(self.idle_timeout)

        logger.info(f"Starting local server on http://127.0.0.1:{self.local_port}...")
        self._local_proc = subprocess.Popen(
            [sys.executable, str(service_script)],
            env=env,
        )
        self.url = f"http://127.0.0.1:{self.local_port}"
        try:
            ping_server_health(self.url, max_retries=20, delay=1)
        except Exception:
            self.stop()
            raise
        return self

    def _start_remote(self) -> "KaggleServer":
        if not self.kaggle_username or not self.kaggle_api_token:
            raise ValueError("Missing KAGGLE_USERNAME or KAGGLE_API_TOKEN for remote mode.")

        os.environ["KAGGLE_USERNAME"] = self.kaggle_username
        os.environ["KAGGLE_KEY"] = self.kaggle_api_token
        os.environ["KAGGLE_API_TOKEN"] = self.kaggle_api_token

        self.slug = build_kernel_payload(
            kernel_dir=self.kernel_dir,
            kaggle_username=self.kaggle_username,
            ntfy_server=self.ntfy_server,
            ntfy_topic=self.ntfy_topic,
            api_key=self.api_key,
            machine_shape=self.machine_shape,
            idle_timeout=self.idle_timeout,
            server_dir=self.server_dir,
        )

        logger.info(f"Pushing kernel '{self.slug}' to Kaggle...")
        success, out = run_command(["kaggle", "kernels", "push", "-p", str(self.kernel_dir)])
        if not success:
            raise RuntimeError(f"Kaggle push failed: {out}")
        logger.info(f"Push success: {out}")

        try:
            self.url = wait_for_server_url(
                self.ntfy_server,
                self.ntfy_topic,
                self.slug,
                timeout=self.startup_timeout,
                queued_timeout=self.queued_timeout,
            )
            ping_server_health(self.url)
        except KernelQueuedError:
            delete_kernel(self.slug)
            raise
        except Exception:
            if self.url:
                self.stop()
            raise

        return self

    def request(self, method: str, path: str, timeout: int = 15, **kwargs) -> requests.Response:
        if not self.url:
            raise RuntimeError("Server is not started.")
        headers = {**self.headers, **kwargs.pop("headers", {})}
        full_url = f"{self.url.rstrip('/')}/{path.lstrip('/')}"
        return requests.request(method, full_url, headers=headers, timeout=timeout, **kwargs)

    def get(self, path: str, timeout: int = 15, **kwargs) -> requests.Response:
        return self.request("GET", path, timeout=timeout, **kwargs)

    def post(self, path: str, timeout: int = 15, **kwargs) -> requests.Response:
        return self.request("POST", path, timeout=timeout, **kwargs)

    def stop(self) -> None:
        if self.local:
            if self.url and self._local_proc and self._local_proc.poll() is None:
                stop_server(self.url, self.api_key, timeout=5)
                try:
                    self._local_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self._local_proc.terminate()
                    self._local_proc.wait(timeout=5)
            self._local_proc = None
            return

        if self.url:
            if stop_server(self.url, self.api_key) and self.slug:
                wait_for_kernel_completion(self.slug)
            logger.info("Session finished. Shutdown request sent.")
            self.url = None

    def __enter__(self) -> "KaggleServer":
        return self.start()

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.stop()
