"""The app object for FastAPI Cloud, which imports `module:app` and can't call a factory
(`pyproject.toml` [tool.fastapi]). Elsewhere uvicorn runs `app.main:create_app --factory`."""

from app.main import create_app

app = create_app()
