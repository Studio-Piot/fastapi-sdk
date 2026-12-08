# Unique Fields in fastapi-sdk

**Date:** 2026-12-08
**Status:** Approved (design): whitespace collapsing and version 0.15.0 confirmed 2026-12-08
**Scope:** `fastapi-sdk` (new feature, minor release 0.15.0), then `stamp-api` (first adopter: replaces its `UniqueNameMixin`)

## Goal

Let any `ModelController` declare fields that must be unique, so create, update and undelete reject duplicates with a 409. This replaces stamp-api's `UniqueNameMixin` (pen test 6.5, PR #129) with a generic, declarative SDK feature that other projects can reuse.

## Background

PR #129 added `api/utils/unique_name.py` to stamp-api:

- `ensure_unique_name(engine, model, name, scope, exclude_uuid, message)` runs one Mongo `find_one` with an anchored, escaped, case-insensitive regex that allows surrounding whitespace. It ignores soft-deleted records and excludes the record being edited. A match raises `HTTPException(409, detail=message)`.
- `UniqueNameMixin` is put before `ModelController` in the bases.
  - Create: it hooks `before_create`, trims `name`, then checks it.
  - Update: it overrides `update`, because `before_update(data_dict, claims)` gets no uuid and no existing record. It calls `self.get(uuid, claims)` first, so a record the caller can't see still returns `None` (404). It checks only when the name really changes, ignoring case and spaces, so a record that already has a duplicate name can still be saved unchanged.
  - Subclasses set `duplicate_name_message`, and can override `unique_name_scope(record)` and `duplicate_name_message_for(record)`.
- It is used by `Account`, `Conveyancer`, `Broker`, `TaxAdvisor` and `Branch`. `Branch` is scoped by `parent_id`, and its message says "office" when `parent_type` is BROKER.

Nothing in the mixin is stamp-specific. It relies only on `self.db_engine`, `self.model`, the SDK's `deleted` flag and `HTTPException`.

Gaps in the current version:

- **Undelete.** `ModelController.undelete` sets `deleted = False` with no check. If a record is soft-deleted, its name is reused, and the first record is then restored, there are two records with the same name.
- **Only `name`.** Emails, references and slugs need the same behaviour.
- **Hook gap.** `before_update` can't do checks that need the existing record, which is why the mixin has to override `update`.
- **Error body.** The error has no machine-readable code or field; `detail` is a plain string.

The SDK's `register_exception_handlers` already maps `HTTPException.detail = {"code", "message", "field"}` to the error envelope, so field-level errors need no handler changes.

## Decisions

- **Declarative config.** The setting is on the controller, in the style of `OwnershipRule`: `unique_fields: list[UniqueField] = []`. An empty list means no behaviour change for existing controllers.
- **The check lives in `ModelController`.** It runs inside `create`, `update` and `undelete`, not in the user-overridable hooks. A subclass that overrides `before_create` or `before_update` without calling `super()` can't skip it by accident.
- **Order of steps.**
  - Create: schema validation → `_verify_ownership` → embedded-list conversion → `before_create` → uniqueness check → save. Running after `before_create` means values the hook derives or normalises are the ones checked.
  - Update: `get` (access control, 404) → schema validation → `before_update` → uniqueness check → save.
- **Comparison.** Each field sets `case_insensitive` (default `True`) and `normalise_whitespace` (default `True`).
  - With `normalise_whitespace`, the stored value is trimmed, and every run of internal whitespace becomes a single space, on create and update. `"  Smith   &  Co "` is stored as `"Smith & Co"`.
  - The query matches legacy values that were stored before normalisation: it allows surrounding whitespace, and each space in the normalised value matches one or more whitespace characters (`\s+`). `"Smith  & Co"` already in the database therefore conflicts with a new `"smith & co"`.
  - This goes further than #129, which only trimmed. Stamp's 409 cases still pass, and names that differ only in internal spacing now count as duplicates too.
  - The query is an anchored, `re.escape`d regex, with option `i` when case-insensitive.
  - Non-string values (ints, ShortUUIDs used as references) are matched by plain equality.
  - `None` and empty strings are never checked, so optional fields can be left blank on many records.
