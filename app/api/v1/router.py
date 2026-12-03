from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import auth, payments, webhooks

api_v1_router = APIRouter()
api_v1_router.include_router(auth.router)
api_v1_router.include_router(payments.router)
api_v1_router.include_router(webhooks.router)
