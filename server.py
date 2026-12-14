import asyncio
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Dict, Any, List, Optional

BASE_DIR = Path(__file__).resolve().parent
venv_site_packages = BASE_DIR / ".venv" / "Lib" / "site-packages"
if venv_site_packages.exists() and str(venv_site_packages) not in sys.path:
    sys.path.insert(0, str(venv_site_packages))

# On Windows, use SelectorEventLoop to prevent WinError 64 / socket disconnection issues
if sys.platform == "win32":
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    except Exception:
        pass

from fastapi import FastAPI, UploadFile, File, Form, WebSocket, WebSocketDisconnect, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, Response, RedirectResponse

from fastapi.staticfiles import StaticFiles

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "outputs"
STATIC_DIR = BASE_DIR / "static"

UPLOAD_DIR.mkdir(exist_ok=True)
OUTPUT_DIR.mkdir(exist_ok=True)
STATIC_DIR.mkdir(exist_ok=True)

app = FastAPI(title="tunemusic Pro Authentic Reconstructed Engine")

def silence_windows_socket_closed(loop, context):
    exception = context.get('exception')
    if isinstance(exception, OSError) and getattr(exception, 'winerror', None) in (64, 121, 10054):
        return  # Suppress harmless Windows client disconnect noise
    try:
        loop.default_exception_handler(context)
    except Exception:
        pass

@app.on_event("startup")
async def startup_event():
    try:
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(silence_windows_socket_closed)
    except Exception:
        pass

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from stageprompter_engine import router as stageprompter_router
app.include_router(stageprompter_router)

from admin_license_panel import router as admin_router
app.include_router(admin_router)

from studio_ai_engine import router as studio_ai_router
app.include_router(studio_ai_router)

from license_engine import (
    get_system_hwid,
    load_installed_license,
    save_license,
    remove_license,
    verify_license_key
)
from account_engine import (
    authenticate_account,
    validate_active_session,
)
from plans_engine import list_plans, upsert_plan, delete_plan
from chat_engine import support_hub
from admin_license_panel import ADMIN_SECRET

# =============================================================================
# 0. CRYPTOGRAPHIC HARDWARE LICENSING & ANTI-PIRACY GATEKEEPER
# =============================================================================
@app.middleware("http")
async def license_gatekeeper_middleware(request, call_next):
    path = request.url.path
    
    # Allow license management endpoints, admin panel, installer download, static assets, media, and UI shells
    if (
        path.startswith("/api/license")
        or path.startswith("/api/auth")
        or path.startswith("/api/tv")
        or path.startswith("/api/plans")
        or path.startswith("/api/support")
        or path.startswith("/api/studio-ai")
        or (path in ("/api/stageprompter/ai-sync", "/api/stageprompter/transcribe") and request.headers.get("x-tunemusic-desktop") == "1")
        or path.startswith("/admin")
        or path.startswith("/api/admin")
        or path.startswith("/download")
        or path.startswith("/stageprompter")
        or path.startswith("/app")
        or path.startswith("/studio")
        or path.startswith("/tv")
        or path.startswith("/telao")
        or path.startswith("/assets")
        or path.startswith("/fonts")
        or path.startswith("/img")
        or path.startswith("/uploads")
        or path.startswith("/output")
        or path in ("/", "/tunemusic", "/tunemusic/", "/pt", "/pt/", "/presentation", "/favicon.ico", "/LOGO.png", "/manifest.json", "/sw.js")
    ):
        return await call_next(request)
    
    # Enforce license for heavy processing & data operations
    if path.startswith("/split/tracks") or path.startswith("/api/stageprompter/video") or (path.startswith("/api/stageprompter/") and request.method in ("POST", "PUT", "DELETE")):
        # 1. Check Artist Account session token first (1 PC + 1 Mobile, single live session)
        acc_token = (request.headers.get("x-account-token") or "").strip()
        if not acc_token:
            auth_h = (request.headers.get("authorization") or "").strip()
            if auth_h.startswith("Bearer TMACC-"):
                acc_token = auth_h[7:].strip()
        if acc_token:
            ok_acc, msg_acc, info_acc = validate_active_session(acc_token)
            if ok_acc:
                return await call_next(request)
            if msg_acc == "SESSION_REPLACED":
                return JSONResponse(
                    status_code=401,
                    content={
                        "code": "SESSION_REPLACED",
                        "detail": (info_acc or {}).get("message", "Sua conta foi aberta em outro aparelho."),
                        "active_device_name": (info_acc or {}).get("active_device_name", ""),
                    }
                )

        is_licensed, info = load_installed_license()
        if not is_licensed:
            # Check client header (for Web clients or remote requests)
            client_key = request.headers.get("x-license-key") or request.headers.get("authorization", "").replace("Bearer ", "").strip()
            client_hwid = request.headers.get("x-license-hwid", "").strip()
            if client_key and client_hwid:
                valid, msg, payload = verify_license_key(client_key, client_hwid)
                if valid:
                    return await call_next(request)

            return JSONResponse(
                status_code=403,
                content={
                    "detail": "Acesso Bloqueado: Este computador/dispositivo não possui licença ativa do tunemusic Pro.",
                    "hwid": get_system_hwid(),
                    "message": info.get("message", "Licença necessária para executar esta ação.")
                }
            )

    return await call_next(request)


