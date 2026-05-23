The WeRSS configuration system implements a **three-tier architecture** combining YAML-based static configuration, environment-based dynamic overrides, and database-backed persistence for runtime management. At its core is the `Config` class — a singleton that loads, resolves, validates, and serves configuration values throughout the application lifecycle.

## Architecture Overview

The configuration pipeline consists of four distinct layers that process configuration data in sequence:

```mermaid
flowchart LR
    A["config.yaml<br/>YAML Source File"] --> B["File Loading<br/>& Optional Decryption"]
    B --> C["Environment Variable<br/>Injection & Resolution"]
    C --> D["In-Memory Config<br/>(cfg singleton)"]
    D --> E["Application<br/>Modules"]
    D --> F["YamlDB/ConfigManager<br/>(Database Sync)"]
    F --> G["config_management<br/>DB Table"]
    G --> H["REST API<br/>/configs/*"]
    H --> D
    
    style A fill:#4a90d9,color:#fff
    style C fill:#e67e22,color:#fff
    style D fill:#27ae60,color:#fff
```

The flow begins with raw YAML on disk, passes through decryption (if enabled), then undergoes environment variable resolution where `${VAR}` and `${VAR:-default}` patterns are replaced with actual environment values or fallback defaults. The resolved configuration is held in memory as the application-wide `cfg` singleton (`core/config.py#L169`). A separate sync path pushes config entries into the database via `YamlDB` for runtime management, and the REST API layer provides CRUD operations to modify these database entries. Sources: [core/config.py](core/config.py#L1-L179), [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L1-L80), [core/yaml_db/__init__.py](core/yaml_db/__init__.py#L1-L2)

## The Config Singleton: Loading & Resolution

The `Config` class (`core/config.py`) is instantiated as a module-level singleton `cfg = Config()` on import. Its constructor accepts an optional `config_path` (defaults to `config.yaml` from CLI args via argparse) and an `encrypt` flag controlling file-level encryption. The loading sequence proceeds as follows:

### File & Decryption Layer

```python
# core/config.py#L104-L128 — get_config method
def get_config(self):
    with open(self.config_path, 'r', encoding='utf-8') as f:
        content = f.read()
        if self.encryption_enabled:
            decrypted_content = self._decrypt(content)
            config = yaml.safe_load(decrypted_content)
        else:
            config = yaml.safe_load(content)
        self.config = config
        self._config = self.replace_env_vars(config)
        return self.config
```

When `encrypt=True` is passed, the file content is treated as an HMAC-SHA256 encrypted blob. The `FileCrypto` class (`core/file.py`) implements symmetric encryption using `hashlib.sha256` for key derivation and `hmac.new` with `hashlib.sha256` for MAC authentication. The encrypted format is a 32-byte MAC tag prepended to the ciphertext. Decryption verifies the MAC before returning the plaintext YAML, providing integrity protection against tampering. Without encryption, the YAML is loaded directly via `yaml.safe_load`. Sources: [core/config.py](core/config.py#L104-L128), [core/file.py](core/file.py#L1-L100)

### Environment Variable Injection Engine

The environment variable substitution is the centerpiece of the configuration system. After YAML parsing, every string value in the configuration tree (including nested dicts and lists) is processed by `replace_env_vars()`:

```python
# core/config.py#L86-L101 — replace_env_vars method
def replace_env_vars(self, data):
    if isinstance(data, dict):
        return {k: self.replace_env_vars(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [self.replace_env_vars(item) for item in data]
    elif isinstance(data, str):
        pattern = re.compile(r'\$\{([^}:]+)(?::-([^}]*))?\}')
        def replace_match(match):
            var_name = match.group(1)
            default_value = match.group(2)
            return os.getenv(var_name, default_value) if default_value is not None else os.getenv(var_name, '')
        return pattern.sub(replace_match, data)
    return data
```

The regex pattern `\$\{([^}:]+)(?::-([^}]*))?\}` supports two syntax variants:

| Syntax | Behavior | Example |
|--------|----------|---------|
| `${VAR_NAME}` | Required — returns empty string if unset | `secret: ${SECRET_KEY}` becomes `secret: ""` if `SECRET_KEY` is missing |
| `${VAR_NAME:-default}` | Optional — falls back to `default` if unset | `db: ${DB:-sqlite:///data/db.db}` becomes `sqlite:///data/db.db` if `DB` is not set |
| Nested var in string | Only whole-string vars are substituted, partial strings pass through | `user_agent: ${USER_AGENT:-Mozilla/5.0 .../WeRss}` works because the entire value is one var expression |

The substitution operates recursively: every dict value, list element, and string in the loaded YAML tree is traversed. This means environment variables can be injected at any depth — from top-level keys like `${PORT:-8001}` to deeply nested paths like `${CACHE.VIEWS.ENABLED:-False}`. Sources: [core/config.py](core/config.py#L86-L101), [config.example.yaml](config.example.yaml#L1-L200)

> **Important caveat**: The `config-node.yaml` file embeds hardcoded credentials for cascade API keys (`api_key: ${CASCADE_API_KEY:-CNfst304B9L603OXjL9gW0F2R38sKr3-L1}`), which means the default values contain real secrets. In production, these must be overridden via environment variables to avoid exposing credentials through the repository. Sources: [config-node.yaml](config-node.yaml#L136-L137)

## Configuration Access: The `get()` Method

The `Config.get()` method serves as the universal access point for all runtime configuration lookups:

```python
# core/config.py#L148-L167 — get method
def get(self, key, default: any = None):
    _config = self.replace_env_vars(self.config)
    keys = key.split('.') if isinstance(key, str) else [key]
    value = _config
    for k in keys:
        value = value[k]
    val = self.__fix(value)
    return val if val is not None else default
```

Key design characteristics:

- **Dot-notation navigation**: Keys like `cache.views.ttl` are split on `.` and traversed recursively through the nested dict structure. This enables concise access to deeply nested configuration without intermediate variables.
- **Type coercion via `__fix()`**: String values undergo automatic type conversion — `"true"`/`"false"` become Python booleans, numeric strings become `int` or `float`. This is critical because environment variables are always strings, but the application needs typed values for logic like `if cfg.get("debug", False)`.
- **Graceful fallback**: If any key in the chain is missing, `get()` returns the `default` parameter instead of raising `KeyError`, making production-safe lookups trivial.

| Access Pattern | YAML Source | Environment Override | Runtime Value |
|---------------|-------------|---------------------|---------------|
| `cfg.get("port", 8001)` | `port: ${PORT:-8001}` | `export PORT=9000` | `9000` |
| `cfg.get("cache.views.ttl", 1800)` | `ttl: ${CACHE.VIEWS.TTL:-1800}` | (unset) | `1800` |
| `cfg.get("debug", False)` | `debug: ${DEBUG:-False}` | `export DEBUG=True` | `True` (bool) |
| `cfg.get("notice.dingding", "")` | `dingding: "${DINGDING_WEBHOOK}"` | (unset) | `""` (empty string) |

The module also sets two eagerly-evaluated global variables on import: `DEBUG = cfg.get("debug", False)` and `APP_NAME = cfg.get("app_name", "we-mp-rss")` (`core/config.py#L176-L177`), which other modules use directly without re-accessing the config singleton. Sources: [core/config.py](core/config.py#L136-L179)

## Database Synchronization: YAML ↔ ConfigManagement Table

The `ConfigManager` class (`core/yaml_db/store_config.py`, aliased as `YamlDB = ConfigManager()`) bridges the YAML configuration and the relational database. It provides bidirectional synchronization:

### YAML-to-Database (store_config_to_db)

```python
def store_config_to_db(self):
    config = self._load_config()
    for key, value in config.items():
        if isinstance(value, dict):
            for sub_key, sub_value in value.items():
                config_key = f"{key}.{sub_key}"
                self._store_single_config(config_key, sub_value, f"{key}配置的子项")
        else:
            self._store_single_config(key, value, "系统配置项")
    session.commit()
```

This flattens nested YAML structures into dot-separated keys — `cache.views.ttl` maps to a single row in the `config_management` table with `config_key="cache.views.ttl"`. The `ConfigManagement` model (`core/models/config_management.py`) defines the schema:

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| `config_key` | `String(100)` | PRIMARY KEY, UNIQUE, INDEXED | Dot-notation configuration path |
| `config_value` | `Text` | NOT NULL | Resolved configuration value |
| `description` | `String(200)` | Nullable | Human-readable explanation |

Sources: [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L28-L60), [core/models/config_management.py](core/models/config_management.py#L1-L14)

### Database-to-YAML (generate_config_from_db)

The reverse operation reconstructs a valid YAML file from database rows. It queries all `ConfigManagement` entries, re-nests the flat key-value pairs into a hierarchical dict using dot-splitting, and writes the result with `yaml.safe_dump`. This enables runtime configuration modifications (via the REST API) to be persisted back to disk as a valid `config.yaml` file — useful for container environments where the original YAML may be immutable. Sources: [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L170-L200)

### Safe Display & Sensitive Data Masking

The `store_config_to_list()` method (`core/yaml_db/store_config.py#L100-L150`) is used by the REST API to expose configuration for the web UI. Before returning, it consults `cfg.get("safe.hide_config", "db")` — a comma-separated list of config keys that should be masked. Any key matching this list (e.g., `db`, `secret`, `notice.wechat`) has its value replaced with `"***"`. This prevents credential leakage in the API response while still showing the configuration structure. Sources: [core/yaml_db/store_config.py](core/yaml_db/store_config.py#L115-L116), [config.example.yaml](config.example.yaml#L92-L93)

## REST API: CRUD Operations on Configuration

The `apis/config_management.py` module exposes a full CRUD API under the `/configs` prefix:

| Method | Endpoint | Auth Required | Description |
|--------|----------|---------------|-------------|
| `GET` | `/configs` | Yes | List configs with pagination, safe values masked |
| `GET` | `/configs/{config_key}` | Yes | Get single config detail |
| `POST` | `/configs` | Yes | Create new config entry |
| `PUT` | `/configs/{config_key}` | Yes | Update existing config value or description |
| `DELETE` | `/configs/{config_key}` | Yes | Remove config entry |

All endpoints require authentication via `get_current_user_or_ak` dependency. The list endpoint uses `YamlDB.store_config_to_list()` for safe display (masked sensitive values), while individual CRUD operations work directly with the database session. Sources: [apis/config_management.py](apis/config_management.py#L1-L126)

## Configuration Profile: Two Preset Files

The repository ships with two distinct YAML profiles serving different deployment scenarios:

| Feature | `config.example.yaml` | `config-node.yaml` |
|---------|----------------------|-------------------|
| **Purpose** | Full reference template with documentation comments | Pre-configured cascade child node profile |
| **Cascade** | Disabled by default (`${CASCADE_ENABLED:-False}`) | Enabled by default (`${CASCADE_ENABLED:-True}`) |
| **Port** | `${PORT:-8001}` | `${PORT:-8002}` |
| **DB path** | `sqlite:///data/db.db` | `sqlite:///data/db3.db` |
| **Hardcoded secrets** | No (empty defaults) | Yes (API key/secret have literal defaults) |
| **Notice channels** | dingtalk, wechat, feishu, custom | Plus bark |

The `config-node.yaml` file is specialized for cascade child nodes, with cascade enabled, a different port, and pre-populated API credentials. Its default values contain real secrets that **must** be overridden via environment variables in production deployments. Sources: [config.example.yaml](config.example.yaml#L1-L200), [config-node.yaml](config-node.yaml#L1-L164)

## Configuration File Encryption

The optional file encryption layer uses HMAC-SHA256 via the `FileCrypto` class:

```
File on disk: [32-byte HMAC-SHA256 MAC] + [YAML plaintext bytes]
```

Key derivation: `hashlib.sha256(password.encode()).digest()` — a SHA-256 hash of the password produces the 32-byte HMAC key. The `encrypt()` method computes the MAC over the plaintext, prepends it, and writes the combined bytes. The `decrypt()` method splits off the first 32 bytes, recomputes the MAC, and verifies equality via `hmac.compare_digest` to prevent timing attacks. Encryption is controlled by the `encrypt` parameter in the `Config` constructor and the `ENCRYPTION_KEY` environment variable. Sources: [core/file.py](core/file.py#L1-L100), [core/config.py](core/config.py#L24-L32)

## Diagnostic & Verification Tooling

The project provides `diagnose_config.py` — a standalone script that loads the configuration and prints detailed diagnostics for specific sub-sections (cascade module). It validates URL formats, checks for quoting issues (e.g., values wrapped in literal quotes `"..."` that prevent proper parsing), and cross-references environment variable presence. This is particularly valuable for troubleshooting deployment-specific configuration issues where environment variables may not propagate correctly into the container. Sources: [diagnose_config.py](diagnose_config.py#L1-L80)

## Summary: Design Patterns & Decisions

The configuration system embodies several deliberate architectural choices:

- **Separation of concerns**: The YAML file defines structure and defaults; environment variables provide deployment-specific overrides **without** modifying the static file — a core twelve-factor app principle.
- **Immutable base, mutable overlay**: The in-memory `_config` (post-env-injection) is read-only at the application level; runtime modifications flow through the database path and can be re-synced to disk.
- **Security through masking and encryption**: Sensitive values are masked in API responses, and the optional file encryption protects config-at-rest without requiring a separate secrets management system.
- **Graceful degradation**: Missing environment variables resolve to empty strings (for `${VAR}` without defaults) or provided fallbacks (for `${VAR:-default}`), ensuring the application always starts with a valid configuration.

For deployment guidance, see [Quick Start: One-Line Docker Deployment](2-quick-start-one-line-docker-deployment) and [Docker Deployment & Environment Setup](4-docker-deployment-and-environment-setup). The database layer that stores resolved config values is documented in [Database Layer: SQLAlchemy ORM with Multi-Database Support](8-database-layer-sqlalchemy-orm-with-multi-database-support).