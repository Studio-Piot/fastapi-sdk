"""Tests for ModelController.unique_fields."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest
import pytest_asyncio
from fastapi import HTTPException

from fastapi_sdk import ErrorCode, UniqueField
from fastapi_sdk.controllers import ModelController, OwnershipRule
from tests.models import BranchModel
from tests.schemas import BranchCreate, BranchUpdate


class Branch(ModelController):
    """Branch names are unique per parent."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [UniqueField("name", scope=["parent_id"])]


class GlobalBranch(ModelController):
    """Branch names are unique across all parents."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [UniqueField("name", message="Name taken")]


class StrictBranch(ModelController):
    """Exact comparison: no case folding, no whitespace normalisation."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [
        UniqueField("name", case_insensitive=False, normalise_whitespace=False)
    ]


class DeletedCountsBranch(ModelController):
    """Soft-deleted records still hold their name."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [UniqueField("name", include_deleted=True)]


class MultiFieldBranch(ModelController):
    """Several unique fields, including a non-string one."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [
        UniqueField("name"),
        UniqueField("reference"),
        UniqueField("number"),
    ]


def _branch_message(record: dict) -> str:
    if record.get("parent_type") == "BROKER":
        return "This firm already has an office with this name"
    return "This firm already has a branch with this name"


class MessageBranch(ModelController):
    """Message depends on the record."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    unique_fields = [UniqueField("name", scope=["parent_id"], message=_branch_message)]


class OwnedBranch(ModelController):
    """Branches are only visible to callers owning the parent."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate
    ownership_rule = OwnershipRule(claim_field="account_id", model_field="parent_id")
    unique_fields = [UniqueField("name")]


class PlainBranch(ModelController):
    """No unique fields."""

    model = BranchModel
    schema_create = BranchCreate
    schema_update = BranchUpdate


@pytest_asyncio.fixture(autouse=True)
async def clear_branches(db_engine):
    await db_engine.remove(BranchModel, {})
    yield
    await db_engine.remove(BranchModel, {})


async def _insert_raw(db_engine, **fields) -> BranchModel:
    """Save a record directly, bypassing the controller (legacy data)."""
    now = datetime.now(UTC)
    branch = BranchModel(created_at=now, updated_at=now, **fields)
    return await db_engine.save(branch)


def _assert_duplicate(exc: pytest.ExceptionInfo, field: str = "name", message=None):
    assert exc.value.status_code == 409
    assert (
        exc.value.detail["code"] == ErrorCode.DUPLICATE_VALUE.value == "DUPLICATE_VALUE"
    )
    assert exc.value.detail["field"] == field
    if message is not None:
        assert exc.value.detail["message"] == message


# ---------------------------------------------------------------- create


@pytest.mark.asyncio
async def test_create_duplicate_raises_409(db_engine):
    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    _assert_duplicate(exc, message="This name is already in use")


@pytest.mark.asyncio
async def test_create_duplicate_ignores_case_and_surrounding_spaces(db_engine):
    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).create({"parent_id": "p1", "name": "  LONDON "})
    _assert_duplicate(exc)


@pytest.mark.asyncio
async def test_create_regex_metacharacters_match_literally(db_engine):
    await GlobalBranch(db_engine).create({"parent_id": "p1", "name": "AxB (Ltd)"})
    # Would match "AxB (Ltd)" if "." and "*" were not escaped
    created = await GlobalBranch(db_engine).create(
        {"parent_id": "p1", "name": "A.B (Ltd)*"}
    )
    assert created.name == "A.B (Ltd)*"
    with pytest.raises(HTTPException) as exc:
        await GlobalBranch(db_engine).create({"parent_id": "p2", "name": "a.b (ltd)*"})
    _assert_duplicate(exc, message="Name taken")


@pytest.mark.asyncio
async def test_create_stores_normalised_value(db_engine):
    created = await Branch(db_engine).create(
        {"parent_id": "p1", "name": "  Smith   &  Co "}
    )
    assert created.name == "Smith & Co"
    stored = await db_engine.find_one(BranchModel, BranchModel.uuid == created.uuid)
    assert stored.name == "Smith & Co"


@pytest.mark.asyncio
async def test_create_conflicts_with_legacy_unnormalised_value(db_engine):
    await _insert_raw(db_engine, parent_id="p1", name="Smith  & Co")
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).create({"parent_id": "p1", "name": "smith & co"})
    _assert_duplicate(exc)


@pytest.mark.asyncio
async def test_create_checks_value_set_by_before_create(db_engine):
    class HookBranch(Branch):
        async def before_create(self, data_dict, claims=None):
            data_dict["name"] = "Fixed"
            return data_dict

    await Branch(db_engine).create({"parent_id": "p1", "name": "Fixed"})
    with pytest.raises(HTTPException):
        await HookBranch(db_engine).create({"parent_id": "p1", "name": "Other"})