OFFICIAL_INSTALLER_URL = "https://github.com/appwillb/musicsepara/releases/download/v1.0.0/tunemusic.Pro.Setup.1.0.0.exe"
OFFICIAL_MAC_INSTALLER_URL = "https://github.com/appwillb/musicsepara/releases/download/v1.0.0/tunemusic.Pro-1.0.0-arm64.dmg"

@app.get("/download/installer")
async def download_installer():
    """Serves official Windows Desktop Setup via high-speed global CDN redirect."""
    return RedirectResponse(url=OFFICIAL_INSTALLER_URL, status_code=302)


@app.get("/download/installer-mac")
async def download_installer_mac():
    """Serves official macOS Desktop DMG via high-speed global CDN redirect."""
    return RedirectResponse(url=OFFICIAL_MAC_INSTALLER_URL, status_code=302)


@app.post("/api/auth/login")
async def artist_account_login(request: Request):
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Payload JSON inválido.")

    ok, msg, data = authenticate_account(
        login=body.get("login", ""),
        password=body.get("password", ""),
        device_id=body.get("device_id", ""),
        device_type=body.get("device_type", "desktop"),
        device_name=body.get("device_name", ""),
        force_replace=bool(body.get("force_replace", False)),
    )
    if not ok:
        code = (data or {}).get("code", "AUTH_ERROR")
        status = 409 if code in ("DEVICE_LIMIT", "SWAP_COOLDOWN") else 401
        return JSONResponse(status_code=status, content={"ok": False, "error": msg, "code": code, **(data or {})})

    return {"ok": True, "message": msg, **(data or {})}


@app.get("/api/auth/session")
async def artist_account_session(request: Request):
    token = (request.headers.get("x-account-token") or request.query_params.get("token") or "").strip()
    if not token:
        auth_h = (request.headers.get("authorization") or "").strip()
        if auth_h.startswith("Bearer TMACC-"):
            token = auth_h[7:].strip()
    if not token:
        return JSONResponse(status_code=401, content={"ok": False, "licensed": False, "code": "NO_TOKEN"})

    ok, msg, info = validate_active_session(token)
    if not ok:
        return JSONResponse(
            status_code=401,
            content={
                "ok": False,
                "licensed": False,
                "code": (info or {}).get("code", "INVALID_SESSION"),
                "message": (info or {}).get("message", msg),
            },
        )

    exp_date = info.get("expires_at")
    return {
        "ok": True,
        "licensed": True,
        "pro": True,
        "active": True,
        "auth_mode": "account",
        "account_id": info["account_id"],
        "client": info["name"],
        "nome": info["name"],
        "login": info["login"],
        "plan": info.get("plan", "Pro Mensal"),
        "exp": exp_date if exp_date else "Vitalícia",
        "expires": exp_date if exp_date else "Vitalícia",
        "issued": (info.get("issued_at") or "")[:10] or "-",
        "hwid": info.get("device_id", ""),
        "device_type": info.get("device_type", "desktop"),
        "devices": info.get("devices", {}),
    }


@app.get("/api/license/status")
async def get_license_status(request: Request):
    # 1. Check Artist Account session token first
    acc_token = (request.headers.get("x-account-token") or request.query_params.get("token") or "").strip()
    if acc_token:
        ok_acc, msg_acc, info_acc = validate_active_session(acc_token)
        if ok_acc and info_acc:
            exp_date = info_acc.get("expires_at")
            return {
                "licensed": True,
                "pro": True,
                "active": True,
                "auth_mode": "account",
                "account_id": info_acc["account_id"],
                "hwid": info_acc.get("device_id", ""),
                "client": info_acc["name"],
                "nome": info_acc["name"],
                "login": info_acc["login"],
                "plan": info_acc.get("plan", "Pro Mensal"),
                "exp": exp_date if exp_date else "Vitalícia",
                "expires": exp_date if exp_date else "Vitalícia",
                "issued": (info_acc.get("issued_at") or "")[:10] or "-",
                "devices": info_acc.get("devices", {}),
            }
        elif msg_acc == "SESSION_REPLACED":
            return {
                "licensed": False,
                "pro": False,
                "active": False,
                "code": "SESSION_REPLACED",
                "message": (info_acc or {}).get("message", "Sua conta foi aberta em outro aparelho."),
                "hwid": (request.headers.get("x-license-hwid") or request.query_params.get("hwid") or "").strip(),
            }

    client_key = (request.headers.get("x-license-key") or request.query_params.get("key") or "").strip()
    client_hwid = (request.headers.get("x-license-hwid") or request.query_params.get("hwid") or "").strip()
    
    if client_key and client_hwid:
        valid, msg, payload = verify_license_key(client_key, client_hwid)
        if valid and payload:
            exp_date = payload.get("expires")
            return {
                "licensed": True,
                "pro": True,
                "active": True,
                "hwid": client_hwid,
                "client": payload.get("client", "tunemusic Pro"),
                "nome": payload.get("client", "tunemusic Pro"),
                "email": payload.get("email", ""),
                "plan": payload.get("plan", "tunemusic Pro"),
                "issued": payload.get("issued", ""),
                "expires": exp_date,
                "exp": exp_date,
                "expiracao": exp_date or "Vitalícia",
                "expiresDisplay": payload.get("expiresDisplay") or (f"Válido até {exp_date}" if exp_date else "Vitalícia (Sem expiração)"),
                "isLifetime": not bool(exp_date),
                "message": msg
            }
        else:
            return {
                "licensed": False,
                "pro": False,
                "active": False,
                "hwid": client_hwid,
                "message": msg or "Licença inválida ou expirada."
            }

    # Desktop local fallback only if physical local license file exists
    is_licensed, info = load_installed_license()
    if is_licensed:
        return info

    return {
        "licensed": False,
        "pro": False,
        "active": False,
        "hwid": get_system_hwid(),
        "message": "Nenhuma licença informada neste navegador."
    }


