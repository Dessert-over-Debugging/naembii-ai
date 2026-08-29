"""요리비서 v1의 전송 라우터를 조합합니다."""

from fastapi import APIRouter

from .contract import API_V1_PREFIX
from .websocket import router as websocket_router

router = APIRouter(prefix=API_V1_PREFIX)
router.include_router(websocket_router)

__all__ = ["router"]
