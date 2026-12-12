"""Start the development server and watch only application code."""
from pathlib import Path

import uvicorn


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    uvicorn.run("app.web.main:app", reload=True, reload_dirs=[str(root / "app")])
