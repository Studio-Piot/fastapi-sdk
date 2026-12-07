# Middlewares

This document describes the middleware components available in the FastAPI SDK.

## Authentication Middleware

The `AuthMiddleware` provides JWT token validation and authentication for your FastAPI application.

### Features

- JWT token validation from Authorization header
- Public route support with glob pattern matching
- Environment-specific key handling
- Automatic claims attachment to request state

### Setup

```python
from fastapi import FastAPI
from fastapi_sdk.middleware.auth import AuthMiddleware

app = FastAPI()

# Define public routes that don't require authentication
public_routes = [
    "/health",
    "/docs",
    "/openapi.json",
    "/auth/*"  # All routes under /auth/
]

# Add the middleware
app.add_middleware(
    AuthMiddleware,
    public_routes=public_routes,
    auth_issuer="https://your-auth-server.com",
    auth_client_id="your-client-id",
    env="production",  # or "development", "test"
    # Optional: test keys for test environment
    test_private_key_path="path/to/private.key",
    test_public_key_path="path/to/public.key"
)
```

### Configuration

The middleware accepts the following parameters:

- `public_routes`: List of routes that don't require authentication
  - Supports glob patterns (e.g., `/auth/*`, `/public/**`)
  - Patterns are converted to regex for matching
- `auth_issuer`: The issuer of the JWT tokens
- `auth_client_id`: The client ID for authentication
- `env`: The environment name ("production", "development", "test")
- `test_private_key_path`: Path to private key for test environment
- `test_public_key_path`: Path to public key for test environment

### Usage

1. **Public Routes**
   - Define routes that don't require authentication
   - Use glob patterns for flexible matching
   - Example: `/health`, `/docs`, `/auth/*`

2. **Protected Routes**
   - All routes not in `public_routes` require authentication
   - Requests must include a valid JWT token
   - Token must be in the format: `Bearer <token>`

3. **Accessing Claims**
   - Validated claims are attached to `request.state.claims`
   - Access in your route handlers:
   ```python
   @app.get("/protected")
   async def protected_route(request: Request):
       claims = request.state.claims
       return {"user_id": claims["sub"]}
   ```

### Claims helpers

`request.state.claims` is the decoded token payload — a plain dict. Reading
identity out of it directly works, but `claims["sub"]` raises when the claim is
absent, and building a display name means repeating the same first/last/email
juggling in every project.

`fastapi_sdk.utils.claims` provides that as two helpers:

```python
from fastapi_sdk.utils.claims import claims_user_id, claims_user_name

claims_user_id(claims)    # "usr_RiuPvVqisD", or "" when absent
claims_user_name(claims)  # "Ada Lovelace", falling back to the email, then ""
```

| Helper | Reads | Returns |
|---|---|---|
| `claims_user_id` | `sub` | The user id, or `""` |
| `claims_user_name` | `user_first_name`, `user_last_name`, `user_email` | First and last joined; the email when neither is present; otherwise `""` |

**Neither helper raises**, and both accept `None`. That is deliberate: the usual
call site is a controller hook stamping who did something onto a record, and a
missing claim should leave a blank name rather than abort the write.

```python
from fastapi_sdk.utils.claims import claims_user_id, claims_user_name


class TaskController(ModelController):
    """Records who created each task."""

    async def before_create(
        self, data_dict: dict, claims: Optional[dict] = None
    ) -> dict:
        data_dict["created_by_id"] = claims_user_id(claims)
        data_dict["created_by_name"] = claims_user_name(claims)
        return data_dict
```

Storing the name alongside the id keeps an audit trail readable without a join
or a call back to the auth provider. It is a snapshot: it records the name as it
was when the action happened, and does not follow later changes to it.

### Error Handling

The middleware returns appropriate error responses:

- 401 Unauthorized:
  - Missing Authorization header
  - Invalid token format
  - Invalid or expired token
  - Invalid token signature

## Secure Middleware

The `EnforceHTTPSMiddleware` ensures secure communication by enforcing HTTPS in production environments.

### Features

- Automatic HTTPS redirection in production
- Environment-aware behavior
- X-Forwarded-Proto header support
- No redirection in development

### Setup

```python
from fastapi import FastAPI
from fastapi_sdk.middleware.secure import EnforceHTTPSMiddleware

app = FastAPI()

# Add the middleware
app.add_middleware(
    EnforceHTTPSMiddleware,
    env="production"  # or "development"
)
```

