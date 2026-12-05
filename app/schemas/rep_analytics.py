from datetime import datetime
from enum import Enum

from pydantic import BaseModel


class ProductAnalyticsFilter(str, Enum):
    all = "all"
    paid = "paid"
    delivered = "delivered"
    remaining = "remaining"


class RepProductSummary(BaseModel):
    product_id: str
    name: str
    price_kobo: int
    is_available: bool
    total_students: int
    paid_count: int
    delivered_count: int
    remaining_count: int


class RepProductListResponse(BaseModel):
    products: list[RepProductSummary]
    total: int
    limit: int
    offset: int


class ProductAnalyticsSummary(BaseModel):
    total_students: int
    paid_count: int
    delivered_count: int
    remaining_count: int


class ProductStudentStatus(BaseModel):
    full_name: str
    matric_number: str
    roster_claimed: bool
    payment_status: str
    delivery_status: str
    paid_at: datetime | None
    delivered_at: datetime | None


class ProductAnalyticsPagination(BaseModel):
    total: int
    limit: int
    offset: int


class RepProductAnalyticsResponse(BaseModel):
    product_id: str
    product_name: str
    status_filter: ProductAnalyticsFilter
    summary: ProductAnalyticsSummary
    students: list[ProductStudentStatus]
    pagination: ProductAnalyticsPagination
