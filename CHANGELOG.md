# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.15.0] - 2026-12-08

### Added

- `ModelController.unique_fields` declares fields whose values must be unique, with `UniqueField(field, scope=..., case_insensitive=..., normalise_whitespace=..., include_deleted=..., message=...)`. `create`, `update` and `undelete` raise a 409 with `code` `DUPLICATE_VALUE` and the conflicting `field`. By default, comparison ignores case and whitespace, soft-deleted records are ignored, and string values are stored trimmed with internal whitespace collapsed. Updates only re-check a value when it, or its scope, changes. `undelete` now raises the 409 when a value was taken while the record was deleted. This is an application-level check, not a database index. See `docs/model_controller.md`.
- `ErrorCode.DUPLICATE_VALUE`.
- `fastapi_sdk.utils.unique` helpers: `normalise`, `same_value`, `value_query` and `is_blank`.

## [0.14.0] - 2026-12-07

### Added

- `EnforceHTTPSMiddleware` takes an optional `enforce` argument. `True` redirects plain HTTP to HTTPS (307) whatever `env` is, for example on staging; `False` never redirects. The default, `None`, keeps the existing rule (enforce only when `env == "production"`). See `docs/middlewares.md`.

## [0.13.0] - 2026-11-23

### Added

- `SecurityHeadersMiddleware` in `fastapi_sdk.middleware.secure` adds best-practice security headers (HSTS, `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Content-Security-Policy` and `Cache-Control`) to every HTTP response, including streaming responses and responses from other middlewares. It never overwrites a header the response already has. Defaults can be overridden or removed with `headers`, and the CSP can be skipped for some paths (`/docs` and `/redoc` by default) or content types such as `application/pdf`. See `docs/middlewares.md`.

## [0.12.19] - 2026-09-29

### Fixed

- A rejected file upload (400, 409 or 422) no longer crashes with `Object of type UploadFile is not JSON serializable`. Uploaded files are echoed in `data` as their filename. The check matched `fastapi.UploadFile`, but the form parser creates Starlette's `UploadFile`, its parent class.

## [0.12.18] - 2026-09-29

### Fixed

- An `HTTPException` with status 400, 409 or 422 raised during a POST, PUT or PATCH now returns the submitted payload in `data`, as validation errors already did. This covers errors raised from controller hooks. Other statuses and methods still return `data: null`.

## [0.12.17] - 2026-09-29

### Added

- `register_exception_handlers(app, debug=True)` logs every error response (method, path, status, JSON body) to the `fastapi_sdk.errors` logger.
- The debug log masks sensitive values (`password`, `secret`, `token`, `api_key`, `card_number`, `cvv`, `cvc`, including nested keys) as `"***"`. Responses are not masked. The list is set through `register_exception_handlers(app, sensitive_fields=...)`.

### Fixed

- 422 responses now return the submitted payload in `data` when a controller raises a pydantic `ValidationError`. Previously `data` was `null`.
- Form submissions that fail validation now return a 422 with the form fields in `data`. Previously they caused a 500 because `FormData` is not JSON serializable.

## [0.12.16] - 2026-09-26

### Added

- `configure_role_permissions` maps a role to a fixed permission list. `require_permission` and `require_combined_permission` both consult it. `superuser` still grants every permission. Token claims are left unchanged.

## [0.12.15] - 2026-08-18

### Fixed

- `meta.timestamp` in the response envelope now uses `datetime_now_sec`, matching the second precision of record timestamps. It no longer carries microseconds. Use `meta.request_id` if you relied on it for sub-second ordering or uniqueness.

## [0.12.14] - 2026-08-18

### Added

- `fastapi_sdk.utils.claims` with `claims_user_id` (reads `sub`) and `claims_user_name` (first and last name, falling back to email). Both accept `None` and return `""` instead of raising when claims are missing.

## [0.12.13] - 2026-08-05

### Changed

- Replaced deprecated `authlib.jose` with `joserfc` for JWT encode/decode to clear Authlib deprecation warnings

## [0.12.12] - 2026-07-23

### Changed

- Clarified models vs schemas in docs: `schemas.md` is the canonical schema guide; `route_controller.md` links to it and no longer duplicates schema definitions

## [0.12.11] - 2026-07-23

### Changed

- Reorganised README documentation links to cover all docs under `docs/`, using absolute GitHub URLs so they work on PyPI

## [0.12.10] - 2026-07-23

### Added

- Exception handler for Pydantic `ValidationError`, using the same 422 response format as `RequestValidationError`
