"""/api/v2 Excel I/O 路由：主数据工作簿导入导出与课表工作簿导出。"""
from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from fastapi.routing import APIRoute
from starlette.types import Message

from ..domain import RunId
from ..io import (
    MAX_MASTER_WORKBOOK_BYTES,
    export_master_workbook,
    export_timetable_workbook,
    file_too_large_error,
    import_master_workbook,
)
from .deps import AppServices, get_services

# multipart 边界/头部开销预留；文件本体仍由 10MB 上限精确判定。
MAX_MASTER_MULTIPART_OVERHEAD_BYTES = 64 * 1024
MAX_MASTER_REQUEST_BYTES = (
    MAX_MASTER_WORKBOOK_BYTES + MAX_MASTER_MULTIPART_OVERHEAD_BYTES
)

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class _MasterUploadRoute(APIRoute):
    """在 multipart 解析/落盘前拦截越界上传（Content-Length 早拒 + 流式字节上限）。"""

    def get_route_handler(
        self,
    ) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        original_handler = super().get_route_handler()

        async def guarded_handler(request: Request) -> Response:
            if request.method == "POST":
                declared = request.headers.get("content-length")
                if declared is not None:
                    try:
                        length: int | None = int(declared)
                    except ValueError:
                        length = None
                    if length is not None and length > MAX_MASTER_REQUEST_BYTES:
                        raise file_too_large_error()
                original_receive = request._receive
                received = 0

                async def limited_receive() -> Message:
                    nonlocal received
                    message = await original_receive()
                    if message.get("type") == "http.request":
                        received += len(message.get("body", b""))
                        if received > MAX_MASTER_REQUEST_BYTES:
                            # HTTPException 会被 FastAPI body 解析捕获后重抛并走 413 统一响应
                            raise HTTPException(status_code=413)
                    return message

                request._receive = limited_receive
            return await original_handler(request)

        return guarded_handler


router = APIRouter(
    prefix="/api/v2/io",
    tags=["v2-io"],
    route_class=_MasterUploadRoute,
)


def _xlsx_headers(filename: str) -> dict[str, str]:
    return {"Content-Disposition": f'attachment; filename="{filename}"'}


@router.get("/master.xlsx")
def export_master(services: AppServices = Depends(get_services)) -> Response:
    data = export_master_workbook(services.query)
    return Response(
        content=data,
        media_type=XLSX_MEDIA_TYPE,
        headers=_xlsx_headers("master.xlsx"),
    )


@router.post("/master.xlsx")
async def import_master(
    file: UploadFile = File(...),
    replace_existing: bool = Query(False),
    services: AppServices = Depends(get_services),
) -> dict[str, Any]:
    # 双层防线：路由层已在解析前拦截超大请求；这里再有界读取 10MB+1 精确判定文件本体。
    data = await file.read(MAX_MASTER_WORKBOOK_BYTES + 1)
    counts = import_master_workbook(
        data, services.command, replace_existing=replace_existing
    )
    return {"ok": True, **counts}


@router.get("/timetable.xlsx")
def export_timetable(
    run_id: str | None = Query(None),
    services: AppServices = Depends(get_services),
) -> Response:
    data = export_timetable_workbook(
        services.query, run_id=RunId(run_id) if run_id is not None else None
    )
    return Response(
        content=data,
        media_type=XLSX_MEDIA_TYPE,
        headers=_xlsx_headers("timetable.xlsx"),
    )
