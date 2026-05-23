This guide walks you through setting up WeRSS (WeChat Official Account RSS Subscription Assistant) directly from source code. It is designed for developers who prefer complete control over the environment, want to customize the application, or need to run it without Docker. By the end, you will have a fully functional backend (FastAPI + Python) and frontend (Vue 3 + Vite) running on your machine.

---

## Prerequisites

Before starting, ensure your system meets the following requirements:

| Requirement | Minimum Version | Purpose |
|---|---|---|
| **Python** | 3.10+ (3.13.1 recommended) | Backend runtime |
| **Node.js** | 20.18.3+ | Frontend build toolchain |
| **pip** (or Poetry) | Latest | Python package management |
| **npm** / **yarn** | Latest | Frontend dependency management |
| **Git** | Any | Repository cloning |
| **System build tools** | — | Compiling native Python extensions (`build-essential`, `libssl-dev`, etc.) |

### Python Version Special Note

The project is tested and developed on **Python 3.13.1**, though Python 3.10+ is supported per the `pyproject.toml` specification. If you are on an ARM64 architecture (e.g., Apple Silicon Mac, Raspberry Pi), Python must be compiled with `--build=aarch64-linux-gnu` flags — the [base Dockerfile](Dockerfiles/base/Dockerfile) demonstrates this process.