@pytest.mark.asyncio
async def test_create_hook_override_without_super_cannot_skip_check(db_engine):
    class NoSuperBranch(Branch):
        async def before_create(self, data_dict, claims=None):
            return data_dict

        async def before_update(self, data_dict, claims=None):
            return data_dict

    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    with pytest.raises(HTTPException):
        await NoSuperBranch(db_engine).create({"parent_id": "p1", "name": "London"})


# ----------------------------------------------------------------- scope


@pytest.mark.asyncio
async def test_scope_allows_same_name_under_other_parent(db_engine):
    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    other = await Branch(db_engine).create({"parent_id": "p2", "name": "London"})
    assert other.name == "London"


@pytest.mark.asyncio
async def test_scope_rejects_same_name_under_same_parent(db_engine):
    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    await Branch(db_engine).create({"parent_id": "p2", "name": "London"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).create({"parent_id": "p2", "name": "london"})
    _assert_duplicate(exc)


# ---------------------------------------------------------- soft deletes


@pytest.mark.asyncio
async def test_soft_deleted_duplicates_are_ignored_by_default(db_engine):
    first = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    await Branch(db_engine).delete(first.uuid)
    second = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    assert second.name == "London"


@pytest.mark.asyncio
async def test_soft_deleted_duplicates_count_with_include_deleted(db_engine):
    first = await DeletedCountsBranch(db_engine).create(
        {"parent_id": "p1", "name": "London"}
    )
    await DeletedCountsBranch(db_engine).delete(first.uuid)
    with pytest.raises(HTTPException) as exc:
        await DeletedCountsBranch(db_engine).create(
            {"parent_id": "p1", "name": "London"}
        )
    _assert_duplicate(exc)


# ---------------------------------------------------------------- update


@pytest.mark.asyncio
async def test_update_rename_to_taken_name_raises_409(db_engine):
    await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    paris = await Branch(db_engine).create({"parent_id": "p1", "name": "Paris"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).update(paris.uuid, {"name": " london "})
    _assert_duplicate(exc)
    stored = await db_engine.find_one(BranchModel, BranchModel.uuid == paris.uuid)
    assert stored.name == "Paris"


@pytest.mark.asyncio
async def test_update_own_name_in_different_case_is_allowed(db_engine):
    london = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    updated = await Branch(db_engine).update(london.uuid, {"name": "  LONDON  "})
    assert updated.name == "LONDON"


@pytest.mark.asyncio
async def test_update_unchanged_value_with_existing_duplicate_is_allowed(db_engine):
    a = await _insert_raw(db_engine, parent_id="p1", name="London")
    await _insert_raw(db_engine, parent_id="p1", name="London")
    updated = await Branch(db_engine).update(
        a.uuid, {"name": "London", "reference": "R1"}
    )
    assert updated.reference == "R1"
    # Omitting the unique field altogether is allowed too
    updated = await Branch(db_engine).update(a.uuid, {"reference": "R2"})
    assert updated.reference == "R2"


@pytest.mark.asyncio
async def test_update_moving_to_scope_where_name_is_taken_raises_409(db_engine):
    await Branch(db_engine).create({"parent_id": "p2", "name": "London"})
    moving = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).update(moving.uuid, {"parent_id": "p2"})
    _assert_duplicate(exc)


@pytest.mark.asyncio
async def test_update_moving_to_free_scope_is_allowed(db_engine):
    moving = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    updated = await Branch(db_engine).update(moving.uuid, {"parent_id": "p3"})
    assert updated.parent_id == "p3"


@pytest.mark.asyncio
async def test_update_normalises_whitespace(db_engine):
    london = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    updated = await Branch(db_engine).update(london.uuid, {"name": " Smith   &  Co "})
    assert updated.name == "Smith & Co"


@pytest.mark.asyncio
async def test_update_invisible_record_returns_none_before_any_unique_query(
    db_engine,
):
    record = await _insert_raw(db_engine, parent_id="acc_1", name="London")
    controller = OwnedBranch(db_engine)
    with patch.object(
        OwnedBranch, "_find_unique_conflict", wraps=controller._find_unique_conflict
    ) as spy:
        result = await controller.update(
            record.uuid, {"name": "Paris"}, claims={"account_id": "acc_other"}
        )
    assert result is None
    spy.assert_not_called()


# -------------------------------------------------------------- undelete


@pytest.mark.asyncio
async def test_undelete_when_name_taken_raises_409_and_stays_deleted(db_engine):
    first = await Branch(db_engine).create({"parent_id": "p1", "name": "London"})
    await Branch(db_engine).delete(first.uuid)
    await Branch(db_engine).create({"parent_id": "p1", "name": "london"})
    with pytest.raises(HTTPException) as exc:
        await Branch(db_engine).undelete(first.uuid)
    _assert_duplicate(exc)
    stored = await db_engine.find_one(BranchModel, BranchModel.uuid == first.uuid)
    assert stored.deleted is True


@pytest.mark.asyncio
async def test_undelete_when_name_free_succeeds(db_engine):
    first = await DeletedCountsBranch(db_engine).create(
        {"parent_id": "p1", "name": "London"}
    )
    await DeletedCountsBranch(db_engine).delete(first.uuid)
    # include_deleted=True: the record must not conflict with itself
    restored = await DeletedCountsBranch(db_engine).undelete(first.uuid)
    assert restored.deleted is False


# ----------------------------------------------------------------- misc


@pytest.mark.asyncio
async def test_none_and_blank_values_are_not_checked(db_engine):
    await MultiFieldBranch(db_engine).create({"parent_id": "p1", "name": None})
    await MultiFieldBranch(db_engine).create({"parent_id": "p1", "name": None})
    await MultiFieldBranch(db_engine).create(
        {"parent_id": "p1", "name": "", "reference": "  "}
    )
    await MultiFieldBranch(db_engine).create(
        {"parent_id": "p1", "name": "", "reference": "  "}
    )


@pytest.mark.asyncio
async def test_other_fields_and_non_string_values(db_engine):
    await MultiFieldBranch(db_engine).create(
        {"parent_id": "p1", "name": "A", "reference": "REF-1", "number": 7}
    )
    with pytest.raises(HTTPException) as exc:
        await MultiFieldBranch(db_engine).create(
            {"parent_id": "p1", "name": "B", "reference": "ref-1"}
        )
    _assert_duplicate(
        exc, field="reference", message="This reference is already in use"
    )
    with pytest.raises(HTTPException) as exc:
        await MultiFieldBranch(db_engine).create(
            {"parent_id": "p1", "name": "C", "number": 7}
        )
    _assert_duplicate(exc, field="number")
    await MultiFieldBranch(db_engine).create(
        {"parent_id": "p1", "name": "D", "number": 8}
    )


@pytest.mark.asyncio
async def test_first_conflicting_field_in_declaration_order_wins(db_engine):
    await MultiFieldBranch(db_engine).create(
        {"parent_id": "p1", "name": "A", "reference": "REF-1"}
    )
    with pytest.raises(HTTPException) as exc:
        await MultiFieldBranch(db_engine).create(
            {"parent_id": "p1", "name": "A", "reference": "REF-1"}
        )
    _assert_duplicate(exc, field="name")


@pytest.mark.asyncio
async def test_callable_message_receives_merged_record(db_engine):
    await MessageBranch(db_engine).create(
        {"parent_id": "p1", "parent_type": "BROKER", "name": "London"}
    )
    with pytest.raises(HTTPException) as exc:
        await MessageBranch(db_engine).create(
            {"parent_id": "p1", "parent_type": "BROKER", "name": "London"}
        )
    _assert_duplicate(exc, message="This firm already has an office with this name")

    paris = await MessageBranch(db_engine).create(
        {"parent_id": "p1", "parent_type": "BROKER", "name": "Paris"}
    )
    # parent_type is not in the update payload: it must come from the stored record
    with pytest.raises(HTTPException) as exc:
        await MessageBranch(db_engine).update(paris.uuid, {"name": "London"})
    _assert_duplicate(exc, message="This firm already has an office with this name")

    await MessageBranch(db_engine).create({"parent_id": "p2", "name": "London"})
    with pytest.raises(HTTPException) as exc:
        await MessageBranch(db_engine).create({"parent_id": "p2", "name": "London"})
    _assert_duplicate(exc, message="This firm already has a branch with this name")


@pytest.mark.asyncio
async def test_case_sensitive_and_whitespace_sensitive_options(db_engine):
    await StrictBranch(db_engine).create({"parent_id": "p1", "name": "London"})
    # Different case is allowed
    await StrictBranch(db_engine).create({"parent_id": "p1", "name": "london"})
    # Whitespace is kept as submitted and compared exactly
    padded = await StrictBranch(db_engine).create(
        {"parent_id": "p1", "name": " London "}
    )
    assert padded.name == " London "
    with pytest.raises(HTTPException) as exc:
        await StrictBranch(db_engine).create({"parent_id": "p1", "name": "London"})
    _assert_duplicate(exc)


@pytest.mark.asyncio
async def test_controller_without_unique_fields_runs_no_unique_queries(db_engine):
    controller = PlainBranch(db_engine)
    with patch.object(
        PlainBranch, "_find_unique_conflict", wraps=controller._find_unique_conflict
    ) as spy:
        a = await controller.create({"parent_id": "p1", "name": "London"})
        await controller.create({"parent_id": "p1", "name": "London"})
        await controller.update(a.uuid, {"name": "Paris"})
        await controller.delete(a.uuid)
        await controller.undelete(a.uuid)
    spy.assert_not_called()


def test_unique_fields_default_is_empty():
    assert ModelController.unique_fields == []