@app.get("/api/license/hwid")
async def get_license_hwid():
    return {
        "hwid": get_system_hwid()
    }


@app.post("/api/license/verify")
async def verify_license_endpoint(data: dict):
    key = data.get("key", "").strip()
    hwid = data.get("hwid", "").strip()
    if not key or not hwid:
        raise HTTPException(status_code=400, detail="Chave e ID do computador/dispositivo são obrigatórios.")
    
    is_valid, msg, payload = verify_license_key(key, hwid)
    if not is_valid:
        raise HTTPException(status_code=400, detail=msg)
    
    return {
        "ok": True,
        "message": msg,
        "payload": payload
    }


@app.post("/api/license/activate")
async def activate_license(data: dict):
    key = data.get("key", "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="Chave de licença não fornecida.")
    
    success, message, payload = save_license(key)
    if not success:
        raise HTTPException(status_code=400, detail=message)
    
    return {
        "ok": True,
        "message": message,
        "payload": payload
    }


@app.post("/api/license/reset")
async def reset_license(data: Optional[dict] = None):
    remove_license()
    return {
        "ok": True,
        "message": "Licença desinstalada com sucesso."
    }

tasks: Dict[str, Dict[str, Any]] = {}
active_connections: Dict[str, List[tuple]] = {}

# 1. Server Discovery API
@app.get("/split/get_server")
async def get_server():
    return {
        "server": "1",
        "statusCode": 200,
        "data": {
            "server": "1"
        }
    }


# 2. Upload and split initiation
@app.post("/split/tracks")
async def upload_split_tracks(file: UploadFile = File(...), model: int = Form(1)):
    task_id = str(uuid.uuid4())
    task_key = str(uuid.uuid4())[:8]
    ext = Path(file.filename).suffix or ".mp3"
    input_file_path = UPLOAD_DIR / f"{task_id}{ext}"

    with open(input_file_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    task_info = {
        "id": task_id,
        "key": task_key,
        "filename": file.filename,
        "status": "process",
        "progress": 0,
        "model": model,
        "s": "",
        "tonality": "C",
        "bpm": 120
    }
    tasks[task_id] = task_info

    # Start background task
    asyncio.create_task(run_demucs_task(task_id, input_file_path, model))

    return task_info


@app.get("/split/status/{task_id}")
async def get_task_status(task_id: str):
    if task_id in tasks:
        return tasks[task_id]
    task_out_dir = OUTPUT_DIR / task_id
    if task_out_dir.exists() and (task_out_dir / "vocal.wav").exists() and (task_out_dir / "music.wav").exists():
        task_info = {
            "id": task_id,
            "key": "stem",
            "filename": "Audio",
            "status": "ready",
            "progress": 100,
            "tonality": "C",
            "bpm": 120
        }
        tasks[task_id] = task_info
        return task_info
    raise HTTPException(status_code=404, detail="Tarefa não encontrada")

async def broadcast_ws(task_id: str, message: dict):
    if task_id in active_connections:
        for ws, ident_raw in active_connections[task_id]:
            try:
                await ws.send_json({
                    "identifier": ident_raw,
                    "message": message
                })
            except Exception:
                pass


MODAL_GPU_URL = os.getenv("MODAL_GPU_URL", "")
MODAL_TUNE_URL = os.getenv("MODAL_TUNE_URL", "")


async def run_demucs_task(task_id: str, input_path: Path, model: int):
    task_out_dir = OUTPUT_DIR / task_id
    task_out_dir.mkdir(exist_ok=True)

    tasks[task_id]["status"] = "processing"
    tasks[task_id]["progress"] = 10
    await broadcast_ws(task_id, {"status": "processing", "progress": 10})

    # Optional remote Modal GPU only if explicitly specified by user via environment
    if MODAL_GPU_URL:
        try:
            import httpx
            import base64

            await broadcast_ws(task_id, {"status": "processing", "progress": 30})
            print(f"[{task_id}] Enviando audio para Modal GPU...")

            audio_data = input_path.read_bytes()
            async with httpx.AsyncClient(timeout=60.0) as client:
                resp = await client.post(
                    MODAL_GPU_URL,
                    content=audio_data,
                    headers={"Content-Type": "application/octet-stream"}
                )

            if resp.status_code == 200:
                data = resp.json()
                if data.get("status") == "success":
                    vocal_bytes = base64.b64decode(data["vocals_b64"])
                    music_bytes = base64.b64decode(data["no_vocals_b64"])

                    (task_out_dir / "vocal.wav").write_bytes(vocal_bytes)
                    (task_out_dir / "music.wav").write_bytes(music_bytes)

                    tasks[task_id]["status"] = "ready"
                    tasks[task_id]["progress"] = 100
                    await broadcast_ws(task_id, {
                        "status": "ready",
                        "id": task_id,
                        "key": tasks[task_id]["key"],
                        "tonality": "C",
                        "bpm": 120
                    })
                    print(f"[{task_id}] Processamento concluído via Modal GPU com sucesso!")
                    return
        except Exception as e:
            print(f"[{task_id}] Modal ignorado, executando localmente:", e)

    # Execução 100% Local (com aceleração NVIDIA RTX CUDA se disponível)
    import torch
    device = "cuda" if torch.cuda.is_available() else "cpu"
    device_name = torch.cuda.get_device_name(0) if device == "cuda" else "CPU Multi-Core"
    print(f"[{task_id}] Processamento LOCAL com Demucs v4 em tempo real (Hardware: {device.upper()} - {device_name})...")

    cores = "1" if device == "cuda" else str(max(1, (os.cpu_count() or 2)))
    cmd = [
        sys.executable,
        "-m",
        "demucs.separate",
        "-n", "htdemucs",
        "-d", device,
        "--shifts", "0",
        "--overlap", "0.1",
        "-j", cores,
        "--clip-mode", "clamp",
        "--filename", "{stem}.{ext}",
        "-o", str(task_out_dir),
        str(input_path),
    ]

    if model == 1:
        cmd.extend(["--two-stems", "vocals"])

    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        # Background progress ticker while Demucs is computing
        async def progress_ticker():
            current_p = 15
            while process.returncode is None:
                await asyncio.sleep(2)
                if current_p < 90:
                    current_p += 15
                    tasks[task_id]["progress"] = current_p
                    await broadcast_ws(task_id, {"status": "processing", "progress": current_p})

        ticker_task = asyncio.create_task(progress_ticker())

        stdout, stderr = await process.communicate()
        ticker_task.cancel()

        if process.returncode != 0:
            err_msg = stderr.decode(errors="ignore")
            print("Demucs error:", err_msg)
            await broadcast_ws(task_id, {"status": "error", "message": "Falha na separação: " + err_msg[:100]})
            return

        # Map stems
        for root, _, files in os.walk(task_out_dir):
            for f in files:
                p = Path(root) / f
                if f.startswith("vocals."):
                    shutil.copy2(p, task_out_dir / "vocal.wav")
                elif f.startswith("no_vocals."):
                    shutil.copy2(p, task_out_dir / "music.wav")
                elif f.startswith("bass."):
                    shutil.copy2(p, task_out_dir / "bass.wav")
                elif f.startswith("drums."):
                    shutil.copy2(p, task_out_dir / "drums.wav")
                elif f.startswith("other."):
                    shutil.copy2(p, task_out_dir / "other.wav")
                    if not (task_out_dir / "music.wav").exists():
                        shutil.copy2(p, task_out_dir / "music.wav")

        tasks[task_id]["status"] = "ready"
        tasks[task_id]["progress"] = 100
        await broadcast_ws(task_id, {
            "status": "ready",
            "id": task_id,
            "key": tasks[task_id]["key"],
            "tonality": "C",
            "bpm": 120
        })
        print(f"[{task_id}] Processamento concluído com sucesso!")

    except Exception as e:
        print("Task error:", e)
        await broadcast_ws(task_id, {"status": "error", "message": str(e)})

# 3. ActionCable WebSocket Endpoint
@app.websocket("/cable")
async def websocket_cable(websocket: WebSocket):
    requested_subprotocols = websocket.headers.get("sec-websocket-protocol", "").split(",")
    subprotocol = "actioncable-v1-json" if any("actioncable-v1-json" in s for s in requested_subprotocols) else None
    await websocket.accept(subprotocol=subprotocol)
    await websocket.send_json({"type": "welcome"})
    subscribed_task_id = None

    async def ping_loop():
        import time
        try:
            while True:
                await asyncio.sleep(3)
                await websocket.send_json({"type": "ping", "message": int(time.time())})
        except Exception:
            pass

    ping_task = asyncio.create_task(ping_loop())

    try:
        while True:
            data = await websocket.receive_text()
            msg = json.loads(data)
            cmd = msg.get("command")

            if cmd == "subscribe":
                ident_raw = msg.get("identifier", "{}")
                try:
                    ident = json.loads(ident_raw)
                    subscribed_task_id = ident.get("id")
                    if subscribed_task_id not in active_connections:
                        active_connections[subscribed_task_id] = []
                    active_connections[subscribed_task_id].append((websocket, ident_raw))

                    await websocket.send_json({
                        "type": "confirm_subscription",
                        "identifier": ident_raw
                    })

                    # If task already finished, emit ready immediately
                    if subscribed_task_id in tasks and tasks[subscribed_task_id]["status"] == "ready":
                        await websocket.send_json({
                            "identifier": ident_raw,
                            "message": {
                                "status": "ready",
                                "id": subscribed_task_id,
                                "key": tasks[subscribed_task_id]["key"],
                                "tonality": "C",
                                "bpm": 120
                            }
                        })
                except Exception as e:
                    print("Subscribe parse error:", e)

            elif cmd == "message":
                pass

    except WebSocketDisconnect:
        pass
    finally:
        ping_task.cancel()
        if subscribed_task_id and subscribed_task_id in active_connections:
            active_connections[subscribed_task_id] = [
                conn for conn in active_connections[subscribed_task_id] if conn[0] != websocket
            ]


# 3.5 Stage Cast — Real-Time Mobile-to-TV Pairing & Sync (WebSocket Rooms)
import random
import re
import time

STAGE_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
stage_cast_rooms: Dict[str, Dict[str, Any]] = {}


def _normalize_room_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", (raw or "").upper())[:8]
    return cleaned


def _generate_room_code(length: int = 4) -> str:
    for _ in range(50):
        code = "".join(random.choice(STAGE_CODE_ALPHABET) for _ in range(length))
        if code not in stage_cast_rooms:
            return code
    return "".join(random.choice(STAGE_CODE_ALPHABET) for _ in range(6))


def _get_or_create_stage_room(code: str) -> Dict[str, Any]:
    now = time.time()
    # Prune stale empty rooms older than 6 hours
    stale = [
        k for k, v in stage_cast_rooms.items()
        if not v["receivers"] and not v["controllers"] and (now - v.get("last_activity", now)) > 21600
    ]
    for k in stale:
        stage_cast_rooms.pop(k, None)

    room = stage_cast_rooms.get(code)
    if room is None:
        room = {
            "code": code,
            "receivers": set(),
            "controllers": set(),
            "last_state": None,
            "created_at": now,
            "last_activity": now,
        }
        stage_cast_rooms[code] = room
    else:
        room["last_activity"] = now
    return room


async def _broadcast_room_status(room: Dict[str, Any]):
    payload = {
        "type": "room_status",
        "code": room["code"],
        "tv_count": len(room["receivers"]),
        "controller_count": len(room["controllers"]),
    }
    dead = []
    for ws in list(room["receivers"]) + list(room["controllers"]):
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        room["receivers"].discard(ws)
        room["controllers"].discard(ws)


@app.post("/api/tv/create-room")
async def create_tv_room(request: Request):
    requested = ""
    try:
        body = await request.json()
        if isinstance(body, dict):
            requested = _normalize_room_code(body.get("code", ""))
    except Exception:
        pass
    code = requested if len(requested) >= 4 else _generate_room_code(4)
    room = _get_or_create_stage_room(code)
    return {
        "ok": True,
        "code": code,
        "tv_count": len(room["receivers"]),
        "controller_count": len(room["controllers"]),
        "tv_url": f"/tv?code={code}",
        "pair_url": f"/app?tv={code}",
    }


@app.get("/api/tv/room/{code}")
async def get_tv_room_status(code: str):
    norm = _normalize_room_code(code)
    room = stage_cast_rooms.get(norm)
    if not room:
        return {"ok": True, "exists": False, "code": norm, "tv_count": 0, "controller_count": 0}
    return {
        "ok": True,
        "exists": True,
        "code": norm,
        "tv_count": len(room["receivers"]),
        "controller_count": len(room["controllers"]),
    }


@app.websocket("/ws/stage/{code}")
async def websocket_stage_cast(websocket: WebSocket, code: str):
    norm = _normalize_room_code(code)
    if len(norm) < 4:
        await websocket.close(code=1008)
        return

    role = (websocket.query_params.get("role") or "tv").lower()
    if role not in ("tv", "controller"):
        role = "tv"

    await websocket.accept()
    room = _get_or_create_stage_room(norm)
    if role == "controller":
        room["controllers"].add(websocket)
    else:
        room["receivers"].add(websocket)

    await _broadcast_room_status(room)

    # Immediately send cached state to newly joined TV
    if role == "tv" and room["last_state"] is not None:
        try:
            await websocket.send_json({"type": "update", "state": room["last_state"]})
        except Exception:
            pass

    try:
        while True:
            raw = await websocket.receive_text()
            room["last_activity"] = time.time()
            try:
                msg = json.loads(raw)
            except Exception:
                continue

            mtype = msg.get("type")
            if mtype == "ping":
                await websocket.send_json({"type": "pong", "ts": int(time.time())})
            elif mtype == "update" and "state" in msg:
                room["last_state"] = msg["state"]
                dead = []
                for tv_ws in list(room["receivers"]):
                    if tv_ws is websocket:
                        continue
                    try:
                        await tv_ws.send_json({"type": "update", "state": msg["state"]})
                    except Exception:
                        dead.append(tv_ws)
                for d in dead:
                    room["receivers"].discard(d)
            elif mtype in ("key", "stopwatchBox"):
                dead = []
                for ctrl_ws in list(room["controllers"]):
                    if ctrl_ws is websocket:
                        continue
                    try:
                        await ctrl_ws.send_json(msg)
                    except Exception:
                        dead.append(ctrl_ws)
                for d in dead:
                    room["controllers"].discard(d)
            elif mtype == "request_state":
                if room["last_state"] is not None:
                    await websocket.send_json({"type": "update", "state": room["last_state"]})
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        room["receivers"].discard(websocket)
        room["controllers"].discard(websocket)
        await _broadcast_room_status(room)


# 4. Audio Stem Delivery API & Helpers
def ensure_mp3_converted(wav_path: Path, mp3_path: Path):
    if mp3_path.exists():
        return
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        bundled = BASE_DIR / "bin" / "ffmpeg.exe"
        if bundled.exists():
            ffmpeg_bin = str(bundled)
    if ffmpeg_bin:
        try:
            subprocess.run(
                [ffmpeg_bin, "-y", "-i", str(wav_path), "-codec:a", "libmp3lame", "-b:a", "320k", str(mp3_path)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL
            )
            if mp3_path.exists():
                return
        except Exception:
            pass

    try:
        import lameenc
        import numpy as np
        import soundfile as sf
        data, sr = sf.read(str(wav_path), dtype="int16")
        if data.ndim == 1:
            data = np.column_stack([data, data])
        encoder = lameenc.Encoder()
        encoder.set_bit_rate(320)
        encoder.set_in_sample_rate(sr)
        encoder.set_channels(data.shape[1])
        encoder.set_quality(2)
        mp3_bytes = encoder.encode(data.tobytes()) + encoder.flush()
        with open(mp3_path, "wb") as f:
            f.write(mp3_bytes)
    except Exception as e:
        print(f"Error encoding MP3 for {wav_path}: {e}")

def ensure_mix_created(task_out_dir: Path) -> Path:
    mix_wav = task_out_dir / "mix.wav"
    if mix_wav.exists():
        return mix_wav
    vocal_wav = task_out_dir / "vocal.wav"
    if not vocal_wav.exists():
        vocal_wav = task_out_dir / "vocals.wav"
    music_wav = task_out_dir / "music.wav"
    if not music_wav.exists():
        music_wav = task_out_dir / "instrumental.wav"

    if vocal_wav.exists() and music_wav.exists():
        try:
            import numpy as np
            import soundfile as sf
            v_data, sr_v = sf.read(str(vocal_wav), dtype="float32")
            m_data, sr_m = sf.read(str(music_wav), dtype="float32")
            max_len = max(len(v_data), len(m_data))
            if len(v_data) < max_len:
                v_data = np.pad(v_data, ((0, max_len - len(v_data)), (0, 0)) if v_data.ndim > 1 else (0, max_len - len(v_data)))
            if len(m_data) < max_len:
                m_data = np.pad(m_data, ((0, max_len - len(m_data)), (0, 0)) if m_data.ndim > 1 else (0, max_len - len(m_data)))
            mix_data = v_data + m_data
            peak = float(np.max(np.abs(mix_data)))
            if peak > 1.0:
                mix_data = mix_data / peak
            sf.write(str(mix_wav), mix_data, sr_v, subtype="PCM_16")
            return mix_wav
        except Exception as e:
            print("Mix error:", e)
    return vocal_wav if vocal_wav.exists() else music_wav

@app.get("/split/listen/{stem}/{task_id}/{key}")
async def listen_stem(
    stem: str,
    task_id: str,
    key: str,
    codec: Optional[str] = None,
    download: Optional[int] = None
):
    task_out_dir = OUTPUT_DIR / task_id

    if stem == "mix":
        stem_file = ensure_mix_created(task_out_dir)
    else:
        stem_file = task_out_dir / f"{stem}.wav"
        if not stem_file.exists():
            if stem == "vocal":
                alt = task_out_dir / "vocals.wav"
                if alt.exists():
                    stem_file = alt
            elif stem == "music":
                alt = task_out_dir / "instrumental.wav"
                if alt.exists():
                    stem_file = alt

    if not stem_file or not stem_file.exists():
        raise HTTPException(status_code=404, detail="Faixa não encontrada")

    # If MP3 requested
    if codec == "mp3":
        mp3_file = task_out_dir / f"{stem}.mp3"
        ensure_mp3_converted(stem_file, mp3_file)
        if mp3_file.exists():
            headers = {"Content-Disposition": f'attachment; filename="{stem}.mp3"'}
            return FileResponse(
                mp3_file,
                media_type="audio/mpeg",
                filename=f"{stem}.mp3",
                headers=headers
            )

    # If explicit download requested for WAV
    if download == 1 or codec == "wav":
        headers = {"Content-Disposition": f'attachment; filename="{stem}.wav"'}
        return FileResponse(
            stem_file,
            media_type="audio/wav",
            filename=f"{stem}.wav",
            headers=headers
        )

    # Default: inline stream for Web Audio player preview/playback
    return FileResponse(stem_file, media_type="audio/wav")

# 5. Geolocation / User Mock Endpoints
@app.get("/geo")
async def get_geo():
    return {"ip": "127.0.0.1", "country": "BR"}

@app.get("/user/get")
async def get_user():
    return {
        "data": {
            "isMembership": True,
            "isAdmin": False
        },
        "statusCode": 200
    }

# 5.2 tunemusic & StagePrompter Routes & Integration Bridge
@app.get("/tunemusic")
@app.get("/tunemusic/")
@app.get("/pt/tunemusic")
@app.get("/pt/tunemusic/")
@app.get("/stageprompter")
@app.get("/stageprompter/")
@app.get("/pt/stageprompter")
@app.get("/pt/stageprompter/")
async def serve_stageprompter_page():
    stageprompter_file = STATIC_DIR / "stageprompter" / "index.html"
    if stageprompter_file.exists():
        return FileResponse(stageprompter_file)
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/stageprompter/presentation")
@app.get("/stageprompter/presentation/")
@app.get("/pt/stageprompter/presentation")
@app.get("/pt/stageprompter/presentation/")
async def serve_stageprompter_presentation():
    presentation_file = STATIC_DIR / "stageprompter" / "presentation.html"
    if presentation_file.exists():
        return FileResponse(presentation_file)
    return FileResponse(STATIC_DIR / "index.html")

@app.get("/api/stageprompter/vocal-tasks")
async def list_vocal_remover_tasks():
    """
    Retorna tarefas de separação do Vocal Remover para importação 1-click no StagePrompter.
    """
    result = []
    for task_id, t in tasks.items():
        if t.get("status") == "ready":
            key = t.get("key", "stem")
            result.append({
                "id": task_id,
                "filename": t.get("filename", "audio"),
                "instrumental_url": f"/split/listen/music/{task_id}/{key}",
                "vocal_url": f"/split/listen/vocal/{task_id}/{key}",
                "mix_url": f"/split/listen/mix/{task_id}/{key}",
                "bpm": t.get("bpm", 120),
                "tonality": t.get("tonality", "C")
            })
    try:
        for d in OUTPUT_DIR.iterdir():
            if d.is_dir() and d.name not in tasks:
                if (d / "music.wav").exists() or (d / "vocal.wav").exists():
                    tid = d.name
                    result.append({
                        "id": tid,
                        "filename": f"Música {tid[:8]}",
                        "instrumental_url": f"/split/listen/music/{tid}/local",
                        "vocal_url": f"/split/listen/vocal/{tid}/local",
                        "mix_url": f"/split/listen/mix/{tid}/local",
                        "bpm": 120,
                        "tonality": "C"
                    })
    except Exception:
        pass
    return result

# 6. Serve static assets
STAGEPROMPTER_DIR = STATIC_DIR / "stageprompter"
app.mount("/stageprompter", StaticFiles(directory=str(STAGEPROMPTER_DIR)), name="stageprompter")
if (STAGEPROMPTER_DIR / "fonts").exists():
    app.mount("/fonts", StaticFiles(directory=str(STAGEPROMPTER_DIR / "fonts")), name="fonts")
app.mount("/assets", StaticFiles(directory=str(STATIC_DIR / "assets")), name="assets")
app.mount("/img", StaticFiles(directory=str(STATIC_DIR / "img")), name="img")
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/output", StaticFiles(directory=str(OUTPUT_DIR)), name="output")

LANDING_PAGE_FILE = STATIC_DIR / "landing.html"

# 7. Official SaaS Landing Page & Web Studio Entry Points
@app.get("/")
async def serve_landing_page():
    if LANDING_PAGE_FILE.exists():
        return FileResponse(LANDING_PAGE_FILE)
    return FileResponse(STAGEPROMPTER_DIR / "index.html")

@app.get("/app")
@app.get("/app/")
@app.get("/studio")
@app.get("/studio/")
@app.get("/tunemusic")
@app.get("/tunemusic/")
@app.get("/pt/tunemusic")
@app.get("/pt/tunemusic/")
@app.get("/stageprompter")
@app.get("/stageprompter/")
@app.get("/pt/stageprompter")
@app.get("/pt/stageprompter/")
async def serve_main_app():
    return FileResponse(STAGEPROMPTER_DIR / "index.html")

VOCAL_TOOLS_FILE = STATIC_DIR / "vocal_tools.html"
VOCAL_TOOL_PATHS = (
    "pitch", "cutter", "joiner", "key-bpm-finder", "voice-recorder", "karaoke", "splitter-ai",
    "pt", "pt/pitch", "pt/cutter", "pt/joiner", "pt/key-bpm-finder", "pt/voice-recorder", "pt/karaoke", "pt/splitter-ai"
)

@app.get("/pt")
@app.get("/pt/")
@app.get("/vocal-tools")
@app.get("/vocal-tools/{tool_subpath:path}")
async def serve_vocal_tools(tool_subpath: str = ""):
    return FileResponse(VOCAL_TOOLS_FILE)

@app.get("/tv")
@app.get("/tv/")
@app.get("/telao")
@app.get("/telao/")
@app.get("/presentation")
@app.get("/stageprompter/presentation")
@app.get("/stageprompter/presentation/")
@app.get("/pt/stageprompter/presentation")
@app.get("/pt/stageprompter/presentation/")
async def serve_presentation_app():
    return FileResponse(STAGEPROMPTER_DIR / "presentation.html")


@app.get("/manifest.json")
@app.get("/stageprompter/manifest.json")
async def serve_pwa_manifest():
    manifest_path = STAGEPROMPTER_DIR / "manifest.json"
    if manifest_path.exists():
        return FileResponse(manifest_path, media_type="application/manifest+json")
    raise HTTPException(status_code=404)


@app.get("/sw.js")
async def serve_pwa_sw():
    sw_path = STAGEPROMPTER_DIR / "sw.js"
    if sw_path.exists():
        return FileResponse(sw_path, media_type="application/javascript")
    raise HTTPException(status_code=404)

# =============================================================================
# DYNAMIC MONTHLY PLANS & REAL-TIME SUPPORT CHAT (SITE + DESKTOP <-> ADMIN)
# =============================================================================
def _check_admin_secret(secret: str):
    if (secret or "").strip() != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Acesso administrativo não autorizado.")


@app.get("/api/plans")
async def api_public_plans():
    return {"ok": True, "plans": list_plans(only_active=True)}


@app.get("/api/admin/plans")
async def api_admin_list_plans(secret: str = ""):
    _check_admin_secret(secret)
    return {"ok": True, "plans": list_plans(only_active=False)}


@app.post("/api/admin/plans")
async def api_admin_upsert_plan(payload: Dict[str, Any]):
    _check_admin_secret(str(payload.get("admin_secret") or ""))
    plan = upsert_plan(payload)
    return {"ok": True, "plan": plan, "plans": list_plans(only_active=False)}


@app.delete("/api/admin/plans/{plan_id}")
async def api_admin_delete_plan(plan_id: str, secret: str = ""):
    _check_admin_secret(secret)
    delete_plan(plan_id)
    return {"ok": True, "plans": list_plans(only_active=False)}


@app.get("/api/support/session/{session_id}")
async def api_support_get_session(session_id: str):
    return {"ok": True, "session": support_hub.get_session(session_id)}


@app.post("/api/support/message")
async def api_support_client_message(payload: Dict[str, Any]):
    sid = str(payload.get("session_id") or "").strip()
    text = str(payload.get("text") or "").strip()
    name = str(payload.get("name") or "").strip()
    source = str(payload.get("source") or "site").strip()
    if not sid or not text:
        raise HTTPException(status_code=400, detail="session_id e text obrigatórios.")
    res = support_hub.add_message(sid, "client", text, name=name, source=source)
    if res:
        await support_hub.broadcast_message(sid, {"type": "message", "session": res["session"], "message": res["message"]})
    return {"ok": True, **(res or {})}


@app.get("/api/admin/support/sessions")
async def api_admin_support_sessions(secret: str = ""):
    _check_admin_secret(secret)
    return {"ok": True, "sessions": support_hub.list_sessions()}


@app.post("/api/admin/support/reply")
async def api_admin_support_reply(payload: Dict[str, Any]):
    _check_admin_secret(str(payload.get("admin_secret") or ""))
    sid = str(payload.get("session_id") or "").strip()
    text = str(payload.get("text") or "").strip()
    if not sid or not text:
        raise HTTPException(status_code=400, detail="session_id e text obrigatórios.")
    res = support_hub.add_message(sid, "admin", text)
    if res:
        await support_hub.broadcast_message(sid, {"type": "message", "session": res["session"], "message": res["message"]})
    return {"ok": True, **(res or {})}


@app.post("/api/admin/support/read/{session_id}")
async def api_admin_support_read(session_id: str, payload: Dict[str, Any]):
    _check_admin_secret(str(payload.get("admin_secret") or ""))
    support_hub.mark_read_admin(session_id)
    return {"ok": True}


@app.delete("/api/admin/support/session/{session_id}")
async def api_admin_support_delete(session_id: str, secret: str = ""):
    _check_admin_secret(secret)
    support_hub.delete_session(session_id)
    return {"ok": True}


@app.websocket("/ws/support/{session_id}")
async def ws_support_client(websocket: WebSocket, session_id: str):
    await websocket.accept()
    support_hub.client_sockets.setdefault(session_id, set()).add(websocket)
    try:
        await websocket.send_json({"type": "history", "session": support_hub.get_session(session_id)})
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("type") == "message":
                text = str(data.get("text") or "").strip()
                name = str(data.get("name") or "").strip()
                source = str(data.get("source") or "site").strip()
                if text:
                    res = support_hub.add_message(session_id, "client", text, name=name, source=source)
                    if res:
                        await support_hub.broadcast_message(
                            session_id,
                            {"type": "message", "session": res["session"], "message": res["message"]}
                        )
    except WebSocketDisconnect:
        pass
    finally:
        support_hub.client_sockets.get(session_id, set()).discard(websocket)


@app.websocket("/ws/admin/support")
async def ws_support_admin(websocket: WebSocket, secret: str = ""):
    if (secret or "").strip() != ADMIN_SECRET:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    support_hub.admin_sockets.add(websocket)
    try:
        await websocket.send_json({"type": "sessions", "sessions": support_hub.list_sessions()})
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("type") == "reply":
                sid = str(data.get("session_id") or "").strip()
                text = str(data.get("text") or "").strip()
                if sid and text:
                    res = support_hub.add_message(sid, "admin", text)
                    if res:
                        await support_hub.broadcast_message(
                            sid,
                            {"type": "message", "session": res["session"], "message": res["message"]}
                        )
    except WebSocketDisconnect:
        pass
    finally:
        support_hub.admin_sockets.discard(websocket)


@app.get("/{full_path:path}")
async def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("split/") or full_path.startswith("uploads/") or full_path.startswith("output/"):
        raise HTTPException(status_code=404)
    clean_path = full_path.strip("/")
    if clean_path.startswith("pt/stageprompter") or clean_path == "stageprompter" or clean_path.startswith("pt/tunemusic") or clean_path == "tunemusic":
        return FileResponse(STAGEPROMPTER_DIR / "index.html")
    if clean_path == "pt" or clean_path.startswith("pt/") or clean_path in VOCAL_TOOL_PATHS or any(clean_path.startswith(p) for p in ("vocal-tools", "pitch", "cutter", "joiner", "key-bpm-finder", "voice-recorder", "karaoke", "splitter-ai")):
        return FileResponse(VOCAL_TOOLS_FILE)
    if full_path in ("index.html",):
        return FileResponse(STAGEPROMPTER_DIR / "index.html")
    # Check in stageprompter dir first (e.g. LOGO.png, styles.css)
    sp_file = STAGEPROMPTER_DIR / full_path
    if sp_file.is_file():
        return FileResponse(sp_file)
    if "presentation" in clean_path:
        return FileResponse(STAGEPROMPTER_DIR / "presentation.html")
    # Prevent serving the legacy web app
    if full_path.startswith("assets/") or full_path.startswith("img/"):
        file_path = STATIC_DIR / full_path
        if file_path.is_file():
            return FileResponse(file_path)
    return FileResponse(STAGEPROMPTER_DIR / "index.html")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
