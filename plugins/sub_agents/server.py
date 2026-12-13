import asyncio
import json
import queue
import threading
from pathlib import Path
from typing import Any, Optional

from src.logger import get_logger

log = get_logger("sub_agents")

STATIC_DIR = Path(__file__).parent / "webui" / "dist"
BUILD_DIR = Path(__file__).parent / "webui"


def start_server(manager, host='0.0.0.0', port=8081, i18n: Optional[Any] = None):
    try:
        import socketio
        from fastapi import FastAPI
        from fastapi.responses import HTMLResponse
        from fastapi.staticfiles import StaticFiles
    except ImportError:
        log.warning("Sub-agents WebUI requires fastapi, uvicorn, python-socketio")
        log.info("Install with: pip install fastapi uvicorn python-socketio")
        return

    if not STATIC_DIR.exists() or not (STATIC_DIR / "index.html").exists():
        log.warning("Sub-agents WebUI not built. Run:")
        log.info(f"cd {BUILD_DIR} && npm install && npm run build")
        return

    sio = socketio.AsyncServer(async_mode='asgi', cors_allowed_origins='*')
    dashboard_title = "Sub-Agents Dashboard"
    if i18n:
        dashboard_title = i18n.t("dashboard_title")
    app = FastAPI(title=dashboard_title)

    event_queue = queue.Queue()

    def manager_callback(event, data):
        event_queue.put((event, data))

    manager.set_event_callback(manager_callback)

    @app.get("/api/agents")
    async def list_agents():
        agents_data = [a.to_dict() for a in manager.agents.values()]
        return {"agents": agents_data}

    @app.get("/api/agents/{agent_id}")
    async def get_agent(agent_id: str):
        agent = manager.agents.get(agent_id)
        if not agent:
            return {"error": "Agent not found"}
        return {"agent": agent.to_dict()}

    @app.get("/api/agents/{agent_id}/history")
    async def get_agent_history(agent_id: str):
        agent = manager.agents.get(agent_id)
        if not agent:
            return {"error": "Agent not found"}
        return {"history": agent.history}

    @sio.event
    async def connect(sid, environ):
        pass

    @sio.event
    async def disconnect(sid):
        pass

    @sio.event
    async def get_agents(sid, data=None):
        agents_data = [a.to_dict() for a in manager.agents.values()]
        await sio.emit('agents:list', {'agents': agents_data}, to=sid)

    @sio.event
    async def get_agent_history(sid, data):
        agent_id = data.get('agent_id')
        agent = manager.agents.get(agent_id)
        if agent:
            await sio.emit('agent:history', {
                'agent_id': agent_id,
                'history': agent.history,
            }, to=sid)

    @sio.event
    async def clear_agent_history(sid, data):
        agent_id = data.get('agent_id')
        agent = manager.agents.get(agent_id)
        if agent:
            agent.clear_history()
            await sio.emit('agent:history:cleared', {
                'agent_id': agent_id,
            }, to=sid)

    async def broadcast_events():
        while True:
            try:
                event, data = event_queue.get(timeout=0.1)
                await sio.emit(event, data)
            except queue.Empty:
                await asyncio.sleep(0.02)

    @app.on_event("startup")
    async def startup():
        asyncio.create_task(broadcast_events())

    if (STATIC_DIR / "assets").exists():
        app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")

    @app.get("/")
    async def index():
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            content = index_path.read_text(encoding='utf-8')

            # Inject i18n translations into frontend
            if i18n:
                translations = json.dumps(i18n.get_all(), ensure_ascii=False)
                i18n_script = (
                    f'<script>window.CHIYUKI_I18N = {translations};'
                    f'window.CHIYUKI_LANG = "{i18n.language}";</script>'
                )
                content = content.replace('</head>', f'  {i18n_script}\n</head>')

                # Update page title
                content = content.replace(
                    '<title>Sub-Agents Dashboard</title>',
                    f'<title>{i18n.t("dashboard_title")}</title>',
                )

            return HTMLResponse(content)
        fallback_title = "Sub-Agents Dashboard"
        if i18n:
            fallback_title = i18n.t("dashboard_title")
        return HTMLResponse(f"<h1>{fallback_title}</h1><p>Static files not found</p>")

    socket_app = socketio.ASGIApp(sio, app)

    log.info(f"{dashboard_title}: http://{host}:{port}")

    import uvicorn
    uvicorn.run(socket_app, host=host, port=port, log_level="warning")
