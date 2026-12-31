"""
網頁要的資料從這裡拿：

    /api/runs                  每一次執行：填的參數、指標
    /api/runs/<名字>/alerts    要注意的事
    /api/runs/<名字>/equity    權益和回撤
    其他                        `static/` 裡的網頁
"""

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backtest_ui.runs import Run, find_run, list_runs, read_alerts, read_equity

_STATIC = Path(__file__).parent / "static"


def create_app(outputs: Path) -> FastAPI:
    """`outputs` 是放每一次執行的資料夾。"""
    app = FastAPI()

    def finished(name: str) -> Run:
        run = find_run(outputs, name)
        if run is None or run.metrics is None:
            raise HTTPException(404, f"no finished run named {name}")
        return run

    @app.get("/api/runs")
    def runs():
        return [run._asdict() for run in list_runs(outputs)]

    @app.get("/api/runs/{name}/alerts")
    def alerts(name: str):
        return [a._asdict() for a in read_alerts(outputs / finished(name).name)]

    @app.get("/api/runs/{name}/equity")
    def equity(name: str):
        run = finished(name)
        curve = read_equity(outputs / run.name, run.settings["initial_capital"])
        # 幾十萬點，直接轉 JSON，不讓 FastAPI 逐個檢查型別
        return JSONResponse(curve._asdict())

    @app.middleware("http")
    async def revalidate(request: Request, call_next):
        """瀏覽器每次都要問有沒有新的，不然改了網頁、重跑了回測，看到的還是舊的。"""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/", StaticFiles(directory=_STATIC, html=True))
    return app
