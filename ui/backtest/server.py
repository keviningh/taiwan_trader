"""
網頁要的資料從這裡拿：

    /api/runs                  每一次執行：填的參數、指標
    /api/runs/<名字>           DELETE 刪掉這一次，還在跑的不能刪
    /api/runs/<名字>/alerts    要注意的事
    /api/runs/<名字>/equity    權益和回撤
    /api/runs/<名字>/returns   每個交易日的累計報酬率
    /api/runs/<名字>/contracts                   跑了哪些合約
    /api/runs/<名字>/contracts/<合約>/trades     成交和來回，有哪些週期可以看
    /api/runs/<名字>/contracts/<合約>/bars/<週期>  K 棒
    /api/options               跑回測可以選什麼
    /api/job                   從網頁跑的那一次：GET 進度、POST 開始、DELETE 停止
    其他                        `static/` 裡的網頁
"""

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backtest.bars import find_periods, read_bars
from backtest.job import Job
from backtest.options import Options, read_options
from backtest.runs import (
    Contract,
    Run,
    delete_run,
    find_run,
    list_contracts,
    list_runs,
    read_alerts,
    read_days,
    read_equity,
    read_fills,
    read_returns,
    read_trips,
)

_STATIC = Path(__file__).parent / "static"


def create_app(outputs: Path) -> FastAPI:
    """`outputs` 是放每一次執行的資料夾。"""
    job = Job()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        job.stop()  # 網頁關掉，正在跑的也停，不留在背景

    app = FastAPI(lifespan=lifespan)

    def finished(name: str) -> Run:
        run = find_run(outputs, name)
        if run is None or run.metrics is None:
            raise HTTPException(404, f"no finished run named {name}")
        return run

    @app.get("/api/runs")
    def runs():
        return [run._asdict() for run in list_runs(outputs)]

    @app.delete("/api/runs/{name}")
    def delete(name: str):
        run = find_run(outputs, name)
        if run is None:
            raise HTTPException(404, f"no run named {name}")
        if run.is_running:
            raise HTTPException(409, f"{name} is still running")
        delete_run(outputs / run.name)
        return {"deleted": run.name}

    @app.get("/api/runs/{name}/alerts")
    def alerts(name: str):
        return [a._asdict() for a in read_alerts(outputs / finished(name).name)]

    @app.get("/api/runs/{name}/equity")
    def equity(name: str):
        run = finished(name)
        curve = read_equity(outputs / run.name, run.settings["initial_capital"])
        # 幾十萬點，直接轉 JSON，不讓 FastAPI 逐個檢查型別
        return JSONResponse(curve._asdict())

    @app.get("/api/runs/{name}/returns")
    def returns(name: str):
        run = finished(name)
        curve = read_returns(outputs / run.name, run.settings["initial_capital"])
        return JSONResponse(curve._asdict())

    def contracts_of(run: Run) -> list[Contract]:
        return list_contracts(outputs / run.name, run.settings["symbol"])

    def find_contract(name: str, contract: str) -> tuple[Path, Contract]:
        """這一段的資料夾和合約。"""
        run = finished(name)
        for found in contracts_of(run):
            if found.name == contract:
                return outputs / run.name / found.name, found
        raise HTTPException(404, f"{name} has no contract {contract}")

    @app.get("/api/runs/{name}/contracts")
    def contracts(name: str):
        return [c._asdict() for c in contracts_of(finished(name))]

    @app.get("/api/runs/{name}/contracts/{contract}/trades")
    def trades(name: str, contract: str):
        folder, found = find_contract(name, contract)
        return {
            "periods": find_periods(found.symbol),
            "fills": [f._asdict() for f in read_fills(folder)],
            "trips": [t._asdict() for t in read_trips(folder)],
        }

    @app.get("/api/runs/{name}/contracts/{contract}/bars/{period}")
    def bars(name: str, contract: str, period: str):
        folder, found = find_contract(name, contract)
        if period not in find_periods(found.symbol):
            raise HTTPException(404, f"{found.symbol} has no {period} bars")
        columns = read_bars(found.symbol, period, *read_days(folder))
        return JSONResponse(columns._asdict())

    @app.get("/api/options")
    def options() -> Options:
        return read_options()

    @app.get("/api/job")
    def job_status():
        return job.status()._asdict()

    @app.post("/api/job")
    def start_job(settings: dict[str, Any]):
        if not job.start(settings):
            raise HTTPException(409, "a backtest is already running")
        return job.status()._asdict()

    @app.delete("/api/job")
    def stop_job():
        job.stop()
        return job.status()._asdict()

    # 別的網站不能換個名字連進來，叫這台電腦跑東西
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def revalidate(request: Request, call_next):
        """瀏覽器每次都要問有沒有新的，不然改了網頁、重跑了回測，看到的還是舊的。"""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        return response

    app.mount("/", StaticFiles(directory=_STATIC, html=True))
    return app
