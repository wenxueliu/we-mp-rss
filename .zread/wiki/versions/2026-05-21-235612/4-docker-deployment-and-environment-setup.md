This page documents the complete Docker-based deployment architecture of the WeRSS project — a multi-architecture, multi-registry container strategy supporting both production and development workflows. You will learn how the image hierarchy is structured, how to deploy via docker-compose, how CI/CD pipelines automate multi-platform builds, and how to set up test environments for iterative development.

---

## Image Hierarchy: A Three-Layer Foundation

The project does **not** use a single monolithic Dockerfile. Instead, it employs a **layered base image strategy** with three distinct tiers, each serving a specific purpose in the build pipeline. Understanding this hierarchy is essential for diagnosing build failures or customizing deployments.

```mermaid
graph TD
    subgraph "Layer 1: Operating System + Python"
        A[base<br/>Ubuntu 20.04 + Python 3.13.1<br/>from source] 
        B[base-mini<br/>Ubuntu 22.04 + Python 3.13.1<br/>from source]
    end

    subgraph "Layer 2: Dependency Installation"
        C[base-full<br/>Installs Poetry + Python deps<br/>+ Playwright browser]
    end

    subgraph "Layer 3: Application"
        D[Final Image<br/>ghcr.io/rachelos/we-mp-rss<br/>Copies app code + config]
    end

    A --> C
    B --> C
    C --> D

    style A fill:#e1f5fe,stroke:#0288d1
    style B fill:#e1f5fe,stroke:#0288d1
    style C fill:#fff3e0,stroke:#f57c00
    style D fill:#e8f5e9,stroke:#388e3c
```

