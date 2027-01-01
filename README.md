# Kaggle Server Template

English | [Русский](README.ru.md)

A template for running a temporary remote FastAPI server inside the Kaggle environment (with GPU support), exposing an HTTPS tunnel via Cloudflare, and discovering the dynamic tunnel URL through an ephemeral `ntfy.sh` topic — no GitHub account or extra tokens required.

Designed as a template repository for prototyping, testing, and researching ML/AI models.

## Features

* Automated Kaggle Deployment: The local script packages and pushes the script to Kaggle using the official Kaggle CLI.
* Public HTTPS Tunnel: Automatically downloads the `cloudflared` binary and establishes a `trycloudflare.com` quick tunnel without a static IP or port forwarding.
* Zero-Config Service Discovery: Uses a random, one-time `ntfy.sh` topic per run (no registration or API tokens needed) to pass the dynamic tunnel URL back to the client. You can optionally point `NTFY_SERVER` to a self-hosted `ntfy` instance.
* Per-Session API Key Protection: Generates a random `API_KEY` for each session and protects `/echo` and `/shutdown` via the `X-API-Key` header.
* Connection Warmup (Healthcheck): Starts Uvicorn before exposing the tunnel, then polls `/health` until Cloudflare TLS edge certificates are ready.
* Graceful Shutdown: Uses `try/finally` on the client side and calls `/shutdown` so the kernel exits cleanly with status `Complete`, helping preserve Kaggle GPU quotas.

## Architecture

```text
[ Local Machine (main.py) ]
       │
       ├─► 1. Generates random ntfy topic + one-time API_KEY
       ├─► 2. Kaggle CLI: Uploads and runs server/service.py
       │
[ Kaggle Kernel (GPU) ]
       ├─► 3. Starts FastAPI (Uvicorn) on 127.0.0.1:8000
       ├─► 4. Downloads cloudflared & opens https://*.trycloudflare.com
       └─► 5. Publishes URL to ephemeral ntfy topic
       │
[ Local Machine (client) ]
       ├─► 6. Polls ntfy topic and validates tunnel URL
       ├─► 7. Performs warmup check (GET /health)
       ├─► 8. Sends authenticated request (POST /echo)
       └─► 9. Always triggers remote shutdown (POST /shutdown)
```

## Prerequisites

* Python 3.10+
* Kaggle account with API credentials configured.

## Installation & Setup

1. Clone the repository:

```bash
git clone https://github.com/mmmishaa/kaggle-server.git
cd kaggle-server
```

2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Copy `config.env.example` to `config.env` and fill in your Kaggle credentials:

```env
KAGGLE_USERNAME=your_kaggle_username
KAGGLE_API_TOKEN=your_kaggle_api_token

# Optional settings
# NTFY_SERVER=https://ntfy.sh
# KAGGLE_MACHINE_SHAPE=NvidiaTeslaT4
```

No additional accounts or tokens are required for `ntfy.sh` or Cloudflare quick tunnels.

## Usage

Execute the orchestration script:

```bash
python main.py
```

Lifecycle flow:
1. Generate a one-time `ntfy` topic and `API_KEY`.
2. Build kernel metadata and push code to Kaggle.
3. Wait for the Cloudflare tunnel URL via `ntfy`.
4. Verify endpoint availability via `GET /health`.
5. Send a sample authenticated payload to `POST /echo`.
6. Execute a graceful shutdown via `POST /shutdown` (also attempted on errors or `Ctrl+C`).

## Project Structure

```text
├── client/
│   └── client.py        # ntfy polling, kernel status check, healthcheck, shutdown
├── server/
│   └── service.py       # FastAPI application, API key auth, and cloudflared runner
├── .gitignore           # Excludes environment credentials and build artifacts
├── config.env.example   # Environment template
├── LICENSE              # License file
├── main.py              # Orchestration entrypoint
└── requirements.txt     # Python dependencies
```

## Disclaimer & Acceptable Use

This project is intended solely for educational purposes, research, and short-term personal prototyping of ML/AI models.

Users are responsible for complying with the terms of service of all third-party platforms used by this template:
- **Kaggle Terms of Use & Acceptable Use Policy**: Do not use free Kaggle GPU resources for persistent production hosting, continuous 24/7 APIs, resource farming, commercial serving, or bypassing weekly quota limits. Violations may result in account restrictions or suspension.
- **Cloudflare Terms of Service**: `trycloudflare.com` quick tunnels are intended for development and testing, not production workloads.
- **ntfy Terms of Service**: When using the public `ntfy.sh` instance, do not abuse rate limits or transmit sensitive data over it.

This software is provided "as is", without warranty of any kind. The author is not responsible for any account bans, quota loss, data exposure, or other damages resulting from its use.
