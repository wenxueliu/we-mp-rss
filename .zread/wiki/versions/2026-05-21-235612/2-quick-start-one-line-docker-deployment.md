**Target Audience**: Developers wanting to evaluate or deploy WeRSS in under 60 seconds with zero configuration overhead.

---

This page delivers the fastest possible path to a running WeRSS instance — a single `docker run` command that pulls a production-ready, multi-architecture image and starts the full service stack (FastAPI backend, built-in Redis server, database auto-initialization, and scheduled job system). By the end of this guide, you will have a live RSS subscription assistant accessible from your browser.

---

## Step 1: Verify Prerequisites

The only requirement is **Docker** (version 20.10+ recommended, with BuildKit support). Verify your installation:

```bash
docker --version
```

No Python, Node.js, or Redis installation is needed on your host — everything runs inside the container. The image supports both **linux/amd64** (Intel/AMD) and **linux/arm64** (Apple Silicon, Raspberry Pi) architectures, so it works across all modern hardware. Sources: [GitHub Workflow](.github/workflows/docker-publish.yaml#L36-L37)

---

## Step 2: Run the One-Line Command

```bash
docker run -d \
  --name we-mp-rss \
  -p 8001:8001 \
  -v ./data:/app/data \
  ghcr.io/rachelos/we-mp-rss:latest
```

That's it. Open your browser and navigate to **http://localhost:8001/**. You will see the login screen.

**Default credentials**: `admin` / `admin@123`

Sources: [README](ReadMe.md#L11-L14); [init_sys.py](init_sys.py#L17-L18)

---

## Step 3: What Just Happened? (Deployment Architecture)

```mermaid
flowchart LR
    A[`docker run`] --> B{Image Resolution}
    B -->|GHCR| C[ghcr.io/rachelos/<br/>we-mp-rss:latest]
    B -->|Docker Hub| D[rachelos/<br/>we-mp-rss:latest]

    C --> E[Container Startup]
    D --> E

    E --> F[`start.sh` Entrypoint]
    F --> G[Activate Python venv<br/>`/app/env_$(arch)`]
    G --> H[`python3 main.py`<br/>`-job True -init True`]

    H --> I[`init_sys.init()`]
    I --> J[Sync DB schema]
    I --> K[Create default<br/>admin user]

    H --> L[Start Built-in<br/>Redis Server]
    H --> M[Start Scheduled<br/>Job System]
    H --> N[Start FastAPI/Uvicorn<br/>on port 8001]

    J --> O[(SQLite Database<br/>`/app/data/db.db`)]
    L --> P[(Redis Cache<br/>127.0.0.1:6379)]
```

**Deployment flow explained**: The container entrypoint is `start.sh`, which activates a pre-built Python virtual environment (created per architecture during image build) and runs `main.py` with `-job True -init True`. On first boot, `init.py` synchronizes all database table schemas and creates the default admin user. The application then starts an embedded Redis server (using `tools/redis_server.py`), launches APScheduler-based background jobs, and binds the FastAPI/Uvicorn HTTP server to port 8001. Sources: [Dockerfile](Dockerfile#L1-L20); [start.sh](start.sh#L1-L11); [main.py](main.py#L3-L80)

---

## Step 4: Post-Deployment Verification

| Check | Command / URL | Expected Result |
|-------|---------------|-----------------|
| Container running | `docker ps --filter name=we-mp-rss` | Status `Up` |
| Web UI accessible | `http://localhost:8001/` | Login page loads |
| Logs (no errors) | `docker logs we-mp-rss` | No `ERROR` or `CRITICAL` entries |
| Data persistence | `ls ./data/` | `db.db` and `cache/` exist |

Sources: [docker-compose.yaml](pro/docker-compose.yaml#L1-L14)

---

## Environment Variables: Customizing Your Deployment

All configuration is driven by environment variables, which are injected into `config.yaml` at runtime. The `config.example.yaml` serves as the template — each value supports `${VAR_NAME:-default}` syntax for fallback. Sources: [config.example.yaml](config.example.yaml#L1-L200)

### Essential Variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `USERNAME` | `admin` | Web UI login username |
| `PASSWORD` | `admin@123` | Web UI login password |
| `DB` | `sqlite:///app/data/db.db` | Database connection string (supports MySQL, PostgreSQL) |
| `PORT` | `8001` | HTTP service port (internal) |
| `TZ` | `Asia/Shanghai` | Container timezone |

### Example: Custom Credentials + Timezone

```bash
docker run -d \
  --name we-mp-rss \
  -p 8001:8001 \
  -v ./data:/app/data \
  -e USERNAME=myuser \
  -e PASSWORD=MyStr0ng!Pass \
  -e TZ=America/New_York \
  ghcr.io/rachelos/we-mp-rss:latest
```

Sources: [pro/.env](pro/.env#L1-L5); [config.example.yaml](config.example.yaml#L16-L17)

---

## Alternative Image Sources

Depending on your geographic location and network conditions, choose your preferred registry:

```bash
# 1. GitHub Container Registry (primary, global)
docker run -d --name we-mp-rss -p 8001:8001 -v ./data:/app/data \
  ghcr.io/rachelos/we-mp-rss:latest

# 2. Docker Hub
docker run -d --name we-mp-rss -p 8001:8001 -v ./data:/app/data \
  rachelos/we-mp-rss:latest

# 3. China proxy mirror (faster download in mainland China)
docker run -d --name we-mp-rss -p 8001:8001 -v ./data:/app/data \
  docker.1ms.run/rachelos/we-mp-rss:latest
```

Sources: [README](ReadMe.md#L11-L33)

---

## Docker Compose Deployment (Recommended for Production)

For a more structured setup, use the provided `docker-compose.yaml`:

```yaml
# pro/docker-compose.yaml
services:
  we-mp-rss:
    image: ghcr.io/rachelos/we-mp-rss:latest
    container_name: we-mp-rss
    restart: unless-stopped
    env_file:
      - ./.env
    environment:
      DB: sqlite:///app/data/db.db
    ports:
      - "25808:8001"    # Note: maps to host port 25808
    volumes:
      - ./data:/app/data
```

Deploy with:
```bash
cd pro
echo "USERNAME=admin" > .env
echo "PASSWORD=admin@123" >> .env
docker compose up -d
# Access at: http://localhost:25808
```

Alternatively, use the management script:
```bash
# From the project root
bash pro/deploy.sh up     # Start services
bash pro/deploy.sh logs   # View logs
bash pro/deploy.sh down   # Stop services
```

Sources: [pro/docker-compose.yaml](pro/docker-compose.yaml#L1-L14); [pro/deploy.sh](pro/deploy.sh#L1-L86)

---

## Quick Upgrade

To update to the latest version while preserving your data:

```bash
docker stop we-mp-rss
docker rm we-mp-rss
docker pull ghcr.io/rachelos/we-mp-rss:latest
# Re-run with your original parameters
docker run -d --name we-mp-rss -p 8001:8001 -v ./data:/app/data \
  ghcr.io/rachelos/we-mp-rss:latest
```

Your SQLite database and cache files in `./data` are preserved across upgrades. Sources: [README](ReadMe.md#L16-L24)

---

## Troubleshooting Quick Reference

| Symptom | Likely Cause | Fix |
|---------|-------------|-----|
| Port already in use | Port 8001 occupied on host | Change host port: `-p 8002:8001` |
| Permission denied on `./data` | Volume directory ownership mismatch | Pre-create directory: `mkdir -p ./data` |
| Container exits immediately | Configuration error | Check logs: `docker logs we-mp-rss` |
| Web UI shows blank page | Browser caching | Hard refresh (Ctrl+Shift+R) or clear cache |
| Cannot log in | Wrong credentials | Check `USERNAME`/`PASSWORD` env vars |
| Slow first startup | Playwright browser initialization | Normal; allow 30-60 seconds on first boot |

Sources: [Dockerfile](Dockerfile#L10-L17); [install.sh](install.sh#L84-L89)

---

## What's Next?

Now that your WeRSS instance is running, continue your learning journey:

| If you want to... | Read this |
|-------------------|-----------|
| Understand the full architecture | [System Architecture: FastAPI Backend + Vue 3 Frontend](6-system-architecture-fastapi-backend-vue-3-frontend) |
| Configure every option in detail | [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) |
| Deploy from source code | [Installation & Configuration from Source](3-installation-and-configuration-from-source) |
| Set up the frontend for development | [Frontend (Vue 3) Development Setup](5-frontend-vue-3-development-setup) |
| Explore advanced Docker setup | [Docker Deployment & Environment Setup](4-docker-deployment-and-environment-setup) |