**Layer 1 — Base Images**: Two parallel base images exist for different Ubuntu versions. `base` ([Dockerfiles/base/Dockerfile](Dockerfiles/base/Dockerfile#L1-L49)) builds on Ubuntu 20.04 and compiles Python 3.13.1 from source with architecture-aware optimization flags (`--build=aarch64-linux-gnu` for ARM64). `base-mini` ([Dockerfiles/base-mini/Dockerfile](Dockerfiles/base-mini/Dockerfile#L1-L39)) uses Ubuntu 22.04 with a lighter dependency set (omitting Firefox and libncurses5-dev). Both are published to `ghcr.io/rachelos/base:latest` and `ghcr.io/rachelos/base-mini:latest` respectively.

**Layer 2 — Dependency Layer (`base-full`)**: Built on top of `base-mini`, this layer ([Dockerfiles/base-full/Dockerfile](Dockerfiles/base-full/Dockerfile#L1-L18)) copies `pyproject.toml` and `poetry.lock`, then runs `install.sh` to create a per-architecture Python virtual environment at `/app/env_{arch}`. The install script ([Dockerfiles/base-full/install.sh](Dockerfiles/base-full/install.sh#L1-L93)) checks each system package individually to avoid redundant installations, installs Playwright with its browser dependencies, and writes environment variables to `/app/environment.sh`. This layer is cached and versioned separately via `ghcr.io/rachelos/base-full:latest`, dramatically reducing rebuild time for the final application image.

**Layer 3 — Application Image**: The final `Dockerfile` at the project root ([Dockerfile](Dockerfile#L1-L21)) starts from `base-full`, sets the `INSTALL=True` environment variable (triggering Playwright browser installation), copies the entire application code, and uses `config.example.yaml` as the initial configuration. The build process records a version timestamp using `echo "1.0.$(date +%Y%m%d.%H%M)"`. The container exposes port **25808** externally (mapped from internal port **8001**) and runs `/app/start.sh` as its entry point.

---

## Production Deployment with Docker Compose

The production deployment is managed through the `pro/` directory, which provides a complete docker-compose setup with persistent data storage.

```mermaid
flowchart LR
    A[User] -->|Port 25808| B[we-mp-rss container]
    B --> C[(SQLite<br/>volume: ./data)]
    B --> D[Config<br/>via .env file]
    B --> E[Built-in Redis<br/>or external Redis]
    
    style B fill:#e8f5e9,stroke:#388e3c
    style C fill:#fff9c4,stroke:#f9a825
```

### Production docker-compose.yaml

The production compose file ([pro/docker-compose.yaml](pro/docker-compose.yaml#L1-L14)) defines a single service `we-mp-rss` with the following configuration:

| Parameter | Value | Purpose |
|---|---|---|
| Image | `ghcr.io/rachelos/we-mp-rss:latest` | Pulls from GitHub Container Registry |
| Container name | `we-mp-rss` | Fixed name for service discovery |
| Restart policy | `unless-stopped` | Auto-restart on crash or host reboot |
| Port mapping | `25808:8001` | External port 25808 → internal FastAPI port 8001 |
| Database | `sqlite:///app/data/db.db` | SQLite stored on a persistent volume |
| Volume | `./data:/app/data` | Persists database, cache, and export files |

### Environment Configuration

The `.env` file ([pro/.env](pro/.env#L1-L4)) provides essential credentials and timezone settings:

```bash
USERNAME=admin
PASSWORD=admin@123
TZ=Asia/Shanghai
AUTO_RELOAD=True
```

**Important security note**: The default password `admin@123` is publicly documented. In production, you **must** change this via the `.env` file before exposing the service to the internet. The `AUTO_RELOAD=True` setting enables hot-reload for development — consider setting it to `False` in production for slightly better stability.

### Deployment Lifecycle Commands

The deployment script ([pro/deploy.sh](pro/deploy.sh#L1-L86)) provides a unified interface for the full lifecycle:

| Command | Action | When to Use |
|---|---|---|
| `./pro/deploy.sh up` | Start services in background | First deployment or restart after down |
| `./pro/deploy.sh down` | Stop and remove containers | Planned maintenance |
| `./pro/deploy.sh restart` | Restart services | Configuration changes via .env |
| `./pro/deploy.sh build` | Rebuild image + start | After code changes |
| `./pro/deploy.sh logs` | Stream logs in real-time | Debugging runtime issues |
| `./pro/deploy.sh status` | Check container state | Health monitoring |
| `./pro/deploy.sh clean` | Down + remove volumes | Full teardown (destroys data) |

The script auto-detects whether `docker compose` (v2) or `docker-compose` (v1) is available, ensuring compatibility across different Docker installations.

---

## Building the Image from Source

When you need to build the image locally (e.g., for custom modifications or offline deployment), use the production build script ([pro/build.sh](pro/build.sh#L1-L38)). The build process consists of two sequential phases:

**Phase 1 — Frontend Compilation** (if not already built): The script navigates to `web_ui/`, runs `npm ci` for deterministic dependency installation, executes `npm run build`, and copies the output to the `static/` directory. This step is necessary because the Dockerfile expects pre-built frontend assets in `static/`.

**Phase 2 — Docker Image Build**: The script runs `docker build` from the project root using `Dockerfile` as the build context. You can override the image tag with the `IMAGE_NAME` environment variable:

```bash
IMAGE_NAME=my-registry/we-mp-rss:v1.0 ./pro/build.sh
```

The frontend build and Docker image build are decoupled by design — a choice documented directly in the Dockerfile ([Dockerfile](Dockerfile#L1)): "请不要再加前端编译了" (Please don't add frontend compilation to the Dockerfile). This separation keeps CI/CD pipelines faster by avoiding redundant frontend builds when only backend code changes.

---

## CI/CD: Multi-Platform, Multi-Registry Automation

The project ships with **four** GitHub Actions workflows that automate multi-architecture image builds and push to both **GitHub Container Registry (GHCR)** and **Docker Hub**.

```mermaid
flowchart TD
    subgraph "GitHub Actions Triggers"
        A[Push to main<br/>core/ver.py changed]
        B[Push to main<br/>any path]
        C[Push to main<br/>ReadMe.md/Dockerfile changed]
    end

    subgraph "Build Infrastructure"
        D[Setup QEMU<br/>for cross-platform]
        E[Setup Docker Buildx]
        F[docker buildx build<br/>--platform linux/amd64,linux/arm64]
    end

    subgraph "Registries"
        G[GHCR: rachelos/we-mp-rss:latest]
        H[GHCR: rachelos/we-mp-rss:beta]
        I[Docker Hub: latest]
        J[Docker Hub: beta]
    end

    A --> D --> E --> F --> G
    B --> D --> E --> F --> H
    A --> D --> E --> F --> I
    C --> D --> E --> F --> J
```

**Four workflow files** handle different destination/version combinations:

| Workflow File | Trigger | Tags Pushed |
|---|---|---|
| [docker-publish.yaml](.github/workflows/docker-publish.yaml#L1-L41) | Push to `main` + `core/ver.py` changed | `ghcr.io/rachelos/we-mp-rss:latest` |
| [docker-publish-beta.yaml](.github/workflows/docker-publish-beta.yaml#L1-L37) | Push to `main` (any path) | `ghcr.io/rachelos/we-mp-rss:beta` |
| [docker_hub.yaml](.github/workflows/docker_hub.yaml#L1-L53) | Push to `main` + `core/ver.py` changed | `rachelos/we-mp-rss:latest` (Docker Hub) |
| [docker_hub-beta.yaml](.github/workflows/docker_hub-beta.yaml#L1-L55) | Push to `main` + `ReadMe.md/Dockerfile changed | `rachelos/we-mp-rss:beta` (Docker Hub) |

All workflows use the same multi-architecture strategy: **QEMU emulation** for cross-platform binary compilation, **Docker Buildx** for parallel builds, and **simultaneous amd64 + arm64** image manifests. This means the same `latest` tag works on both x86_64 servers and Apple Silicon / ARM cloud instances.

The `beta` tag provides a continuously updated development build (triggered on every push to `main`), while the `latest` tag is reserved for version-bumped releases (triggered only when `core/ver.py` changes). The Docker Hub beta workflow additionally triggers on `Dockerfile` and `ReadMe.md` changes to keep the beta image in sync with configuration updates.

---

## Test Environment: Volume-Mounted Hot Reload

For developers who need an iterative loop without rebuilding images on every code change, the `test/` directory provides a **volume-mounted development stack**.

The test compose file ([test/docker-compose.test.yaml](test/docker-compose.test.yaml#L1-L35)) maps **every source directory** from the host into the container:

| Host Path | Container Path | Purpose |
|---|---|---|
| `../apis` | `/app/apis` | API route handlers |
| `../core` | `/app/core` | Core business logic |
| `../driver` | `/app/driver` | Browser automation drivers |
| `../jobs` | `/app/jobs` | Scheduled job definitions |
| `../views` | `/app/views` | HTML template renderers |
| `../main.py` | `/app/main.py` | Application entry point |

The environment is configured for debugging — `DEBUG: "True"` and `AUTO_RELOAD: "True"` enable Uvicorn's file-watch hot-reload, which detects changes in mounted directories automatically. The test service runs on port **25809** to avoid conflicts with the production instance.

### Test Environment Lifecycle

The test deploy script ([test/deploy.sh](test/deploy.sh#L1-L114)) mirrors the production script's interface with three key differences:

1. **Clean command**: Prompts interactively for data deletion (`rm -rf "$SCRIPT_DIR/data"`) before destroying volumes
2. **Build command**: Explicitly targets `--platform linux/amd64` for predictable local development
3. **Separate data directory**: Stores test data in `test/data/` to isolate from production

The `.env.test` file (at `test/.env.test`) allows you to override configuration values without touching the production `.env` — particularly useful for testing different database backends or authentication settings.

---

## Docker Layer Architecture & Compatibility Matrix

The following table summarizes the four base image variants and their intended use cases:

| Image | Base OS | Python | Browser | PDF Export | Build Time | Use Case |
|---|---|---|---|---|---|---|
| `base` | Ubuntu 20.04 | 3.13.1 (source) | Firefox | No | Long | Legacy compatibility |
| `base-mini` | Ubuntu 22.04 | 3.13.1 (source) | None | No | Medium | Minimal footprint |
| `base-full` | Ubuntu 22.04 (mini) | 3.13.1 (source) | WebKit | Conditional | Medium | CI cache layer |
| `ghcr.io/rachelos/python38` | Custom base | 3.8 | N/A | N/A | Short | Legacy Python 3.8 support |

The `base-full` image conditionally installs LibreOffice and CJK fonts when `EXPORT_PDF=True`, enabling PDF export functionality without bloating the default image. The `base-mini` variant intentionally omits Firefox entirely, relying on Playwright's WebKit browser for article collection — a lighter alternative suitable for containers with limited memory.

---

## Startup Sequence: From Container Launch to Service Ready

Understanding the container's boot process is critical for troubleshooting deployment issues. The sequence involves four distinct phases:

```mermaid
sequenceDiagram
    participant C as Container
    participant S as start.sh
    participant E as environment.sh
    participant V as Python VirtualEnv
    participant A as Application (main.py)

    C->>S: docker run → CMD
    S->>E: Source env variables
    S->>V: Activate per-arch venv
    S->>A: python3 main.py -job True -init True
    A->>A: Parse config.yaml
    A->>A: init_sys.init() → DB sync + user creation
    A->>A: Start auth service (QR code)
    alt cascade enabled & child node
        A->>A: Start cascade sync + task polling
    else
        A->>A: Start cascade schedule service
    end
    A->>A: Start APScheduler jobs (if enabled)
    A->>A: Start article auto-fix (if enabled)
    A->>A: uvicorn.run(web:app, port=8001)
```

**Phase 1 — Environment Initialization**: `start.sh` ([start.sh](start.sh#L1-L11)) sources `/app/environment.sh` which exports `PLAYWRIGHT_BROWSERS_PATH`, `TZ`, and `BROWSER_TYPE`. It then activates the appropriate virtual environment (`/app/env_{arch}/bin/activate`), where the arch suffix matches the output of `uname -m`.

**Phase 2 — Database Initialization**: The `-init True` flag triggers `init_sys.init()` ([init_sys.py](init_sys.py#L41-L43)), which synchronizes all SQLAlchemy models to database tables and creates the default admin user (credentials from `USERNAME`/`PASSWORD` env vars).

**Phase 3 — Service Orchestration**: `main.py` ([main.py](main.py#L1-L82)) conditionally starts several subsystems: the built-in Redis server (if `redis.server.enabled` is `True`), cascade synchronization (if this is a child node in a distributed setup), APScheduler job scheduler (if `server.enable_job` is `True`), and the article content auto-fix service.

**Phase 4 — HTTP Server**: Uvicorn launches the FastAPI application on port **8001** (configurable via `PORT` environment variable) with configurable concurrency (default: 1 worker thread) and optional hot-reload watching source directories.

---

## Environment Variable Reference

The entire application configuration is driven by environment variables, which are injected into `config.yaml` at startup. The following table consolidates the Docker-specific variables:

| Variable | Default | Description |
|---|---|---|
| `USERNAME` | `admin` | Initial admin account username |
| `PASSWORD` | `admin@123` | Initial admin account password |
| `TZ` | `Asia/Shanghai` | Container timezone |
| `DB` | `sqlite:///app/data/db.db` | Database connection string |
| `PORT` | `8001` | Internal FastAPI port |
| `INSTALL` | `True` | Install Playwright browser on first run |
| `BROWSER_TYPE` | `webkit` | Playwright browser (firefox/webkit) |
| `PLANT_PATH` | `/app/env` | Virtual environment base path |
| `AUTO_RELOAD` | `False` | Enable Uvicorn hot-reload |
| `EXPORT_PDF` | `False` | Install LibreOffice for PDF export |
| `REDIS_URL` | `redis://:123456@127.0.0.1:6379/0` | External Redis connection |

---

## Additional Docker Resources

The repository includes two specialized Docker setups for advanced use cases:

**Squid HTTPS Proxy** ([Dockerfiles/Squid/Dockerfile](Dockerfiles/Squid/Dockerfile#L1-L17)): A standalone Alpine-based Squid proxy container that supports HTTPS proxying on port 3128/3129. Useful for routing WeChat API traffic through a controlled egress point in corporate environments. The configuration file ([Dockerfiles/Squid/squid.conf](Dockerfiles/Squid/squid.conf#L1-L31)) includes basic access control and cache management.

**Frontend Development Container** ([web_ui/Dockerfile.dev](web_ui/Dockerfile.dev#L1-L8)): A Node.js 20 container for isolated frontend development. Runs Vite's dev server on port 5173 with hot module replacement, separate from the backend container. This is useful when you want to develop the Vue 3 UI without starting the full Python stack.

---

## Suggested Reading

Now that you understand the Docker deployment architecture, continue your exploration with these logically adjacent topics:

- [Quick Start: One-Line Docker Deployment](2-quick-start-one-line-docker-deployment) — If you just want to get the service running immediately
- [Frontend (Vue 3) Development Setup](5-frontend-vue-3-development-setup) — For the frontend development container workflow
- [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection) — Deep dive into how config.yaml processes environment variables
- [System Architecture: FastAPI Backend + Vue 3 Frontend](6-system-architecture-fastapi-backend-vue-3-frontend) — Understand how the deployed container components interact