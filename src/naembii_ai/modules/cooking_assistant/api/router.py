"""요리비서의 공개 API 버전을 하나의 라우터로 조합합니다."""

from fastapi import APIRouter

from .v1.router import router as v1_router

router = APIRouter()
router.include_router(v1_router)  # 나중에 v2,v3 추가할 수도 있음(웹소켓 규격 버전 업데이트 되면)

__all__ = ["router"]
