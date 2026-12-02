"""FastAPI application entry point."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1 import projects_router, router
from app.api.v1.eval_routes import router as eval_router
from app.api.v1.memory_routes import router as memory_router
from app.core.config import get_settings
from app.worker import get_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.resolved_data_dir.mkdir(parents=True, exist_ok=True)
    settings.workspace_root.mkdir(parents=True, exist_ok=True)
    settings.artifact_root.mkdir(parents=True, exist_ok=True)
    # SQLite (dev/demo): create tables on boot. MySQL (prod): use `alembic upgrade head`.
    if settings.db_url.startswith("sqlite"):
        import app.db.models  # noqa: F401 - registers every table on Base.metadata
        from app.db.base import Base, get_engine

        async with get_engine().begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        logger.info("sqlite schema ensured")
    worker = get_worker()
    await worker.start()
    logger.info("worker started (llm=%s)", "mock" if settings.is_mock_llm else f"openai:{settings.llm_model}")
    yield
    await worker.stop()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:3000"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["Last-Event-ID"],
    )
    app.include_router(router)
    app.include_router(projects_router)
    app.include_router(memory_router)
    app.include_router(eval_router)

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "llm": "mock" if settings.is_mock_llm else "openai"}

    return app


app = create_app()


def main() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=settings.debug)