### Configuration

The middleware accepts the following parameters:

- `env`: The environment name
  - "production": Enforces HTTPS
  - "development": No HTTPS enforcement
- `enforce` (optional): turns enforcement on (`True`) or off (`False`) whatever `env` is. Leave it as `None` (the default) to keep the `env == "production"` rule. Use it for environments such as staging:

```python
app.add_middleware(
    EnforceHTTPSMiddleware,
    env=settings.ENVIRONMENT,
    enforce=settings.ENVIRONMENT not in ("development", "test"),
)
```

### Behavior

1. **Production Environment**
   - Redirects HTTP requests to HTTPS
   - Uses 307 Temporary Redirect
   - Preserves original URL path and query parameters
   - Checks X-Forwarded-Proto header

2. **Development Environment**
   - No HTTPS enforcement
   - Allows both HTTP and HTTPS
   - Useful for local development

### Usage with Settings

```python
from fastapi import FastAPI
from fastapi_sdk.middleware.secure import EnforceHTTPSMiddleware
from your_app.config import settings

app = FastAPI()

# Add middleware using environment from settings
app.add_middleware(
    EnforceHTTPSMiddleware,
    env=settings.ENVIRONMENT
)
```

### Best Practices

1. **Always use in production**
   - Ensures secure communication
   - Protects against man-in-the-middle attacks
   - Required for compliance standards

2. **Development setup**
   - Disable in development for easier testing
   - Use environment variables to control behavior
   - Consider using a reverse proxy for local HTTPS

3. **Deployment considerations**
   - Ensure your hosting provider supports HTTPS
   - Configure SSL certificates properly
   - Set up proper X-Forwarded-Proto headers in your proxy

## Security Headers Middleware

The `SecurityHeadersMiddleware` adds best-practice HTTP security headers to every response, including error responses returned by other middlewares (such as a 401 from `AuthMiddleware`) and streaming responses.

### Headers

By default it sets:

| Header | Value |
| --- | --- |
| `Strict-Transport-Security` | `max-age=63072000; includeSubDomains` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Content-Security-Policy` | `default-src 'none'; frame-ancestors 'none'` |
| `Cache-Control` | `no-store` |

The defaults suit a JSON API. They are available as `DEFAULT_SECURITY_HEADERS` in `fastapi_sdk.middleware.secure`.

A header the response already has is never overwritten, so a route can still set its own `Cache-Control` or `Content-Security-Policy`.

### Setup

Register it **last**, so it runs outermost and also covers responses returned by the other middlewares:

```python
from fastapi import FastAPI
from fastapi_sdk.middleware.auth import AuthMiddleware
from fastapi_sdk.middleware.secure import EnforceHTTPSMiddleware, SecurityHeadersMiddleware

app = FastAPI()

app.add_middleware(AuthMiddleware, ...)
app.add_middleware(EnforceHTTPSMiddleware, env=settings.ENVIRONMENT)
# Added last so it runs outermost
app.add_middleware(SecurityHeadersMiddleware)
```

### Configuration

- `headers`: headers merged over the defaults (names are case-insensitive). A value of `None` removes a default.
- `csp_exempt_paths`: path prefixes that get no `Content-Security-Policy`. Defaults to `("/docs", "/redoc")`, because Swagger UI and ReDoc load scripts from a CDN.
- `csp_exempt_content_types`: response content types that get no `Content-Security-Policy`, matched as a prefix and ignoring parameters such as `charset`. Empty by default.

### Example: a PDF service

PDFs opened in the browser's viewer need no CSP:

```python
app.add_middleware(
    SecurityHeadersMiddleware,
    csp_exempt_content_types=("application/pdf",),
)
```

### Example: overriding headers

```python
app.add_middleware(
    SecurityHeadersMiddleware,
    headers={
        "X-Frame-Options": "SAMEORIGIN",  # allow framing by the same origin
        "Cache-Control": None,  # let responses be cached
        "Permissions-Policy": "camera=(), microphone=()",  # add a header
    },
)
```

### Behavior

- Applies to HTTP responses only; lifespan and websocket connections pass through untouched.
- Applies to every status code, including redirects, 4xx and 5xx responses.
