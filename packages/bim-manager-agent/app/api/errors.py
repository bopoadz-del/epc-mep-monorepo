"""Typed errors.

Every failure leaves through one of these and carries a machine-readable
``code``. Nothing in this service returns 200 with an error described in the
body: a client that has to parse prose to find out whether its upload worked
will eventually get it wrong, and the failure will look like success in every
dashboard between here and the engineer.
"""
from __future__ import annotations

from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException


class ErrorBody(BaseModel):
    code: str
    message: str
    detail: dict[str, Any] | None = None


class ApiError(Exception):
    status_code = 500
    code = "internal_error"

    def __init__(self, message: str, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail

    def body(self) -> ErrorBody:
        return ErrorBody(code=self.code, message=self.message, detail=self.detail)


class NotFound(ApiError):
    status_code = 404
    code = "not_found"


class Unauthorized(ApiError):
    status_code = 401
    code = "unauthorized"


class Forbidden(ApiError):
    status_code = 403
    code = "forbidden"


class BadRequest(ApiError):
    status_code = 400
    code = "bad_request"


class Conflict(ApiError):
    status_code = 409
    code = "conflict"


class UnprocessableModel(ApiError):
    """The upload was received and is not a model this service can judge."""

    status_code = 422
    code = "unprocessable_model"


class AcknowledgementRequired(ApiError):
    """A conditional verification cannot be approved blind.

    422 rather than 400: the request is well-formed and the caller may well be
    entitled to make it. What is missing is the reviewer stating, item by item,
    which unanswered checks they are accepting responsibility for.
    """

    status_code = 422
    code = "acknowledgement_required"


class UnprocessableSpecification(ApiError):
    """The upload was received and holds no text this service can read rules from."""

    status_code = 422
    code = "unprocessable_specification"


class SpecificationTooLarge(ApiError):
    status_code = 413
    code = "specification_too_large"


class DependencyUnavailable(ApiError):
    status_code = 503
    code = "dependency_unavailable"


class IngestFailed(ApiError):
    """The model was accepted and the run on it did not finish.

    The model version exists and reads ``failed``; the detail names it, so the
    client can look it up instead of wondering what became of the upload.
    """

    status_code = 500
    code = "ingest_failed"


class DependencyFailed(ApiError):
    """A service this one relies on answered, and the answer cannot be used."""

    status_code = 502
    code = "dependency_failed"


async def http_error_handler(_: Request, exc: HTTPException) -> JSONResponse:
    """An address or method nobody serves, answered in the shape of every other failure."""
    code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
    body = ErrorBody(code=code, message=str(exc.detail))
    return JSONResponse(status_code=exc.status_code, content=body.model_dump(), headers=exc.headers)


async def api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content=exc.body().model_dump())
