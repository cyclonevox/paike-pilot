"""基础数据管理：老师 / 班级 / 课程 / 授课计划 CRUD + 汇总上下文。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db, entity_catalog
from ..deps import get_db

router = APIRouter(prefix="/api", tags=["meta"])


class TeacherIn(BaseModel):
    name: str
    subject: str | None = None
    max_periods_per_day: int | None = None
    note: str | None = None


class ClassIn(BaseModel):
    name: str
    grade: str | None = None
    note: str | None = None


class CourseIn(BaseModel):
    name: str
    grade: str
    note: str | None = None


class PlanIn(BaseModel):
    class_id: int
    course_id: int
    teacher_id: int
    weekly_count: int = Field(gt=0)


_KIND = {"teachers": "teacher", "classes": "class", "courses": "course"}


def _make_routes(entity: str, model):
    """生成一组标准 CRUD 路由（list/create/update/delete）。"""

    @router.get(f"/{entity}", name=f"list_{entity}")
    def list_items(conn: sqlite3.Connection = Depends(get_db)):
        items = db.rows(conn, f"SELECT * FROM {entity} ORDER BY id")
        if entity == "courses":
            return [db.enrich_course(c) for c in items]
        if entity == "teachers":
            return db.teachers_with_teaching(conn)
        return items

    @router.get(f"/{entity}/{{item_id}}", name=f"get_{entity}")
    def get_item(item_id: int, conn: sqlite3.Connection = Depends(get_db)):
        item = db.row(conn, f"SELECT * FROM {entity} WHERE id = ?", (item_id,))
        if not item:
            raise HTTPException(404, "记录不存在")
        if entity == "courses":
            return db.enrich_course(item)
        if entity == "teachers":
            for t in db.teachers_with_teaching(conn):
                if t["id"] == item_id:
                    return t
        return item

    @router.post(f"/{entity}", status_code=201, name=f"create_{entity}")
    def create_item(payload: model, conn: sqlite3.Connection = Depends(get_db)):
        try:
            data = entity_catalog.prepare_row(_KIND[entity], payload.model_dump())
            entity_catalog.validate_entity(conn, _KIND[entity], data)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        try:
            item = db.insert(conn, entity, data)
        except sqlite3.IntegrityError as e:
            raise HTTPException(409, f"数据冲突：{e}") from e
        return db.enrich_course(item) if entity == "courses" else item

    @router.put(f"/{entity}/{{item_id}}", name=f"update_{entity}")
    def update_item(item_id: int, payload: model, conn: sqlite3.Connection = Depends(get_db)):
        try:
            data = entity_catalog.prepare_row(_KIND[entity], payload.model_dump())
            entity_catalog.validate_entity(conn, _KIND[entity], data)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        try:
            item = db.update(conn, entity, item_id, data)
        except sqlite3.IntegrityError as e:
            raise HTTPException(409, f"数据冲突：{e}") from e
        if not item:
            raise HTTPException(404, "记录不存在")
        return db.enrich_course(item) if entity == "courses" else item

    @router.delete(f"/{entity}/{{item_id}}", name=f"delete_{entity}")
    def delete_item(item_id: int, conn: sqlite3.Connection = Depends(get_db)):
        if not db.delete(conn, entity, item_id):
            raise HTTPException(404, "记录不存在")
        return {"ok": True}


_make_routes("teachers", TeacherIn)
_make_routes("classes", ClassIn)
_make_routes("courses", CourseIn)

PLAN_SELECT = f"""
SELECT p.*, cl.name AS class_name, cl.grade AS class_grade,
       co.name AS course_name, co.grade AS course_grade,
       {db.COURSE_LABEL_SQL} AS course_label,
       t.name AS teacher_name