- **Unchanged values pass.** On update, the field is checked only when the submitted value differs from the stored one under the same comparison rules. This keeps existing duplicates editable, which stamp's tests rely on.
- **Scope.** `scope: list[str]` names model fields that must also match, such as `["parent_id"]`. Each scope value comes from the merged record: the submitted data on create, and the existing record overlaid with the update data on update. If a scope field changes, for example a branch moved to another firm, the value is re-checked in the new scope even if it hasn't changed.
- **Soft-deleted records.**
  - They are ignored by default (`include_deleted=False`), so a name can be reused after deletion.
  - `undelete` runs the check for every unique field, excluding the record itself, and raises the same 409 if its values are now taken.
  - Opting in with `include_deleted=True` makes deleted records count too.
- **Error.** `HTTPException(409, detail={"code": "DUPLICATE_VALUE", "message": <message>, "field": <field>})`.
  - Adds `ErrorCode.DUPLICATE_VALUE = "DUPLICATE_VALUE"` under the Resources group.
  - `message` is a string, or a callable `(record: dict) -> str` for messages that depend on the record (stamp's branch/office wording).
  - The default message is `"This <field> is already in use"`.
- **No unique index.** This is an app-level check, documented as best-effort: two simultaneous requests can both pass. A partial unique index can't express case-insensitive matching combined with soft delete in Mongo without a stored normalised field, so that is left out (see Out of scope).
- **One query per changed field.** Fields are checked in declaration order, and the first conflict wins. There's no batching; the lists are short.
- **Breaking changes.** None. `before_update`'s signature stays as it is.

## Design

### API (`fastapi_sdk/controllers/model.py`)

```python
class UniqueField:
    """A model field whose value must be unique among non-deleted records."""

    def __init__(
        self,
        field: str,
        *,
        scope: list[str] | None = None,
        case_insensitive: bool = True,
        normalise_whitespace: bool = True,
        include_deleted: bool = False,
        message: str | Callable[[dict], str] | None = None,
    ): ...

class ModelController(...):
    unique_fields: list[UniqueField] = []
```

Usage, which is how stamp-api would declare it:

```python
class Account(ModelController):
    unique_fields = [UniqueField("name", message="An account with this name already exists")]

def _branch_message(record: dict) -> str:
    if record.get("parent_type") in (BranchParentType.BROKER, BranchParentType.BROKER.value):
        return "This firm already has an office with this name"
    return "This firm already has a branch with this name"

class Branch(ModelController):
    unique_fields = [UniqueField("name", scope=["parent_id"], message=_branch_message)]
```

### Internals

- `_normalise_unique_values(data_dict)`: for each `UniqueField` with `normalise_whitespace=True` and a string value in `data_dict`, store the normalised value (`" ".join(value.split())`). Called in `create` after `before_create`, and in `update` after `before_update`.
- `_unique_query(uf, value, record, exclude_uuid)`: returns `{field: <regex or value>, **{s: record.get(s) for s in scope}, "deleted": {"$ne": True}?, "uuid": {"$ne": exclude_uuid}?}`.
- `async _ensure_unique(record, *, exclude_uuid=None, existing=None)`:
  - For each `UniqueField`, skip it if the value is `None` or blank.
  - When `existing` is given, also skip it if the value is the same as the existing value (under the field's comparison rules) and no scope field changed.
  - Otherwise run `find_one(query, {"_id": 1})` on `self.db_engine.get_collection(self.model)`, and raise 409 on a match.
- `create`: `_normalise_unique_values` then `await self._ensure_unique(data_dict)`.
- `update`: `merged = {**existing.model_dump(), **data_dict}`; `await self._ensure_unique(merged, exclude_uuid=uuid, existing=existing.model_dump())`. Only fields present in `data_dict`, or whose scope fields are in it, can trigger a check.
- `undelete`: before saving, `await self._ensure_unique(model.model_dump(), exclude_uuid=uuid)`.
- Shared helpers (`normalise`, `same_value`, `value_query`) live in `fastapi_sdk/utils/unique.py` and are exported, so projects can reuse them in reports. For example, stamp's `duplicate_names_service` could use `same_value` for grouping.

### Routes (`fastapi_sdk/controllers/route.py`)

No changes. 409s raised by the controller go through the existing exception handler. `RouteController` has no undelete route today; any project that calls `undelete` from a custom route gets the 409 the same way.

### Documentation

- README: add a "Unique fields" section covering the options, the default message, `DUPLICATE_VALUE`, the race-condition caveat and the undelete behaviour.
- CHANGELOG: minor version bump (0.15.0).
- Update the `developer:controllers` skill (Studio Piot plugin) so new projects use `unique_fields` instead of hand-written checks.

## Testing (fastapi-sdk)

Unit tests on a test model with a `name` and a `parent_id`:

- Create:
  - A duplicate name gets a 409 with `code` `DUPLICATE_VALUE` and `field` `name`.
  - Different case or surrounding spaces still count as a duplicate.
  - Regex metacharacters in the name (`A.B (Ltd)*`) match only literally.
  - The stored value is trimmed.
- Scope: the same name under a different `parent_id` is allowed; under the same `parent_id`, it gets a 409.
- Soft-deleted duplicates are ignored by default and counted with `include_deleted=True`.
- Update:
  - A rename to a taken name gets a 409.
  - A rename to the record's own name in different case is allowed.
  - Saving an unchanged value when a duplicate already exists is allowed.
  - Moving to a scope where the name is taken gets a 409.
  - An update by a caller who can't see the record returns `None` (404) before any uniqueness query runs.
- Undelete: restoring a record whose name was taken meanwhile gets a 409, and the record stays deleted.
- `None` and blank values are skipped.
- A callable `message` receives the merged record.
- Internal whitespace: `"Smith   &  Co"` is stored as `"Smith & Co"`, and a legacy record with `"Smith  & Co"` (stored before normalisation) conflicts with a new `"smith & co"`.
- `case_insensitive=False` and `normalise_whitespace=False` behave as documented.
- A controller with no `unique_fields` runs no extra queries (assert with a spy on `find_one`).

## stamp-api adoption (follow-up PR after the SDK release)

1. Bump `fastapi-sdk` to the release with `unique_fields`.
2. Replace `UniqueNameMixin` in `Account`, `Conveyancer`, `Broker`, `TaxAdvisor` and `Branch` with `unique_fields` declarations, keeping the exact messages from #129.
3. Delete `api/utils/unique_name.py` and `tests/unit/test_unique_name_unit.py`. Their cases are covered by the SDK's tests.
4. Keep `tests/api/test_unique_names_api.py` unchanged. It checks the 409 status, the envelope and the messages, and must pass as it is. Add one case for internal whitespace (`"Smith  &  Co"` vs an existing `"Smith & Co"` returns 409).
5. Add an API test that the error now includes `field: "name"` and `code: "DUPLICATE_VALUE"`. Neither the SDK's `RouteController` nor stamp exposes an undelete route, so the undelete 409 is tested at controller level only (a unit test in stamp is optional, since the SDK covers it).
6. `api/services/duplicate_names_service.py` and `scripts/report_duplicate_names.py` stay, and switch to the SDK's `same_value` helper. The report then also groups names that differ only in internal spacing. Re-run it on staging and production before switching, because those pairs will start returning 409 when renamed to each other (saving an unchanged name still works).

The frontend (`stamp`) already shows `errors[0].message`. The new `field` lets forms attach the error to the name input; that is optional and not part of this work.

## Out of scope

- Database-level uniqueness (unique or partial indexes, or a stored normalised field). This could come later if races become a real problem.
- Compound uniqueness across several value fields (for example first name + last name). `scope` covers the parent-scoped case only.
- Pre-flight "is this name available?" endpoints.
- Changing `before_update`'s signature.

## Decisions log

None. Internal whitespace is collapsed (decided 2026-12-08) and the release is 0.15.0.
