from pydantic import BaseModel, Field


class DashboardLoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)


class APIKeyCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class LeakageReportRequest(BaseModel):
    analysis_id: str = Field(min_length=1, max_length=36)


class PricingSimulationRequest(BaseModel):
    analysis_id: str | None = None
    customers: list[dict] | None = None
    price_increase_pct: float = Field(ge=0, le=500)


class PricingSimulationResponse(BaseModel):
    operation_id: str
    result: dict
    duplicate: bool = False