FROM plans p
JOIN classes cl ON cl.id = p.class_id
JOIN courses co ON co.id = p.course_id
JOIN teachers t ON t.id = p.teacher_id
ORDER BY p.id
"""


def _check_refs(conn: sqlite3.Connection, p: PlanIn) -> None:
    for table, rid, label in (("classes", p.class_id, "班级"),
                              ("courses", p.course_id, "课程"),
                              ("teachers", p.teacher_id, "老师")):
        if not db.row(conn, f"SELECT id FROM {table} WHERE id = ?", (rid,)):
            raise HTTPException(400, f"{label}不存在（id={rid}）")


def _check_grade_match(conn: sqlite3.Connection, p: PlanIn) -> None:
    cl = db.row(conn, "SELECT id, name, grade FROM classes WHERE id = ?", (p.class_id,))
    co = db.row(conn, "SELECT id, name, grade FROM courses WHERE id = ?", (p.course_id,))
    if not cl or not co:
        return
    cg = (cl.get("grade") or "").strip()
    kg = (co.get("grade") or "").strip()
    if cg and kg and cg != kg:
        raise HTTPException(
            400,
            f"班级「{cl['name']}」年级为「{cg}」，与课程「{db.course_label(co)}」不一致",
        )


@router.get("/plans")
def list_plans(conn: sqlite3.Connection = Depends(get_db)):
    return db.rows(conn, PLAN_SELECT)


@router.get("/plans/{plan_id}")
def get_plan(plan_id: int, conn: sqlite3.Connection = Depends(get_db)):
    item = db.row(conn, PLAN_SELECT.replace("ORDER BY p.id", "WHERE p.id = ?"), (plan_id,))
    if not item:
        raise HTTPException(404, "记录不存在")
    return item


@router.post("/plans", status_code=201)
def create_plan(payload: PlanIn, conn: sqlite3.Connection = Depends(get_db)):
    _check_refs(conn, payload)
    _check_grade_match(conn, payload)
    try:
        created = db.insert(conn, "plans", payload.model_dump())
    except sqlite3.IntegrityError as e:
        raise HTTPException(409, "该班级此课程已有授课计划，请直接修改原计划") from e
    return db.row(conn, PLAN_SELECT.replace("ORDER BY p.id", "WHERE p.id = ?"), (created["id"],))


@router.put("/plans/{plan_id}")
def update_plan(plan_id: int, payload: PlanIn, conn: sqlite3.Connection = Depends(get_db)):
    _check_refs(conn, payload)
    _check_grade_match(conn, payload)
    try:
        item = db.update(conn, "plans", plan_id, payload.model_dump())
    except sqlite3.IntegrityError as e:
        raise HTTPException(409, "该班级此课程已有授课计划") from e
    if not item:
        raise HTTPException(404, "记录不存在")
    return db.row(conn, PLAN_SELECT.replace("ORDER BY p.id", "WHERE p.id = ?"), (plan_id,))


@router.delete("/plans/{plan_id}")
def delete_plan(plan_id: int, conn: sqlite3.Connection = Depends(get_db)):
    plan = db.row(conn, "SELECT * FROM plans WHERE id = ?", (plan_id,))
    if not plan:
        raise HTTPException(404, "记录不存在")
    # 级联清理：指向该 (班级, 课程) 的 plan_fixed 约束随计划一并删除，
    # 否则残留无法满足的固定要求（INV-7 会判定课表非法）
    conn.execute(
        "DELETE FROM constraints WHERE type = 'plan_fixed' AND class_id = ? AND course_id = ?",
        (plan["class_id"], plan["course_id"]))
    db.delete(conn, "plans", plan_id)
    return {"ok": True}


class SettingsIn(BaseModel):
    days_per_week: int | None = Field(default=None, ge=1, le=7)
    periods_per_day: int | None = Field(default=None, ge=1, le=16)
    morning_periods: int | None = Field(default=None, ge=0, le=16)


@router.get("/settings")
def read_settings(conn: sqlite3.Connection = Depends(get_db)):
    return db.get_settings(conn)


@router.put("/settings")
def write_settings(payload: SettingsIn, conn: sqlite3.Connection = Depends(get_db)):
    data = {k: v for k, v in payload.model_dump().items() if v is not None}
    s = db.set_settings(conn, data)
    if s["morning_periods"] > s["periods_per_day"]:
        raise HTTPException(400, "上午节数不能大于每天节数")
    return s


@router.get("/meta/summary")
def summary(conn: sqlite3.Connection = Depends(get_db)):
    """LLM 上下文与前端下拉数据源：实体清单 + 排课设置。"""
    courses = [db.enrich_course(c) for c in db.rows(conn, "SELECT * FROM courses ORDER BY id")]
    return {
        "teachers": db.teachers_with_teaching(conn),
        "classes": db.rows(conn, "SELECT * FROM classes ORDER BY id"),
        "courses": courses,
        "settings": db.get_settings(conn),
    }


@router.get("/meta/entities")
def entity_schema():
    """主数据 entity catalog schema（与 LLM / 工具总线同源）。"""
    from .. import entity_catalog
    return entity_catalog.ui_schema()


@router.get("/meta/views")
def view_schema():
    """列表列 + 课表轴（表示层与工具同源）。"""
    from .. import view_catalog
    return view_catalog.ui_schema()


class ResetIn(BaseModel):
    confirm: bool = False


@router.post("/meta/reset")
def reset_master(payload: ResetIn, conn: sqlite3.Connection = Depends(get_db)):
    """清空老师/班级/课程/计划（级联课表）以及约束；settings 恢复默认。"""
    if not payload.confirm:
        raise HTTPException(400, "清空主数据需要 confirm=true")
    db.wipe_master_data(conn, reset_settings=True)
    return {"ok": True}
