from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DS160FieldUpdateRequest(_StrictRequest):
    field_id: str = Field(min_length=1, max_length=128)
    operation: Literal["set", "clear"] = "set"
    value: Any | None = None
    currency: str | None = Field(default=None, min_length=3, max_length=3)

    @field_validator("field_id")
    @classmethod
    def normalize_field_id(cls, value: str) -> str:
        return value.strip()

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str | None) -> str | None:
        return value.strip().upper() if value else None

    @model_validator(mode="after")
    def validate_operation_value(self) -> Self:
        if self.operation == "set" and self.value is None:
            raise ValueError("set updates require a value")
        if self.operation == "clear" and self.value is not None:
            raise ValueError("clear updates must not include a value")
        if self.operation == "clear" and self.currency is not None:
            raise ValueError("clear updates must not include a currency")
        return self


class DS160PatchRequest(_StrictRequest):
    base_version: int = Field(ge=0)
    updates: list[DS160FieldUpdateRequest] = Field(min_length=1, max_length=50)

    @field_validator("updates")
    @classmethod
    def require_unique_fields(
        cls,
        updates: list[DS160FieldUpdateRequest],
    ) -> list[DS160FieldUpdateRequest]:
        field_ids = [update.field_id for update in updates]
        if len(set(field_ids)) != len(field_ids):
            raise ValueError("each DS-160 field may be updated only once per request")
        return updates
