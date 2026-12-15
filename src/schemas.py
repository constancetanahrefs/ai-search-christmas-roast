"""Pydantic request-validation helpers (copied unchanged from the original host).

Whiteboard apps define typed request + response schemas as Pydantic
``BaseModel`` subclasses. This module ships two small request-validation
helpers that read ``request.get_json()`` or ``request.args`` and return
a validated model, aborting with a 422 JSON error on failure.

Typical pattern in an app:

    from pydantic import BaseModel, Field
    from src.schemas import validate_json, validate_query

    class ScanCreate(BaseModel):
        domain: str = Field(min_length=1, max_length=253)
        country: str = Field(default="us", pattern=r"^[a-z]{2}$")

    @blueprint.route("/api/scans", methods=["POST"])
    def create_scan():
        body = validate_json(ScanCreate)   # raises 422 on invalid input
        # body.domain is guaranteed str, body.country is ^[a-z]{2}$
        ...

For **response serialisation** just call ``model.model_dump(mode="json")``
on your Pydantic model — no helper needed. Pair it with a separate
``_schemas.py`` alongside your app's SQLAlchemy ``_models.py`` so ORM
persistence and API validation stay decoupled (``from_attributes=True``
in ``model_config`` lets you build a schema from an ORM row cleanly).

Error shape on validation failure::

    HTTP 422
    {"error": "validation_error",
     "details": [ {"loc": [...], "msg": "...", "type": "..."}, ... ]}
"""
from __future__ import annotations

from typing import Type, TypeVar

from flask import abort, jsonify, make_response, request
from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


def _abort_422(err: ValidationError) -> None:
    # Pydantic puts the raised exception object into each error's `ctx` for
    # custom validators (`ValueError(...)`), and jsonify cannot serialize that —
    # which turned a 422 into a 500. Stringify anything non-primitive.
    details = []
    for e in err.errors(include_url=False):
        safe = dict(e)
        ctx = safe.get("ctx")
        if isinstance(ctx, dict):
            safe["ctx"] = {
                k: (v if isinstance(v, (str, int, float, bool, type(None))) else str(v))
                for k, v in ctx.items()
            }
        safe.pop("input", None) if not isinstance(safe.get("input"), (str, int, float, bool, type(None), list, dict)) else None
        details.append(safe)
    resp = make_response(
        jsonify({
            "error": "validation_error",
            # include_url=False keeps the Pydantic docs link out of the
            # error payload — it's noise for API callers.
            "details": details,
        }),
        422,
    )
    abort(resp)


def validate_json(model_cls: Type[T]) -> T:
    """Parse + validate ``request.get_json()`` against ``model_cls``.

    On ``ValidationError`` aborts the request with HTTP 422 and a JSON
    body listing every field error. If the body is missing or not valid
    JSON, ``request.get_json(silent=True)`` returns ``None`` and the
    empty-dict fallback is validated — fields marked required will fail
    with the usual ``field_required`` errors.
    """
    try:
        return model_cls.model_validate(request.get_json(silent=True) or {})
    except ValidationError as e:
        _abort_422(e)
        raise  # unreachable; keeps type-checkers happy


def validate_query(model_cls: Type[T]) -> T:
    """Parse + validate ``request.args`` (URL query string) against
    ``model_cls``.

    Flask's ``MultiDict`` is flattened (last wins for repeated keys) —
    if you need list-valued query params, override ``model_fields`` with
    ``list[...]`` types and handle multi-values explicitly via
    ``request.args.getlist(...)`` outside this helper.
    """
    try:
        return model_cls.model_validate(request.args.to_dict(flat=True))
    except ValidationError as e:
        _abort_422(e)
        raise  # unreachable


__all__ = ["validate_json", "validate_query"]
