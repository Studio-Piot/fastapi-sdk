"""Controller module for crud operations."""

import warnings
from enum import Enum
from typing import Any, Callable, Dict, Generic, List, Optional, Type, TypeVar, Union

from fastapi import HTTPException
from odmantic import AIOEngine, EmbeddedModel, Model
from pydantic import BaseModel
from typing_extensions import TypedDict

from fastapi_sdk.utils.constants import ErrorCode
from fastapi_sdk.utils.schema import datetime_now_sec
from fastapi_sdk.utils.unique import is_blank, normalise, same_value, value_query

ModelT = TypeVar("ModelT", bound=Model)
SchemaCreateT = TypeVar("SchemaCreateT", bound=BaseModel)
SchemaUpdateT = TypeVar("SchemaUpdateT", bound=BaseModel)


class ModelListResult(TypedDict, Generic[ModelT]):
    items: List[ModelT]
    total: int
    page: int
    pages: int
    size: int


class OwnershipRule:
    """Rule for filtering records based on user claims."""

    def __init__(
        self,
        *,
        claim_field: str,
        model_field: str,
        allow_public: bool = False,
    ):
        """Initialize the ownership rule.

        Args:
            claim_field: The field in the user claims to use (e.g., "account_id")
            model_field: The field in the model to match against (e.g., "account_id")
            allow_public: Whether to allow access to records without ownership
        """
        self.claim_field = claim_field
        self.model_field = model_field
        self.allow_public = allow_public


class UniqueField:
    """A model field whose value must be unique among non-deleted records.

    Checked by ``ModelController`` on create, update and undelete. A duplicate
    raises ``HTTPException(409)`` with ``code`` ``DUPLICATE_VALUE``. This is an
    application-level check: two simultaneous requests can both pass it.
    """

    def __init__(
        self,
        field: str,
        *,
        scope: Optional[List[str]] = None,
        case_insensitive: bool = True,
        normalise_whitespace: bool = True,
        include_deleted: bool = False,
        message: Optional[Union[str, Callable[[dict], str]]] = None,
    ):
        """Initialize the unique field.

        Args:
            field: The model field that must be unique.
            scope: Model fields that must also match for two records to conflict
                (e.g. ``["parent_id"]`` for names unique per parent).
            case_insensitive: Compare strings ignoring case.
            normalise_whitespace: Trim strings and collapse internal whitespace
                before storing and comparing them.
            include_deleted: Count soft-deleted records as conflicts.
            message: Error message, or a callable receiving the record (dict) and
                returning one. Defaults to ``"This <field> is already in use"``.
        """
        self.field = field
        self.scope = list(scope or [])
        self.case_insensitive = case_insensitive
        self.normalise_whitespace = normalise_whitespace
        self.include_deleted = include_deleted
        self.message = message

    def message_for(self, record: dict) -> str:
        """Return the error message for a conflict on ``record``."""
        if callable(self.message):
            return self.message(record)
        return self.message or f"This {self.field} is already in use"


def _query_value(value: Any) -> Any:
    """Make a scope value usable in a raw MongoDB query."""
    return value.value if isinstance(value, Enum) else value


