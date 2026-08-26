"""主数据 Excel 导入。"""
import sqlite3

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import JSONResponse

from .. import master_xlsx
from ..deps import get_db

router = APIRouter(prefix="/api/import", tags=["import"])


@router.post("/master.xlsx")
async def import_master(
    file: UploadFile = File(...),
    dry_run: bool = Query(True),
    mode: str = Query("replace"),
    conn: sqlite3.Connection = Depends(get_db),
):
    if mode not in ("replace", "merge"):
        raise HTTPException(400, "mode 只能是 replace 或 merge")
    data = await file.read()
    result = master_xlsx.import_bytes(conn, data, dry_run=dry_run, mode=mode)
    status = 200 if result["ok"] else 400
    return JSONResponse(status_code=status, content=result)
