"""Version 1 API router aggregation."""

from fastapi import APIRouter

from app.api.v1.appointments import router as appointments_router
from app.api.v1.conversations import router as conversations_router
from app.api.v1.demo_auth import router as demo_auth_router
from app.api.v1.discovery import router as discovery_router
from app.api.v1.handoffs import router as handoffs_router
from app.api.v1.knowledge import router as knowledge_router
from app.api.v1.patients import router as patients_router
from app.api.v1.recovery import router as recovery_router
from app.api.v1.voice import router as voice_router

api_v1_router = APIRouter()
api_v1_router.include_router(discovery_router)
api_v1_router.include_router(patients_router)
api_v1_router.include_router(appointments_router)
api_v1_router.include_router(conversations_router)
api_v1_router.include_router(demo_auth_router)
api_v1_router.include_router(recovery_router)
api_v1_router.include_router(voice_router)
api_v1_router.include_router(knowledge_router)
api_v1_router.include_router(handoffs_router)