Sources: [pyproject.toml](pyproject.toml#L7-L8), [base Dockerfile](Dockerfiles/base/Dockerfile#L20-L26)

---

## Step 1: Clone the Repository

```bash
git clone https://github.com/rachelos/we-mp-rss.git
cd we-mp-rss
```

The project root contains both backend and frontend code. The `web_ui/` directory houses the Vue 3 frontend, while the root-level Python files constitute the backend. The overall project structure arranges code into domains: `apis/` for REST endpoints, `core/` for business logic, `driver/` for content scraping, `jobs/` for scheduled tasks, and `views/` for server-side rendered pages.

Sources: [ReadMe.md](ReadMe.md#L160-L165)

---

## Step 2: Set Up a Python Virtual Environment

Isolating Python dependencies is critical. Create and activate a virtual environment:

```bash
python3 -m venv venv
source venv/bin/activate   # On Windows: venv\Scripts\activate
```

The [install.sh](install.sh#L3-L6) script in the repository demonstrates a similar pattern — it creates an environment at a configurable path (`PLANT_PATH` with architecture suffix) and activates it before any dependency installation.

Sources: [install.sh](install.sh#L3-L6)

---

## Step 3: Install Python Dependencies

The project uses **Poetry** for dependency management, with three dependency groups defined in [pyproject.toml](pyproject.toml):

| Group | Key Packages | Use Case |
|---|---|---|
| `main` (default) | FastAPI, SQLAlchemy, Uvicorn, httpx, PyJWT, APScheduler, Selenium, BeautifulSoup4 | Core runtime: web server, database, scheduling, scraping |
| `extended` | psycopg2-binary, reportlab, markdownify, psutil, chardet | PostgreSQL support, PDF export, Markdown conversion |
| `full` | playwright, playwright-stealth, redis, python-docx, feedparser, qrcode, lxml | Browser automation, Redis caching, DOCX export, RSS parsing |

### Option A: Install with Poetry (Recommended)

```bash
# Install Poetry if not already installed
pip3 install poetry

# Install main dependencies only (lightweight)
poetry install --no-interaction

# Install with extended features (PostgreSQL, PDF export)
poetry install --with extended --no-interaction

# Install everything (full browser automation, Redis, DOCX)
poetry install --with extended,full --no-interaction
```

The `--no-interaction` flag ensures non-interactive installation. Setting `POETRY_VIRTUALENVS_CREATE=false` before installation tells Poetry to use your currently active virtual environment rather than creating a new one — this is exactly what the [install.sh](install.sh#L54-L55) script does.

### Option B: Install with pip

```bash
# Export requirements from Poetry
poetry export -f requirements.txt --output requirements.txt --without-hashes
# Or for extended/full groups:
poetry export -f requirements.txt --output requirements.txt --with extended,full --without-hashes

# Install via pip
pip install -r requirements.txt
```

Sources: [install.sh](install.sh#L48-L55), [pyproject.toml](pyproject.toml#L10-L60)

---

## Step 4: Configure the Application

The configuration system uses **YAML with environment variable injection**. The template file [config.example.yaml](config.example.yaml) contains every available setting.

### Basic Configuration Steps

1. **Copy the example config**:
   ```bash
   cp config.example.yaml config.yaml
   ```

2. **Edit `config.yaml`** to match your environment. At minimum, you should verify these values:

   | Setting | Default | What to Change |
   |---|---|---|
   | `db` | `sqlite:///data/db.db` | Database connection string (see below) |
   | `port` | `8001` | API server port |
   | `secret` | `we-mp-rss` | **Change this** to a strong random key for JWT signing |
   | `redis.url` | `redis://:123456@127.0.0.1:6379/0` | Redis connection (optional, leave empty to skip) |
   | `gather.model` | `web` | Content collection mode: `web`, `api`, or `app` |

### Database Connection Strings

The `db` field supports three database backends. The default SQLite requires zero setup:

| Database | Connection String Example |
|---|---|
| **SQLite** | `sqlite:///data/db.db` |
| **MySQL** | `mysql+pymysql://user:password@host:3306/we-rss?charset=utf8mb4` |
| **PostgreSQL** | `postgresql://user:password@host:5432/we-rss` |

For MySQL and PostgreSQL, ensure you install the appropriate dependencies (the `extended` group includes `psycopg2-binary` for PostgreSQL; `pymysql` is in the main group).

### Environment Variable Injection

Any value in `config.yaml` following the `${VAR_NAME:-default_value}` pattern can be overridden by environment variables. This is handled by the `Config.replace_env_vars()` method in [core/config.py](core/config.py#L72-L86). For example:

```bash
export PORT=8080
export DB=mysql+pymysql://user:pass@host/we-rss?charset=utf8mb4
export SECRET_KEY=a-strong-random-string
```

Then run the application without modifying `config.yaml` — the environment variables will be injected at runtime.

Sources: [config.example.yaml](config.example.yaml#L1-L200), [core/config.py](core/config.py#L72-L86)

---

## Step 5: Initialize the Database

WeRSS auto-creates all required database tables on first startup when run with the `-init True` flag. The initialization process (defined in [init_sys.py](init_sys.py)) performs two actions:

1. **Synchronizes models to table structures** — calls `DB.create_tables()` to create all ORM-defined tables, then runs `DatabaseSynchronizer` to handle cross-database type mappings (e.g., `MEDIUMTEXT` → `Text` for SQLite/PostgreSQL compatibility).
2. **Creates the default admin user** — creates a user with credentials from environment variables `USERNAME` (default: `admin`) and `PASSWORD` (default: `admin@123`).

```bash
# One-time initialization
python main.py -init True
```

This command creates the database file at the path specified in `config.yaml` (default: `data/db.db`), creates all tables, and inserts the initial admin user. The initialization is safe to run multiple times — the user creation is wrapped in a try-except block that silently ignores duplicate key errors.

Sources: [init_sys.py](init_sys.py#L1-L46), [core/db.py](core/db.py#L83-L131), [data_sync.py](data_sync.py#L1-L200)

---

## Step 6: Start the Backend Server

### Basic Startup

```bash
python main.py -job True
```

The `main.py` entry point ([main.py](main.py#L1-L82)) orchestrates the following at startup:

1. **Redis server** — If `redis.server.enabled` is `True` (default), starts a built-in Redis server via `tools/redis_server.py`. This embedded Redis eliminates the need for an external Redis installation for basic use cases.
2. **Authentication service** — Starts the WeChat QR code authorization background service via `driver.auth.start_auth_service()`.
3. **Cascade system** — If configured as a child node (`cascade.enabled: True`, `cascade.node_type: child`), starts periodic synchronization and task-pulling threads.
4. **Scheduled jobs** — If `-job True` is passed AND `server.enable_job` is `True`, starts APScheduler-based background tasks for automatic content fetching.
5. **Content auto-check** — If `gather.content_auto_check` is enabled, starts a thread for auto-correcting uncollected articles.
6. **Uvicorn server** — Launches the FastAPI application from `web:app` on the configured port (default `8001`), bound to `0.0.0.0`.

### Command-Line Arguments

| Argument | Default | Description |
|---|---|---|
| `-config` | `config.yaml` | Path to configuration file |
| `-job` | `False` | Enable scheduled tasks (`True`/`False`) |
| `-init` | `False` | Initialize database and create default user (`True`/`False`) |

### Auto-Reload for Development

To enable hot-reload during development, set `auto_reload: True` in `config.yaml` (or export `AUTO_RELOAD=True`) before starting. The Uvicorn server will watch the `apis/`, `core/`, `driver/`, `jobs/`, `schemas/`, `tools/`, `views/`, and `web_ui/` directories for changes:

```bash
python main.py -job True
```

Sources: [main.py](main.py#L1-L82), [core/config.py](core/config.py#L24-L36)

---

## Step 7: Build & Configure the Frontend

The Vue 3 frontend can run in two modes:

### Option A: Development Mode (Separate Dev Server)

This mode provides hot-reload and is ideal for frontend development. The Vite dev server proxies API requests to the backend.

1. Navigate to the frontend directory:
   ```bash
   cd web_ui
   ```

2. Install dependencies:
   ```bash
   yarn install
   # or: npm install
   ```

3. (Optional) Create an `.env.development` file to set the API proxy target:
   ```ini
   VITE_API_BASE_URL=http://localhost:8001/
   ```
   If not set, the Vite config defaults to `http://backend:8001/` (appropriate for Docker Compose setups).

4. Start the development server:
   ```bash
   yarn dev
   # or: npm run dev
   ```

   The frontend will be available at `http://localhost:3000`. The Vite config ([vite.config.ts](web_ui/vite.config.ts#L37-L62) proxies requests to `/api`, `/views`, `/rss`, `/static`, and other backend routes to the Python backend.

### Option B: Production Build (Integrated with Backend)

For deployment, build the frontend and place the output in the `static/` directory so the backend serves it directly:

```bash
cd web_ui
yarn build
# or: npm run build

# Copy the built files to the backend's static directory
cp -rf dist/* ../static/
```

After this, restarting the backend with `python main.py` will serve the frontend at `http://localhost:8001` — the FastAPI catch-all route in [web.py](web.py#L127-L142) returns the `index.html` for all non-API routes.

Sources: [web_ui/README.md](web_ui/README.md#L1-L71), [web_ui/vite.config.ts](web_ui/vite.config.ts#L37-L72), [web.py](web.py#L127-L142)

---

## Step 8: Verify the Installation

Once the backend is running, perform these checks:

1. **Backend health**: Visit `http://localhost:8001/api/docs` — you should see the Swagger UI with all API endpoints documented.
2. **Frontend access**: Visit `http://localhost:8001/` — the login page should load.
3. **Default credentials**: Log in with username `admin` and password `admin@123` (change these immediately via the web UI).
4. **Database verification**: Check that the `data/db.db` file exists (for SQLite) and contains tables.

### Troubleshooting Common Issues

| Symptom | Likely Cause | Solution |
|---|---|---|
| `ModuleNotFoundError: No module named 'playwright'` | `full` dependency group not installed | Install with `poetry install --with full` |
| `sqlite3.OperationalError: unable to open database file` | Data directory does not exist | Create it: `mkdir -p data` |
| Frontend shows blank page | Backend not running or CORS issue | Verify backend is on `localhost:8001`, check browser console |
| `ImportError: libffi.so.7` | Missing system library | Install `libffi-dev` via system package manager |
| Authorization QR code not appearing | `auth_web` set to `False` | Set `auth_web: True` in config |

Sources: [ReadMe.md](ReadMe.md#L170-L180), [web.py](web.py#L24-L48)

---

## Production Build with Docker

For production deployment, the [pro/build.sh](pro/build.sh) script automates the full build pipeline:

```bash
./pro/build.sh
```

This script:
1. Installs frontend dependencies with `npm ci`
2. Builds the Vue 3 frontend
3. Copies the build artifacts to `static/`
4. Builds a Docker image using the project [Dockerfile](Dockerfile)

The Dockerfile itself runs [install.sh](install.sh) to set up the Python environment with all dependencies, installs Playwright browsers (webkit by default), copies the project code, and uses [start.sh](start.sh) as the entry point.

For Docker Compose deployment, use:

```bash
docker compose -f pro/docker-compose.yaml up -d
```

Sources: [pro/build.sh](pro/build.sh#L1-L38), [Dockerfile](Dockerfile#L1-L21), [pro/docker-compose.yaml](pro/docker-compose.yaml#L1-L14)

---

## Summary: Installation Flow

```mermaid
flowchart TD
    A[Clone Repository] --> B[Create Python venv]
    B --> C[Install Dependencies]
    C --> D[Copy config.example.yaml → config.yaml]
    D --> E[Edit Configuration]
    E --> F{Database Type?}
    F -->|SQLite| G[No extra setup needed]
    F -->|MySQL/PostgreSQL| H[Create Database & User]
    G --> I[Initialize DB: python main.py -init True]
    H --> I
    I --> J[Install Frontend Deps]
    J --> K{Build Mode?}
    K -->|Development| L[yarn dev → localhost:3000]
    K -->|Production| M[yarn build → cp to static/]
    L --> N[Start Backend: python main.py -job True]
    M --> N
    N --> O[Access at localhost:8001]
```

---

## What's Next

After successful installation, proceed to these resources based on your role:

- **First-time user**: Learn the basics in the [Quick Start: One-Line Docker Deployment](2-quick-start-one-line-docker-deployment) page
- **Docker deployment**: See the [Docker Deployment & Environment Setup](4-docker-deployment-and-environment-setup) guide
- **Frontend developer**: Read the [Frontend (Vue 3) Development Setup](5-frontend-vue-3-development-setup) page
- **Architecture curious**: Understand the full system in [System Architecture: FastAPI Backend + Vue 3 Frontend](6-system-architecture-fastapi-backend-vue-3-frontend)
- **Configuration deep dive**: Master the YAML system in [Configuration Management: YAML with Environment Variable Injection](7-configuration-management-yaml-with-environment-variable-injection)