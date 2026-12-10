"""Dependências reutilizáveis da camada HTTP (`app/api/dependencies/`)."""

from app.api.dependencies.rate_limit import LLMRateLimit, RATE_LIMIT_EXCEEDED_CODE

__all__ = ["LLMRateLimit", "RATE_LIMIT_EXCEEDED_CODE"]
