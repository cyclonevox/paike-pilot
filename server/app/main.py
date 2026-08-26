"""FastAPI 应用入口：create_app(db_path) 支持测试注入临时库。"""
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, db
from .routers import chat, constraints, export, import_xlsx, meta, schedule, tools


def create_app(db_path=None) -> FastAPI:
    db.init_db(db_path)  # 启动即建表，不依赖 lifespan（TestClient 直接可用）

    app = FastAPI(title="paike-pilot", version="0.1.0")
    app.state.db_path = db_path

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
    )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        parts = []
        for e in exc.errors():
            loc = ".".join(str(x) for x in e["loc"] if x not in ("body",))
            parts.append(f"{loc or '参数'}: {e['msg']}")
        return JSONResponse(status_code=422,
                            content={"detail": "请求参数错误：" + "；".join(parts)})

    for m in (meta, constraints, schedule, chat, export, import_xlsx, tools):
        app.include_router(m.router)

    @app.get("/api/health")
    def health():
        return {"ok": True, "llm": {
            "provider": config.LLM_PROVIDER,
            "model": config.DEEPSEEK_MODEL if config.LLM_PROVIDER != "none" else None,
        }}

    return app


app = create_app()
