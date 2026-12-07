"""
Real-time Support Chat Engine for tunemusic Pro (Website + Desktop <-> Admin Panel).
Persisted in /app/data/support_chat.json (Coolify volume safe).
"""
import json
import time
import uuid
from pathlib import Path
from typing import Dict, List, Set
from fastapi import WebSocket

DATA_DIR = Path(__file__).parent / "data"
CHAT_FILE = DATA_DIR / "support_chat.json"


def _load_chats() -> Dict[str, Dict]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not CHAT_FILE.exists():
        return {}
    try:
        with open(CHAT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_chats(chats: Dict[str, Dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(CHAT_FILE, "w", encoding="utf-8") as f:
        json.dump(chats, f, indent=2, ensure_ascii=False)


class SupportChatHub:
    def __init__(self):
        self.client_sockets: Dict[str, Set[WebSocket]] = {}
        self.admin_sockets: Set[WebSocket] = set()

    def get_session(self, session_id: str) -> Dict:
        chats = _load_chats()
        return chats.get(session_id) or {
            "session_id": session_id,
            "name": "Visitante",
            "source": "site",
            "unread_admin": 0,
            "updated_at": 0,
            "messages": [],
        }

    def list_sessions(self) -> List[Dict]:
        chats = _load_chats()
        items = list(chats.values())
        items.sort(key=lambda c: c.get("updated_at", 0), reverse=True)
        return items

    def mark_read_admin(self, session_id: str) -> None:
        chats = _load_chats()
        if session_id in chats:
            chats[session_id]["unread_admin"] = 0
            _save_chats(chats)

    def delete_session(self, session_id: str) -> bool:
        chats = _load_chats()
        if session_id in chats:
            del chats[session_id]
            _save_chats(chats)
            return True
        return False

    def add_message(self, session_id: str, sender: str, text: str, name: str = "", source: str = "site") -> Dict:
        text = str(text or "").strip()
        if not text:
            return {}
        chats = _load_chats()
        now = int(time.time() * 1000)
        sess = chats.get(session_id)
        if not sess:
            sess = {
                "session_id": session_id,
                "name": (name or "Visitante").strip() or "Visitante",
                "source": source or "site",
                "unread_admin": 0,
                "updated_at": now,
                "messages": [],
            }
        else:
            if name and name.strip() and sess.get("name") in ("", "Visitante"):
                sess["name"] = name.strip()
            if source:
                sess["source"] = source

        msg = {
            "id": uuid.uuid4().hex[:10],
            "sender": "admin" if sender == "admin" else "client",
            "text": text[:2000],
            "ts": now,
        }
        sess["messages"].append(msg)
        # Keep last 200 messages per session
        if len(sess["messages"]) > 200:
            sess["messages"] = sess["messages"][-200:]
        sess["updated_at"] = now
        if msg["sender"] == "client":
            sess["unread_admin"] = int(sess.get("unread_admin", 0)) + 1
        else:
            sess["unread_admin"] = 0

        chats[session_id] = sess
        _save_chats(chats)
        return {"session": sess, "message": msg}

    async def broadcast_message(self, session_id: str, payload: Dict) -> None:
        # Notify client sockets for this session
        dead_clients = []
        for ws in list(self.client_sockets.get(session_id, set())):
            try:
                await ws.send_json(payload)
            except Exception:
                dead_clients.append(ws)
        for ws in dead_clients:
            self.client_sockets.get(session_id, set()).discard(ws)

        # Notify all connected admin sockets
        dead_admins = []
        for ws in list(self.admin_sockets):
            try:
                await ws.send_json(payload)
            except Exception:
                dead_admins.append(ws)
        for ws in dead_admins:
            self.admin_sockets.discard(ws)


support_hub = SupportChatHub()