class ModelController(Generic[ModelT, SchemaCreateT, SchemaUpdateT]):
    """Base controller class."""

    model: Type[ModelT]
    schema_create: Type[SchemaCreateT]
    schema_update: Type[SchemaUpdateT]
    n_per_page: int = 25
    relationships: dict = {}  # Define relationships between models
    cascade_delete: bool = False  # Whether to cascade delete related items
    ownership_rule: Optional[OwnershipRule] = None  # Rule for filtering records
    _controller_registry: dict = {}  # Registry for controller classes
    extra_pipeline: Optional[List[dict]] = (
        None  # Custom MongoDB aggregation pipeline stages
    )
    unique_fields: List[UniqueField] = []  # Fields whose values must be unique

    def __init__(self, db_engine: AIOEngine):
        """Initialize the controller."""
        self.db_engine = db_engine

    def _normalise_unique_values(self, data_dict: dict) -> dict:
        """Normalise whitespace in submitted values of unique string fields."""
        for uf in self.unique_fields:
            if uf.normalise_whitespace and isinstance(data_dict.get(uf.field), str):
                data_dict[uf.field] = normalise(data_dict[uf.field])
        return data_dict

    def _unique_query(
        self, uf: UniqueField, record: dict, exclude_uuid: Optional[str] = None
    ) -> dict:
        """Build the query finding records that conflict with ``record`` on ``uf``."""
        query: Dict[str, Any] = {
            uf.field: value_query(
                record.get(uf.field),
                case_insensitive=uf.case_insensitive,
                normalise_whitespace=uf.normalise_whitespace,
            )
        }
        for scope_field in uf.scope:
            query[scope_field] = _query_value(record.get(scope_field))
        if not uf.include_deleted:
            query["deleted"] = {"$ne": True}
        if exclude_uuid is not None:
            query["uuid"] = {"$ne": exclude_uuid}
        return query

    async def _find_unique_conflict(self, query: dict) -> Optional[dict]:
        """Return the first record matching a uniqueness query, if any."""
        collection = self.db_engine.get_collection(self.model)
        return await collection.find_one(query, {"_id": 1})

    async def _ensure_unique(
        self,
        record: dict,
        *,
        exclude_uuid: Optional[str] = None,
        existing: Optional[dict] = None,
    ) -> None:
        """Raise a 409 if ``record`` duplicates another record on a unique field.

        Args:
            record: The record as it will be saved (merged with the stored record
                on update).
            exclude_uuid: The uuid of the record itself, so it never conflicts
                with itself.
            existing: The stored record, on update. Fields whose value and scope
                are unchanged are not checked, so records that already have a
                duplicate can still be saved.
        """
        for uf in self.unique_fields:
            value = record.get(uf.field)
            if is_blank(value):
                continue
            if existing is not None:
                scope_changed = any(record.get(s) != existing.get(s) for s in uf.scope)
                if not scope_changed and same_value(
                    value,
                    existing.get(uf.field),
                    case_insensitive=uf.case_insensitive,
                    normalise_whitespace=uf.normalise_whitespace,
                ):
                    continue
            query = self._unique_query(uf, record, exclude_uuid)
            if await self._find_unique_conflict(query):
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": ErrorCode.DUPLICATE_VALUE.value,
                        "message": uf.message_for(record),
                        "field": uf.field,
                    },
                )

    @classmethod
    def register_controller(
        cls, name: str, controller_class: Type["ModelController"]
    ) -> None:
        """Register a controller class."""
        cls._controller_registry[name] = controller_class

    @classmethod
    def get_controller(cls, name: str) -> Type["ModelController"]:
        """Get a controller class by name."""
        return cls._controller_registry[name]

    def _get_ownership_filter(self, claims: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Get the ownership filter based on user claims.

        Args:
            claims: The user claims from the JWT token

        Returns:
            A filter dictionary or None if no ownership rule is set
        """
        if not self.ownership_rule:
            return None

        # Superuser has full access
        if "superuser" in claims.get("roles", []):
            return None

        claim_value = claims.get(self.ownership_rule.claim_field)
        if not claim_value and not self.ownership_rule.allow_public:
            raise HTTPException(
                status_code=403,
                detail={
                    "code": ErrorCode.MISSING_CLAIM.value,
                    "message": f"Missing required claim: {self.ownership_rule.claim_field}",
                },
            )

        if not claim_value:
            return None

        # Handle both single values and arrays
        if isinstance(claim_value, list):
            # If it's an array, use $in operator for MongoDB
            return {self.ownership_rule.model_field: {"$in": claim_value}}
        else:
            # If it's a single value, use direct equality
            return {self.ownership_rule.model_field: claim_value}

    def _merge_ownership_with_query(
        self, ownership_filter: Dict[str, Any], user_query: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Merge ownership filter with user query, handling conflicts intelligently.

        Args:
            ownership_filter: The ownership filter from claims
            user_query: The user-provided query filters

        Returns:
            Merged query dictionary
        """
        if not ownership_filter:
            return user_query

        merged_query = user_query.copy()
        ownership_field = self.ownership_rule.model_field
        ownership_value = ownership_filter[ownership_field]

        # If user query doesn't have the ownership field, just add it
        if ownership_field not in user_query:
            merged_query[ownership_field] = ownership_value
            return merged_query

        # Handle conflict: user query has the same field as ownership
        user_value = user_query[ownership_field]

        # If ownership is a single value
        if not isinstance(ownership_value, dict) or "$in" not in ownership_value:
            # If user query is also a single value, they must match
            if user_value == ownership_value:
                merged_query[ownership_field] = ownership_value
            else:
                # User is trying to access something they don't own
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": ErrorCode.ACCESS_DENIED.value,
                        "message": f"Access denied: {ownership_field} not in your allowed values",
                    },
                )
        else:
            # Ownership is an array ($in operator)
            ownership_list = ownership_value["$in"]

            # If user query is a single value, check if it's in the ownership list
            if not isinstance(user_value, dict) or "$in" not in user_value:
                if user_value in ownership_list:
                    merged_query[ownership_field] = user_value
                else:
                    # User is trying to access something they don't own
                    raise HTTPException(
                        status_code=403,
                        detail=f"Access denied: {ownership_field} not in your allowed values",
                    )
            else:
                # Both ownership and user query are arrays, find intersection
                user_list = user_value["$in"]
                intersection = [val for val in user_list if val in ownership_list]

                if not intersection:
                    # No intersection, user has no access
                    raise HTTPException(
                        status_code=403,
                        detail=f"Access denied: {ownership_field} not in your allowed values",
                    )
                elif len(intersection) == 1:
                    # Single value intersection, use direct equality
                    merged_query[ownership_field] = intersection[0]
                else:
                    # Multiple values intersection, use $in
                    merged_query[ownership_field] = {"$in": intersection}

        return merged_query

    def _convert_embedded_model_lists(self, data_dict: dict) -> dict:
        """Convert lists of embedded models in the data dictionary.

        Args:
            data_dict: The dictionary containing model data

        Returns:
            The dictionary with converted embedded model lists
        """
        for field, value in data_dict.items():
            if isinstance(value, list) and hasattr(self.model, field):
                # Get the field type from the model's __annotations__
                field_type = self.model.__annotations__.get(field)
                if (
                    field_type
                    and hasattr(field_type, "__origin__")
                    and field_type.__origin__ is list
                ):
                    # Get the embedded model type
                    embedded_model_type = field_type.__args__[0]
                    if hasattr(embedded_model_type, "__base__") and issubclass(
                        embedded_model_type.__base__, EmbeddedModel
                    ):
                        # Convert each item in the list to the embedded model type
                        data_dict[field] = [
                            embedded_model_type(**item) for item in value
                        ]
        return data_dict

    def _verify_ownership(
        self, data_dict: dict, claims: Optional[Dict[str, Any]] = None
    ) -> None:
        """Verify ownership of the data dictionary."""
        if self.ownership_rule:
            if (
                not self.ownership_rule.allow_public
                and not claims
                and self.ownership_rule.model_field != "uuid"
            ):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": ErrorCode.CLAIMS_REQUIRED.value,
                        "message": "Claims must be provided when ownership rule is set and allow_public is False",
                    },
                )
            if claims:
                ownership_filter = self._get_ownership_filter(claims)
                if ownership_filter and self.ownership_rule.model_field != "uuid":
                    # Check if the provided data matches the user's claim
                    model_field_value = data_dict.get(self.ownership_rule.model_field)
                    claim_value = claims.get(self.ownership_rule.claim_field)

                    # Handle both single values and arrays
                    if isinstance(claim_value, list):
                        # If claim is an array, check if model field value is in the array
                        if model_field_value not in claim_value:
                            raise HTTPException(
                                status_code=403,
                                detail={
                                    "code": ErrorCode.INVALID_OWNERSHIP.value,
                                    "message": f"Invalid {self.ownership_rule.model_field}",
                                },
                            )
                    else:
                        # If claim is a single value, check direct equality
                        if model_field_value != claim_value:
                            raise HTTPException(
                                status_code=403,
                                detail={
                                    "code": ErrorCode.INVALID_OWNERSHIP.value,
                                    "message": f"Invalid {self.ownership_rule.model_field}",
                                },
                            )

    async def create(
        self, data: dict, claims: Optional[Dict[str, Any]] = None
    ) -> ModelT:
        """Create a new model."""
        data = self.schema_create(**data)
        data_dict = data.model_dump()

        # Verify ownership if rule exists
        self._verify_ownership(data_dict, claims)

        # Convert lists of embedded models
        data_dict = self._convert_embedded_model_lists(data_dict)

        # Call before_create hook if implemented
        if hasattr(self, "before_create"):
            data_dict = await self.before_create(data_dict, claims)

        # Enforce unique fields (after the hook, so derived values are checked)
        if self.unique_fields:
            data_dict = self._normalise_unique_values(data_dict)
            await self._ensure_unique(data_dict)

        model = self.model(**data_dict)
        model = await self.db_engine.save(model)

        # Call after_create hook if implemented
        if hasattr(self, "after_create"):
            model = await self.after_create(model, claims)

        return model

    async def update(
        self, uuid: str, data: dict, claims: Optional[Dict[str, Any]] = None
    ) -> Optional[ModelT]:
        """Update a model."""
        model = await self.get(uuid, claims)
        if not model:
            return None

        data = self.schema_update(**data)
        data_dict = data.model_dump(exclude_unset=True)

        # Convert lists of embedded models
        data_dict = self._convert_embedded_model_lists(data_dict)

        # Call before_update hook if implemented
        if hasattr(self, "before_update"):
            data_dict = await self.before_update(data_dict, claims)

        # Enforce unique fields against the record as it will be saved
        if self.unique_fields:
            data_dict = self._normalise_unique_values(data_dict)
            existing = model.model_dump()
            await self._ensure_unique(
                {**existing, **data_dict}, exclude_uuid=uuid, existing=existing
            )

        # Update the fields submitted
        for field, value in data_dict.items():
            setattr(model, field, value)
        model.updated_at = datetime_now_sec()
        model = await self.db_engine.save(model)

        # Call after_update hook if implemented
        if hasattr(self, "after_update"):
            model = await self.after_update(model, claims)

        return model

    async def after_create(
        self, obj: ModelT, claims: Optional[Dict[str, Any]] = None
    ) -> ModelT:
        """Hook called after creating a model.

        Override this method in your controller to add custom behavior after creation.
        The method should return the modified object.

        Args:
            obj: The created model instance
            claims: Optional claims from the JWT token

        Returns:
            The modified model instance
        """
        return obj

    async def after_update(
        self, obj: ModelT, claims: Optional[Dict[str, Any]] = None
    ) -> ModelT:
        """Hook called after updating a model.

        Override this method in your controller to add custom behavior after update.
        The method should return the modified object.

        Args:
            obj: The updated model instance
            claims: Optional claims from the JWT token

        Returns:
            The modified model instance
        """
        return obj

    async def before_create(
        self, data_dict: dict, claims: Optional[Dict[str, Any]] = None
    ) -> dict:
        """Hook called before creating a model.

        Override this method in your controller to modify the data dictionary before creation.
        The method should return the modified data dictionary.

        Args:
            data_dict: The data dictionary to be used for model creation
            claims: Optional claims from the JWT token

        Returns:
            The modified data dictionary
        """
        return data_dict

    async def before_update(
        self, data_dict: dict, claims: Optional[Dict[str, Any]] = None
    ) -> dict:
        """Hook called before updating a model.

        Override this method in your controller to modify the data dictionary before update.
        The method should return the modified data dictionary.

        Args:
            data_dict: The data dictionary to be used for model update
            claims: Optional claims from the JWT token

        Returns:
            The modified data dictionary
        """
        return data_dict

    async def get(
        self,
        uuid: str,
        claims: Optional[Dict[str, Any]] = None,
        include_deleted: bool = False,
        include: Optional[List[str]] = None,
    ) -> Optional[ModelT]:
        """Get a model.

        Args:
            uuid: The UUID of the model to get
            claims: Optional claims for ownership verification
            include_deleted: Whether to include deleted items in the query
            include: Optional list of related objects to include
        """
        query = self.model.uuid == uuid
        if not include_deleted:
            query = query & (self.model.deleted == False)

        # Apply ownership filter if rule exists
        if self.ownership_rule:
            if not self.ownership_rule.allow_public and not claims:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": ErrorCode.CLAIMS_REQUIRED.value,
                        "message": "Claims must be provided when ownership rule is set and allow_public is False",
                    },
                )
            if claims:
                ownership_filter = self._get_ownership_filter(claims)
                if ownership_filter:
                    # Handle both single values and arrays in ownership filter
                    filter_value = ownership_filter[self.ownership_rule.model_field]
                    if isinstance(filter_value, dict) and "$in" in filter_value:
                        # Array case: use $in operator
                        query = query & (
                            getattr(self.model, self.ownership_rule.model_field).in_(
                                filter_value["$in"]
                            )
                        )
                    else:
                        # Single value case: use direct equality
                        query = query & (
                            getattr(self.model, self.ownership_rule.model_field)
                            == filter_value
                        )

        model = await self.db_engine.find_one(self.model, query)

        # If model is found and include is specified, load relationships
        if model and include:
            for relation in include:
                if relation not in self.relationships:
                    continue

                rel_info = self.relationships[relation]
                rel_controller_name = rel_info["controller"]
                rel_type = rel_info["type"]
                foreign_key = rel_info.get("foreign_key")

                # Get the controller class from the registry
                rel_controller_class = self.get_controller(rel_controller_name)

                if rel_type == "one_to_many":
                    # Fetch related items where foreign_key matches this model's uuid
                    related_items = await rel_controller_class(
                        self.db_engine
                    ).list_related(
                        foreign_key=foreign_key, value=model.uuid, claims=claims
                    )
                    setattr(model, relation, related_items)
                elif rel_type == "many_to_one":
                    # Fetch single related item
                    related_item = await rel_controller_class(self.db_engine).get(
                        uuid=getattr(model, foreign_key), claims=claims
                    )
                    setattr(model, relation, related_item)

        return model

    async def delete(
        self, uuid: str, claims: Optional[Dict[str, Any]] = None
    ) -> Optional[ModelT]:
        """Soft-delete a model.

        When ``cascade_delete`` is True, ``one_to_many`` related documents are deleted
        first via each related controller's ``delete`` (recursive, so nested cascades apply).
        """
        model = await self.get(uuid, claims)
        if not model:
            return None

        if self.cascade_delete:
            for rel_info in self.relationships.values():
                if rel_info["type"] != "one_to_many":
                    continue
                rel_controller_name = rel_info["controller"]
                foreign_key = rel_info.get("foreign_key")
                rel_controller_class = self.get_controller(rel_controller_name)
                related_items = await rel_controller_class(self.db_engine).list_related(
                    foreign_key=foreign_key, value=uuid, claims=claims
                )
                for item in related_items:
                    await rel_controller_class(self.db_engine).delete(
                        item.uuid, claims=claims
                    )

        model.deleted = True
        return await self.db_engine.save(model)

    async def undelete(
        self, uuid: str, claims: Optional[Dict[str, Any]] = None
    ) -> Optional[ModelT]:
        """Undelete a model by setting deleted to False.

        Args:
            uuid: The UUID of the model to undelete
            claims: Optional claims for ownership verification

        Returns:
            The undeleted model or None if not found

        Raises:
            HTTPException: 409 if a unique field value was taken while the record
                was deleted. The record stays deleted.
        """
        model = await self.get(uuid, claims, include_deleted=True)
        if model:
            if self.unique_fields:
                await self._ensure_unique(model.model_dump(), exclude_uuid=model.uuid)
            model.deleted = False
            return await self.db_engine.save(model)
        return None

    async def list(
        self,
        page: int = 1,
        query: Optional[List[dict]] = None,
        order_by: Optional[dict] = None,
        claims: Optional[Dict[str, Any]] = None,
        include: Optional[List[str]] = None,
        n_per_page: Optional[int] = None,
        deleted: bool = False,
    ) -> ModelListResult[ModelT]:
        """List models.

        Args:
            page: The page number (1-based, minimum 1)
            query: Optional query filters
            order_by: Optional sorting criteria
            claims: Optional claims for ownership verification
            include: Optional list of related objects to include
            n_per_page: Optional number of items per page (max 250)
            deleted: If True, only return deleted items. If False, only return non-deleted items.
        """
        # Validate page number
        if page < 1:
            raise ValueError("Page number must be 1 or greater")

        # Get the collection
        collection_name = (
            self.model.model_config.get("collection") or self.model.__collection__
        )
        _collection = self.db_engine.database[collection_name]

        # Create a pipeline for aggregation
        _pipeline = []

        # Filter by deleted status
        _query = {"deleted": deleted}
        if query:
            for q in query:
                _query.update(q)

        # Apply ownership filter if rule exists
        if self.ownership_rule:
            if not self.ownership_rule.allow_public and not claims:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": ErrorCode.CLAIMS_REQUIRED.value,
                        "message": "Claims must be provided when ownership rule is set and allow_public is False",
                    },
                )
            if claims:
                ownership_filter = self._get_ownership_filter(claims)
                if ownership_filter:
                    _query = self._merge_ownership_with_query(ownership_filter, _query)

        # Append pipeline stages for related objects
        if include:
            for relation in include:
                if relation not in self.relationships:
                    continue

                rel_info = self.relationships[relation]
                rel_controller_name = rel_info["controller"]
                rel_type = rel_info["type"]
                foreign_key = rel_info.get("foreign_key")

                # Get the controller class from the registry
                rel_controller_class = self.get_controller(rel_controller_name)

                if rel_type == "one_to_many":
                    _pipeline.append(
                        {
                            "$lookup": {
                                "from": rel_controller_class.model.model_config.get(
                                    "collection"
                                )
                                or rel_controller_class.model.__collection__,
                                "localField": "uuid",
                                "foreignField": foreign_key,
                                "as": relation,
                            }
                        }
                    )
                elif rel_type == "many_to_one":
                    _pipeline.append(
                        {
                            "$lookup": {
                                "from": rel_controller_class.model.model_config.get(
                                    "collection"
                                )
                                or rel_controller_class.model.__collection__,
                                "localField": foreign_key,
                                "foreignField": "uuid",
                                "as": relation,
                            }
                        }
                    )
                    _pipeline.append({"$unwind": f"${relation}"})

        # Add custom pipeline stages if defined in the controller (first)
        if self.extra_pipeline:
            _pipeline.extend(self.extra_pipeline)

        # Sorting, default by created_at and _id for stable ordering
        _sort = order_by if order_by else {"created_at": -1, "_id": -1}

        # Add the pipeline stages
        _pipeline.append({"$match": _query})
        _pipeline.append({"$sort": _sort})

        # Determine items per page
        items_per_page = min(n_per_page or self.n_per_page, 250)

        # Add pagination data (1-based pagination)
        _pipeline.append({"$skip": (page - 1) * items_per_page})
        _pipeline.append({"$limit": items_per_page})

        # Execute the aggregation
        items = await _collection.aggregate(_pipeline).to_list(length=items_per_page)

        # Count the total number of items
        # If we have extra_pipeline or include relationships, we need to use aggregation for accurate count
        if self.extra_pipeline or include:
            # Create a count pipeline that applies the same transformations but without pagination
            count_pipeline = []

            # Add custom pipeline stages if defined in the controller (first)
            if self.extra_pipeline:
                count_pipeline.extend(self.extra_pipeline)

            # Add the match stage
            count_pipeline.append({"$match": _query})

            # Add count stage
            count_pipeline.append({"$count": "total"})

            # Execute the count aggregation
            count_result = await _collection.aggregate(count_pipeline).to_list(1)
            total = count_result[0]["total"] if count_result else 0
        else:
            # Use simple count for basic queries
            total = await _collection.count_documents(_query)

        pages = total // items_per_page
        if total % items_per_page > 0:
            pages += 1

        # Convert items to models
        models = [self.model.model_validate_doc(item) for item in items]

        return {
            "items": models,
            "total": total,
            "page": page,
            "pages": pages,
            "size": len(models),
        }

    async def list_related(
        self, foreign_key: str, value: str, claims: Optional[Dict[str, Any]] = None
    ) -> List[ModelT]:
        """List related models by foreign key."""
        result = await self.list(query=[{foreign_key: value}], claims=claims)
        return result["items"]

    async def count(
        self,
        query: Optional[List[dict]] = None,
        claims: Optional[Dict[str, Any]] = None,
        deleted: bool = False,
    ) -> int:
        """Count models matching the query.

        Args:
            query: Optional query filters
            claims: Optional claims for ownership verification
            deleted: If True, only count deleted items. If False, only count non-deleted items.

        Returns:
            The total count of matching items
        """
        # Get the collection
        collection_name = (
            self.model.model_config.get("collection") or self.model.__collection__
        )
        _collection = self.db_engine.database[collection_name]

        # Build the query
        _query = {"deleted": deleted}
        if query:
            for q in query:
                _query.update(q)

        # Apply ownership filter if rule exists
        if self.ownership_rule:
            if not self.ownership_rule.allow_public and not claims:
                raise HTTPException(
                    status_code=403,
                    detail={
                        "code": ErrorCode.CLAIMS_REQUIRED.value,
                        "message": "Claims must be provided when ownership rule is set and allow_public is False",
                    },
                )
            if claims:
                ownership_filter = self._get_ownership_filter(claims)
                if ownership_filter:
                    _query = self._merge_ownership_with_query(ownership_filter, _query)

        # Count the documents
        return await _collection.count_documents(_query)

    # ------------------------------------------------------------
    # DEPRECATED METHODS
    # ------------------------------------------------------------

    async def get_with_relations(
        self,
        uuid: str,
        include: Optional[List[str]] = None,
        claims: Optional[Dict[str, Any]] = None,
    ) -> Optional[ModelT]:
        """Get a model with its relationships.

        .. deprecated::
            Use :meth:`get` with the ``include`` parameter instead.
        """
        warnings.warn(
            "get_with_relations is deprecated; use get(..., include=...) instead.",
            DeprecationWarning,
            stacklevel=2,
        )
        model = await self.get(uuid, claims, include=include)
        if not model or not include:
            return model

        for relation in include:
            if relation not in self.relationships:
                continue

            rel_info = self.relationships[relation]
            rel_controller_name = rel_info["controller"]
            rel_type = rel_info["type"]
            foreign_key = rel_info.get("foreign_key")

            # Get the controller class from the registry
            rel_controller_class = self.get_controller(rel_controller_name)

            if rel_type == "one_to_many":
                # Fetch related items where foreign_key matches this model's uuid
                related_items = await rel_controller_class(self.db_engine).list_related(
                    foreign_key=foreign_key, value=model.uuid, claims=claims
                )
                setattr(model, relation, related_items)
            elif rel_type == "many_to_one":
                # Fetch single related item
                related_item = await rel_controller_class(self.db_engine).get(
                    uuid=getattr(model, foreign_key), claims=claims
                )
                setattr(model, relation, related_item)

        return model

    async def delete_with_relations(
        self, uuid: str, claims: Optional[Dict[str, Any]] = None
    ) -> Optional[ModelT]:
        """Backward-compatible alias for :meth:`delete`.

        .. deprecated::
            Use :meth:`delete` instead; cascade is controlled by :attr:`cascade_delete`.
        """
        warnings.warn(
            "delete_with_relations is deprecated; use delete() instead. "
            "Cascade is controlled by cascade_delete.",
            DeprecationWarning,
            stacklevel=2,
        )
        return await self.delete(uuid, claims)
