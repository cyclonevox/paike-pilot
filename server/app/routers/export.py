"""课表导出：xlsx 下载（可转发微信群或给后续 UI 使用）。"""
import sqlite3

from fastapi import APIRouter, Depends, Response

from .. import exporter, master_xlsx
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


@router.get("/master-template.xlsx")
def export_master_template():
    data = master_xlsx.build_template()
    return Response(
        content=data, media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="master-template.xlsx"'},
    )


@router.get("/master.xlsx")
def export_master(conn: sqlite3.Connection = Depends(get_db)):
    data = master_xlsx.build_export(conn)
    return Response(
        content=data, media_type=XLSX_MIME,
        headers={"Content-Disposition": 'attachment; filename="master.xlsx"'},
    )
