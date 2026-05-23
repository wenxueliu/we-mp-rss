The WeRSS authentication system implements a **dual-mechanism architecture** that supports both session-based JWT tokens for browser UI interactions and programmatic AK/SK (Access Key/Secret Key) credentials for API automation. A universal authenticator unifies both paths, while an extension layer supports distributed cascade node authentication for multi-node deployments.

Sources: [core/auth.py](core/auth.py), [apis/auth.py](apis/auth.py), [core/models/access_key.py](core/models/access_key.py#L1-L30), [core/models/user.py](core/models/user.py#L1-L28)

---

## Two-Pillar Authentication Architecture

The system operates on three distinct authentication layers, each serving a specific use case within the application architecture:

```mermaid
graph TB
    subgraph Client["Client Applications"]
        UI["Vue 3 Web UI<br/>(Browser Session)"]
        API["External Services<br/>(Scripts, CI/CD, Integrations)"]
        NODE["Cascade Nodes<br/>(Distributed Workers)"]
    end

    subgraph Auth["Authentication System - core/auth.py"]
        JWT["JWT Authentication<br/>HS256 + bcrypt<br/>Session-based"]
        AK_SK["AK/SK Authentication<br/>SHA256 Hashed Keys<br/>Programmatic Access"]
        CASCADE["Cascade Node Auth<br/>Extended AK/SK<br/>Node Identity"]
    end

    subgraph Storage["Credential Storage"]
        USERS["User Model<br/>users table<br/>password_hash (bcrypt)"]
        AKS["AccessKey Model<br/>access_keys table<br/>key + secret_hash (SHA256)"]
        CASCADE_DB["CascadeNode Model<br/>cascade_nodes table<br/>api_key + api_secret_hash"]
    end

    UI -->|"Authorization: Bearer {token}"| JWT
    API -->|"Authorization: AK-SK ak:sk"| AK_SK
    NODE -->|"Authorization: AK-SK ak:sk"| CASCADE

    JWT -->|"verify"| USERS
    AK_SK -->|"verify"| AKS
    CASCADE -->|"verify"| CASCADE_DB

    JWT -.->|"create/manage"| AK_SK
```

### Authentication Decision Flow

The universal authenticator `get_current_user_or_ak()` implements a cascading priority chain:

```
Authorization Header Present?
├─ Starts with "AK-SK "?
│   ├─ Try Cascade Node Authentication
│   │   ├─ Success → Return node info with auth_type: "cascade_node"
│   │   └─ Fail → Try User AK Authentication
│   ├─ User AK Authentication
│   │   ├─ Success → Return user info with auth_type: "ak"
│   │   └─ Fail → Return 401 Unauthorized
├─ Falls through to JWT Token (Bearer)
│   ├─ Decode and verify JWT → Get username from "sub" claim
│   ├─ Lookup user from cache/DB
│   ├─ Success → Return user info with auth_type: "jwt"
│   └─ Fail → Return 401 Unauthorized
```

Sources: [core/auth.py](core/auth.py#L399-L460), [core/auth.py](core/auth.py#L463-L520)

---

## Layer 1: JWT Token Authentication (Session-Based)

### Configuration

The JWT system is configured through `config.yaml` with environment variable injection:

| Key | Default | Environment Variable | Description |
|-----|---------|--------------------|-------------|
| `secret` | `we-mp-rss` | `SECRET_KEY` | HMAC signing key for JWT |
| `token_expire_minutes` | `4320` (3 days) | `TOKEN_EXPIRE_MINUTES` | Token lifespan in minutes |

The signing algorithm is fixed to **HS256** (HMAC-SHA256).

Sources: [config.example.yaml](config.example.yaml#L55), [config.example.yaml](config.example.yaml#L95), [core/auth.py](core/auth.py#L20-L23)

### Password Hashing with bcrypt

The system implements a custom `PasswordHasher` class using **bcrypt** for password storage, replacing the heavier `passlib.CryptContext`. Each password is salted with a randomly generated salt via `bcrypt.gensalt()` before storage.

```python
# core/auth.py - PasswordHasher
class PasswordHasher:
    @staticmethod
    def verify(plain_password: str, hashed_password: str) -> bool:
        return bcrypt.checkpw(
            plain_password.encode('utf-8'),
            hashed_password.encode('utf-8')
        )
    
    @staticmethod
    def hash(password: str) -> str:
        return bcrypt.hashpw(
            password.encode('utf-8'),
            bcrypt.gensalt()
        ).decode('utf-8')
```

Sources: [core/auth.py](core/auth.py#L25-L45)

### Token Lifecycle

**Creation** (`create_access_token`): Encodes a JWT with the `sub` (subject) claim set to the username and an `exp` (expiration) claim calculated from the configured `ACCESS_TOKEN_EXPIRE_MINUTES`.

**Verification** (`get_current_user`): Decodes the JWT using the shared secret, extracts the `sub` claim, then fetches the user from the in-memory cache or database.

**Token Refresh**: The `/auth/refresh` endpoint allows extending a session by issuing a new token without re-entering credentials, provided the current token is still valid.

Sources: [core/auth.py](core/auth.py#L14-L16), [core/auth.py](core/auth.py#L211-L230), [core/auth.py](core/auth.py#L233-L256), [apis/auth.py](apis/auth.py#L77-L86)

### Stateful Protection Mechanisms

The JWT layer includes three in-memory protection mechanisms, all managed within `core/auth.py`:

| Mechanism | Store | TTL | Behavior |
|-----------|-------|-----|----------|
| **User Cache** | `_user_cache` dict | 3600s (1h) | Caches `User` objects keyed by username and user ID; reduces database queries |
| **Login Rate Limiting** | `_login_attempts` dict | 1800s (30min) | Tracks failed attempts per username; locks after **5 failures** with remaining attempts communicated in error messages |
| **Password Reset Codes** | `_password_reset_codes` dict | 300s (5min) | Stores 6-digit numeric codes for password reset workflow |

A periodic cleanup function `_cleanup_expired_cache()` runs before every authentication operation to purge stale entries from all three stores.

Sources: [core/auth.py](core/auth.py#L49-L56), [core/auth.py](core/auth.py#L61-L98), [core/auth.py](core/auth.py#L200-L228)

### JWT Authentication Flow (User Login)

```mermaid
sequenceDiagram
    participant Client
    participant API as apis/auth.py
    participant Auth as core/auth.py
    participant DB as Database

    Client->>API: POST /auth/login (username, password)
    API->>Auth: authenticate_user()
    Auth->>Auth: Check login attempts (_login_attempts)
    alt Exceeded 5 failures
        Auth-->>API: HTTP 202 - Account locked
        API-->>Client: 401 Unauthorized
    else Within limit
        Auth->>DB: Query User by username
        DB-->>Auth: User record (password_hash)
        Auth->>Auth: bcrypt.checkpw(password, hash)
        alt Password match
            Auth->>Auth: Clear failed attempts
            Auth->>Auth: create_access_token({"sub": username})
            Auth-->>API: Token
            API-->>Client: {"access_token", "token_type", "expires_in"}
        else No match
            Auth->>Auth: Increment failed attempts
            Auth-->>API: HTTP 202 + remaining attempts
            API-->>Client: 401 Unauthorized
        end
    end
```

Sources: [core/auth.py](core/auth.py#L200-L228), [apis/auth.py](apis/auth.py#L48-L74)

---

## Layer 2: AK/SK Access Key Authentication (Programmatic)

### Key Generation & Storage

The AK/SK system provides machine-to-machine authentication for scripts, CI/CD pipelines, and external integrations.

**Key Format**:
- **Access Key (AK)**: Prefix `WK` + 32 URL-safe random characters (e.g., `WK_abc123...xyz`)
- **Secret Key (SK)**: Prefix `SK` + 32 URL-safe random characters (e.g., `SK_def456...uvw`)

**Security Properties**:
- Secret Key is **never stored in plaintext** — only its SHA-256 hash persists in the database
- The raw Secret Key is returned **exactly once** at creation time and cannot be recovered
- Each AK/SK pair is bound to a specific user and supports scoped permissions

Sources: [core/auth.py](core/auth.py#L101-L116), [core/auth.py](core/auth.py#L118-L122)

### AccessKey Database Model

```python
# core/models/access_key.py - Core fields
class AccessKey(Base):
    __tablename__ = 'access_keys'
    
    id: str          # UUID primary key
    user_id: str     # Foreign key to users table
    key: str         # AK value (unique, indexed)
    secret: str      # SK hash (SHA256)
    name: str        # Human-readable identifier
    description: str # Optional description
    permissions: str # JSON-encoded permission list
    is_active: bool  # Toggle to disable without deleting
    last_used_at: datetime  # Audit trail timestamp
    expires_at: datetime    # Optional expiration
    created_at: datetime
    updated_at: datetime

    def is_valid(self) -> bool:
        return self.is_active and not self.is_expired()
```

Sources: [core/models/access_key.py](core/models/access_key.py#L1-L30)

### AK Lifecycle Management

The complete AK lifecycle is managed through these operations:

```mermaid
stateDiagram-v2
    [*] --> Active: POST /auth/ak/create
    Active --> Deactivated: POST /auth/ak/{id}/deactivate
    Active --> Expired: expires_at reached (auto)
    Deactivated --> Active: PUT /auth/ak/{id} (is_active=true)
    Deactivated --> [*]: DELETE /auth/ak/{id}
    Expired --> [*]: DELETE /auth/ak/{id}
```

**AK Management API Endpoints** (all require JWT authentication):

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/auth/ak/create` | Create new AK/SK pair with name, description, permissions, expiration |
| `GET` | `/auth/ak/list` | List all AKs for the authenticated user |
| `PUT` | `/auth/ak/{ak_id}` | Update name, description, permissions, active status |
| `POST` | `/auth/ak/{ak_id}/deactivate` | Soft-disable without deleting the record |
| `DELETE` | `/auth/ak/{ak_id}` | Permanently remove the AK record |

Sources: [apis/auth.py](apis/auth.py#L106-L235)

### Creating an AK/SK Pair

The `create_ak()` function in `core/auth.py` orchestrates the full creation workflow:

1. Generates AK/SK using `secrets.token_urlsafe()` — cryptographically secure randomness
2. Hashes the SK with SHA-256 before storage
3. Serializes the permissions list as JSON
4. Calculates expiration timestamp if `expires_in_days` is provided
5. Commits to the database and returns the full record (with raw SK) **exactly once**

```python
# Simplified creation flow
def create_ak(user_id, name, permissions=None, description="", expires_in_days=None):
    access_key, secret_key = generate_access_key()
    hashed_secret = hash_secret_key(secret_key)
    
    ak = AccessKey(
        id=str(uuid4()), key=access_key, secret=hashed_secret,
        name=name, permissions=json.dumps(permissions or []),
        is_active=True, expires_at=expires_at
    )
    session.add(ak)
    session.commit()
    return {
        "key": access_key,      # Returned in plaintext
        "secret": secret_key,   # NEVER stored — returned once only
        # ... other fields
    }
```

Sources: [core/auth.py](core/auth.py#L272-L330)

### AK/SK Authentication Flow (API Request)

When an external service makes an API call using AK/SK, the credential is transmitted in the `Authorization` header:

```
Authorization: AK-SK WK_abc123:SK_def456
```

```mermaid
sequenceDiagram
    participant Ext as External Service
    participant API as API Endpoint
    participant Auth as core/auth.py
    participant DB as Database

    Ext->>API: GET /api/v1/wx/articles
    Note over Ext,API: Authorization: AK-SK WK_abc123:SK_def456

    API->>Auth: get_current_user_or_ak(request)
    Auth->>Auth: Parse "AK-SK " prefix
    Auth->>Auth: Split "WK_abc123:SK_def456"
    
    alt Cascade Node Check
        Auth->>DB: Query CascadeNode(api_key=WK_abc123)
        alt Node Found & Active
            DB-->>Auth: Node record + api_secret_hash
            Auth->>Auth: SHA256(SK) == api_secret_hash?
            alt Match
                Auth-->>API: node identity (auth_type: "cascade_node")
            end
        end
    end
    
    alt User AK Check
        Auth->>DB: Query AccessKey(key=WK_abc123, is_active=True)
        DB-->>Auth: AK record + secret_hash
        Auth->>Auth: AK expires_at valid?
        Auth->>Auth: SHA256(SK) == secret_hash?
        alt Valid
            Auth->>DB: Update last_used_at
            Auth->>Auth: Parse permissions JSON
            Auth->>DB: Query User by user_id
            DB-->>Auth: User record
            Auth-->>API: user identity (auth_type: "ak")
            API-->>Ext: 200 OK + Response
        else Invalid
            Auth-->>API: None
            API-->>Ext: 401 Unauthorized
        end
    end
```

Sources: [core/auth.py](core/auth.py#L399-L460), [core/auth.py](core/auth.py#L334-L396)

### Permission Model

AK/SK supports granular permission scoping through a JSON-encoded `permissions` field. When an AK is used:

1. If the AK has explicit permissions defined, those **override** the user's default permissions
2. If the AK has no permissions set (`[]`), the user's role-based permissions apply
3. The `requires_role()` decorator in `core/auth.py` can enforce minimum role requirements on specific endpoints

Permission strings follow a `resource:action` convention (e.g., `"article:read"`, `"article:sync"`).

Sources: [core/auth.py](core/auth.py#L258-L270), [core/auth.py](core/auth.py#L393-L396), [apis/auth.py](apis/auth.py#L106-L150)

---

## Layer 3: Cascade Node Authentication (Distributed Workers)

### Extended AK/SK for Node Identity

The Cascade System extends the AK/SK pattern to authenticate distributed parent and child nodes. Nodes use the same `AK-SK` header format but authenticate against the `cascade_nodes` table instead of `access_keys`.

```python
# core/models/cascade_node.py - Authentication fields
class CascadeNode(Base):
    __tablename__ = 'cascade_nodes'
    
    api_key: str          # Node's Access Key
    api_secret_hash: str  # SHA256 hash of Secret Key
    is_active: bool       # Node enable/disable toggle
```

### Authentication Priority in get_current_user_or_ak()

The universal authenticator tests cascade node credentials **before** user AK credentials, ensuring that node-to-node communication is recognized with the correct identity:

```
Authorization: AK-SK {node_api_key}:{node_api_secret}
  → CascadeNode lookup → node identity returned (auth_type: "cascade_node")
  → AccessKey lookup fallback → user identity returned (auth_type: "ak")
```

Sources: [core/auth.py](core/auth.py#L463-L520), [core/auth.py](core/auth.py#L619-L696)

---

## Password Reset Workflow

### Multi-Channel Verification Code System

The password reset feature provides a secure, notification-based verification flow:

```mermaid
sequenceDiagram
    participant User
    participant API as apis/auth.py
    participant Auth as core/auth.py
    participant Notice as jobs/notice.py
    participant Channels as Notification Channels

    User->>API: POST /auth/password/reset-request (username)
    API->>Auth: get_user(username)
    alt User Not Found
        API-->>User: "If user exists, code sent" (no info leak)
    else User Found
        Auth->>Auth: generate_reset_code() → 6-digit code
        Auth->>Auth: store in _password_reset_codes (5min TTL)
        Auth->>Notice: sys_notice(code)
        Notice->>Channels: Send via configured webhook
        Channels-->>User: Verification code (DingTalk/Feishu/WeChat/Bark)
        API-->>User: "Verification code sent"
    end

    User->>API: POST /auth/password/reset (username, code, new_password)
    API->>Auth: verify_reset_code(username, code)
    alt Code Valid (not expired, matches)
        Auth->>Auth: reset_user_password(username, new_password)
        Auth->>DB: Update password_hash, clear cache
        API-->>User: "Password reset successful"
    else Invalid/Expired
        API-->>User: 400 - Code invalid or expired
    end
```

The system checks for configured notification channels before sending and returns an informative error if none are configured:

```python
# Supported notification channels
notice_cfg.get('dingding', '')  # DingTalk
notice_cfg.get('feishu', '')    # Feishu/Lark
notice_cfg.get('wechat', '')    # WeChat Work
notice_cfg.get('custom', '')    # Custom webhook
notice_cfg.get('bark', '')      # Bark iOS app
```

Sources: [core/auth.py](core/auth.py#L698-L806), [apis/auth.py](apis/auth.py#L240-L345)

---

## API Endpoints Summary

All authentication endpoints are mounted under `/api/v1/wx/auth/`:

### JWT Authentication Endpoints

| Method | Path | Auth Required | Description |
|--------|------|---------------|-------------|
| `POST` | `/auth/login` | No | Username/password login, returns JWT |
| `POST` | `/auth/token` | No | Same as login (OAuth2-compatible form) |
| `POST` | `/auth/logout` | Yes | Invalidates current session (client-side) |
| `POST` | `/auth/refresh` | Yes | Extends token without re-authentication |
| `GET` | `/auth/verify` | Yes | Validates current token, returns user info |

### AK/SK Management Endpoints

| Method | Path | Auth Required | Description |
|--------|------|---------------|-------------|
| `POST` | `/auth/ak/create` | JWT | Create new AK/SK pair |
| `GET` | `/auth/ak/list` | JWT | List all AKs for user |
| `PUT` | `/auth/ak/{ak_id}` | JWT | Update AK properties |
| `POST` | `/auth/ak/{ak_id}/deactivate` | JWT | Soft-disable AK |
| `DELETE` | `/auth/ak/{ak_id}` | JWT | Permanently delete AK |

### Password Reset Endpoints

| Method | Path | Auth Required | Description |
|--------|------|---------------|-------------|
| `POST` | `/auth/password/reset-request` | No | Request verification code |
| `POST` | `/auth/password/reset` | No | Reset password with verification code |

Sources: [apis/auth.py](apis/auth.py#L1-L345), [web.py](web.py#L86-L104)

---

## Security Architecture & Best Practices

### Credential Storage Summary

| Credential | Storage Method | Reversible? | Location |
|------------|---------------|-------------|----------|
| User Password | bcrypt hash (salted) | No | `users.password_hash` |
| Secret Key (SK) | SHA-256 hash | No | `access_keys.secret` |
| JWT Secret | Plaintext config | Yes (necessary for HMAC) | `config.yaml` → `SECRET_KEY` env |
| Node Secret | SHA-256 hash | No | `cascade_nodes.api_secret_hash` |

### Key Security Properties

1. **Brute Force Protection**: In-memory login attempt tracking limits to 5 failures per 30-minute window per username
2. **Secret Key Irrecoverability**: SK is returned exactly once at creation; loss requires deletion and re-creation
3. **Audit Trail**: Each AK records `last_used_at` timestamp, enabling usage monitoring and unused key cleanup
4. **Permission Scoping**: AK permissions can be constrained independently of the user's role, supporting the principle of least privilege
5. **Expiration Enforcement**: AKs can be created with time-bound validity; expired keys are automatically rejected

Sources: [core/auth.py](core/auth.py#L49-L56), [core/auth.py](core/auth.py#L200-L228), [core/models/access_key.py](core/models/access_key.py#L27-L30)

---

## Usage Examples

### JWT Authentication (Python)

```python
import requests

# Step 1: Login to get token
login_resp = requests.post(
    "http://localhost:8001/api/v1/wx/auth/login",
    data={"username": "admin", "password": "your_password"}
)
token = login_resp.json()["data"]["access_token"]

# Step 2: Use token for API calls
headers = {"Authorization": f"Bearer {token}"}
response = requests.get(
    "http://localhost:8001/api/v1/wx/articles",
    headers=headers
)
```

### AK/SK Authentication (Python)

```python
import requests

# Use AK/SK directly (no login needed)
access_key = "WK_your_access_key_here"
secret_key = "SK_your_secret_key_here"

headers = {
    "Authorization": f"AK-SK {access_key}:{secret_key}"
}

response = requests.get(
    "http://localhost:8001/api/v1/wx/articles",
    headers=headers
)
```

### AK/SK Authentication (cURL)

```bash
curl -H "Authorization: AK-SK WK_your_key:SK_your_secret" \
     http://localhost:8001/api/v1/wx/articles
```

Sources: [docs/AK_Authentication_Guide.md](docs/AK_Authentication_Guide.md#L55-L97)

---

## Relationship to Other Systems

The authentication system integrates with several other subsystems:

- **[Configuration Management](7-configuration-management-yaml-with-environment-variable-injection)**: The `secret` and `token_expire_minutes` settings are sourced from `config.yaml` with environment variable injection
- **[Cascade System](15-cascade-system-parent-child-node-architecture-for-distributed-collection)**: Uses extended AK/SK authentication for node-to-node communication, verified by the same `get_current_user_or_ak()` authenticator
- **[REST API Layer](18-rest-api-layer-router-structure-and-endpoint-design)**: Most API endpoints in `apis/article.py`, `apis/tools.py`, `apis/filter_rule.py`, `apis/message_task.py` use `Depends(get_current_user_or_ak)` as their authentication dependency
- **[Notification System](19-notification-system-multi-channel-alerts-dingtalk-wechat-feishu-bark)**: The password reset flow dispatches verification codes through configured notification channels