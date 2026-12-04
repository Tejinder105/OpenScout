from pydantic import BaseModel


class ErrorInfo(BaseModel):
    code: str
    message: str
    request_id: str
    retryable: bool


class ErrorEnvelope(BaseModel):
    error: ErrorInfo
    detail: str
