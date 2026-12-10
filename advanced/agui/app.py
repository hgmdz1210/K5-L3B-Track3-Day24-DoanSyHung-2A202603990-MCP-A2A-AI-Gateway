"""Web app AG-UI: POST /agent (SSE) + GET / (giao diện hai khung: timeline và chat).

Chạy (cần `day24 mock-server` đang chạy và `.env` có MCP_API_KEY / MCP_ENDPOINT):
    python -m advanced.agui.app                 # http://127.0.0.1:8090
"""

from __future__ import annotations

import argparse
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from ag_ui.core import RunAgentInput
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from student_agent.cases import CASE_ID_PATTERN
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

from .agent import CaseAgent

INDEX_HTML = Path(__file__).with_name("index.html")
DEMO_TRACE = Path("traces") / "agui-trace.jsonl"  # tách khỏi traces/trace.jsonl của bài nộp


def case_loader(root: Path):
    inputs = (root / "inputs").resolve()

    def load(case_id: str) -> dict[str, Any]:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError(f"invalid case_id {case_id!r}")
        path = (inputs / f"{case_id}.json").resolve()
        if path.parent != inputs or not path.is_file():
            raise ValueError(f"unknown case {case_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    return load


def build_app(agent: CaseAgent | None = None, *, root: Path | None = None) -> Starlette:
    """``agent`` cho test; bỏ trống thì lifespan nối tới Evidence Gateway thật theo .env."""
    root = (root or Path.cwd()).resolve()
    encoder = EventEncoder()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        if agent is not None:
            app.state.agent = agent
            yield
            return
        settings = Settings.load(root)
        contracts = Contracts(root / "contracts" / "schemas")
        async with connect_gateway(settings.mcp_endpoint, settings.team_api_key,
                                   contracts) as raw:
            app.state.agent = CaseAgent(
                solver=solve_case, gateway=ResilientGateway(raw),
                trace=TraceWriter(root / DEMO_TRACE, contracts), load_case=case_loader(root))
            yield

    async def index(request: Request) -> Response:
        return HTMLResponse(INDEX_HTML.read_text(encoding="utf-8"))

    async def cases(request: Request) -> Response:
        ids = sorted(p.stem for p in (root / "inputs").glob("*.json")
                     if CASE_ID_PATTERN.fullmatch(p.stem))
        return JSONResponse({"case_ids": ids})

    async def run_agent(request: Request) -> Response:
        try:
            run_input = RunAgentInput.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"error": "invalid RunAgentInput", "detail": str(exc)[:500]},
                                status_code=422)

        async def stream() -> AsyncIterator[str]:
            async for event in request.app.state.agent.run(run_input):
                yield encoder.encode(event)

        return StreamingResponse(stream(), media_type=encoder.get_content_type(),
                                 headers={"Cache-Control": "no-cache"})

    return Starlette(routes=[Route("/", index), Route("/cases", cases),
                             Route("/agent", run_agent, methods=["POST"])], lifespan=lifespan)


def main() -> None:
    parser = argparse.ArgumentParser(description="AG-UI timeline + chat for solve_case")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    import uvicorn

    print(f"AG-UI app: http://{args.host}:{args.port}  (trace: {DEMO_TRACE})")
    uvicorn.run(build_app(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
