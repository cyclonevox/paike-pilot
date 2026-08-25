"""课表导出：xlsx 下载（可转发微信群或给后续 UI 使用）。"""
import sqlite3

from fastapi import APIRouter, Depends, Response

from .. import exporter
from ..deps import get_db

router = APIRouter(prefix="/api/export", tags=["export"])

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("/timetable.xlsx")
def export_xlsx(conn: sqlite3.Connection = Depends(get_db)):
    data = exporter.build_workbook(conn)
    return Response(
        content=data, media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="timetable.xlsx"'},
    )
