"""/api/v2 Excel I/O 路由：主数据工作簿导入导出与课表工作簿导出。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import Response

from ..domain import RunId
from ..io import (
    MAX_MASTER_WORKBOOK_BYTES,
    export_master_workbook,
    export_timetable_workbook,
    import_master_workbook,
)
from .deps import AppServices, get_services

router = APIRouter(prefix="/api/v2/io", tags=["v2-io"])

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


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
    # 有界读取：最多多读 1 字节用于判定超限，避免把超大文件整体读入内存。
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
