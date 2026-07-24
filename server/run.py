"""开发启动：python server/run.py → http://localhost:8000（文档 /docs）。"""
import uvicorn

from app.main import create_app

app = create_app()

if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
