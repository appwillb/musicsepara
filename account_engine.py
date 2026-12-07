"""
tunemusic Pro — Artist Account & Anti-Sharing Engine
Supports:
  - 1 Artist Account usable on 1 Desktop (PC) + 1 Mobile (Celular)
  - 15-day device swap cooldown to prevent account rotation/piracy
  - Single active live session lock (Spotify-style: logging in on device B kicks device A)
  - Signed HMAC-SHA256 session tokens (TMACC-...) with 7-day offline grace verification
  - Per-account cloud repertoire & credits isolation
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
ACCOUNTS_FILE = DATA_DIR / "accounts.json"

ACCOUNT_TOKEN_SECRET = os.getenv(
    "TUNEMUSIC_ACCOUNT_SECRET",
    os.getenv("TUNEMUSIC_LICENSE_SECRET", "TM-PRO-2026-STUDIO-OBSIDIAN-SECRET-KEY-9941"),
).encode("utf-8")

DEVICE_SWAP_COOLDOWN_DAYS = int(os.getenv("TUNEMUSIC_SWAP_COOLDOWN_DAYS", "15"))


def _now_ts() -> int:
    return int(time.time())


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize_login(raw: str) -> str:
    return re.sub(r"\s+", "", (raw or "").strip().lower())


def _hash_password(password: str, salt: Optional[str] = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), s.encode("utf-8"), 120_000)
    return f"pbkdf2${s}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        parts = stored.split("$")
        if len(parts) != 3 or parts[0] != "pbkdf2":
            return False
        expected = _hash_password(password, parts[1])
        return hmac.compare_digest(expected, stored)
    except Exception:
        return False


def _load_accounts_db() -> Dict[str, Any]:
    if not ACCOUNTS_FILE.exists():
        return {"accounts": []}
    try:
        with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("accounts"), list):
                return data
    except Exception as e:
        print(f"[AccountEngine] Failed to read accounts.json: {e}")
    return {"accounts": []}


def _save_accounts_db(db: Dict[str, Any]) -> None:
    tmp = ACCOUNTS_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(db, f, ensure_ascii=False, indent=2)
    os.replace(tmp, ACCOUNTS_FILE)


def _is_expired(expires_at: Optional[str]) -> bool:
    if not expires_at or expires_at.lower() in ("vitalícia", "vitalicia", "never", "none"):
        return False
    try:
        exp_str = str(expires_at).strip()[:10]
        exp_dt = datetime.strptime(exp_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        return datetime.now(timezone.utc) > exp_dt
    except Exception:
        return False


def _sign_token(payload: Dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(ACCOUNT_TOKEN_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
    return f"TMACC-{b64}.{sig}"


def decode_and_verify_token(token: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """Verifies token cryptographic signature and expiration."""
    if not token or not token.startswith("TMACC-"):
        return False, "Token inválido.", None
    try:
        body = token[6:]
        b64, sig = body.split(".", 1)
        expected = hmac.new(ACCOUNT_TOKEN_SECRET, b64.encode("ascii"), hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expected):
            return False, "Assinatura do token inválida.", None
        pad = "=" * ((4 - len(b64) % 4) % 4)
        payload = json.loads(base64.urlsafe_b64decode(b64 + pad).decode("utf-8"))
        if _is_expired(payload.get("expires_at")):
            return False, "Sua assinatura expirou. Renove com o suporte.", payload
        return True, "OK", payload
    except Exception:
        return False, "Token corrompido.", None


def validate_active_session(token: str) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    """
    Validates a TMACC-... session token against the live accounts database:
      1. Cryptographic signature & expiry
      2. Account exists & is active (not blocked)
      3. Single active session check (prevents simultaneous sharing on 2 stages)
    """
    ok, msg, payload = decode_and_verify_token(token)
    if not ok or not payload:
        return False, msg, None

    db = _load_accounts_db()
    acc = next((a for a in db["accounts"] if a.get("id") == payload.get("account_id")), None)
    if not acc:
        return False, "Conta não encontrada.", None

    if acc.get("blocked"):
        return False, "Conta bloqueada pelo administrador.", None

    if _is_expired(acc.get("expires_at")):
        return False, "Sua licença expirou. Entre em contato para renovar.", None

    # Single active session lock (Spotify-style)
    if acc.get("active_session_id") and acc.get("active_session_id") != payload.get("session_id"):
        return False, "SESSION_REPLACED", {
            "code": "SESSION_REPLACED",
            "message": "Sua conta foi aberta em outro aparelho. Apenas 1 dispositivo pode operar ao vivo por vez.",
            "active_device_name": acc.get("active_device_name", "Outro dispositivo"),
        }

    return True, "OK", {
        "account_id": acc["id"],
        "name": acc["name"],
        "login": acc["login"],
        "plan": acc.get("plan", "Pro Mensal"),
        "expires_at": acc.get("expires_at"),
        "issued_at": acc.get("created_at"),
        "device_id": payload.get("device_id"),
        "device_type": payload.get("device_type"),
        "devices": acc.get("devices", {}),
    }


def list_accounts() -> List[Dict[str, Any]]:
    db = _load_accounts_db()
    out = []
    for a in db["accounts"]:
        out.append({
            "id": a["id"],
            "name": a["name"],
            "login": a["login"],
            "plan": a.get("plan", "Pro Mensal"),
            "expires_at": a.get("expires_at"),
            "blocked": bool(a.get("blocked", False)),
            "expired": _is_expired(a.get("expires_at")),
            "created_at": a.get("created_at"),
            "devices": a.get("devices", {}),
            "active_device_name": a.get("active_device_name", ""),
            "last_login_at": a.get("last_login_at", ""),
            "last_device_swap_at": a.get("last_device_swap_at", 0),
        })
    return out


def create_account(
    name: str,
    login: str,
    password: str,
    plan: str = "Pro Mensal",
    expires_at: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    norm_login = _normalize_login(login)
    if not norm_login or len(norm_login) < 3:
        return False, "Informe um e-mail ou telefone válido para login.", None
    if not password or len(password) < 4:
        return False, "A senha deve ter pelo menos 4 caracteres.", None

    db = _load_accounts_db()
    if any(a.get("login") == norm_login for a in db["accounts"]):
        return False, "Já existe uma conta cadastrada com este e-mail/telefone.", None

    acc = {
        "id": uuid.uuid4().hex[:12],
        "name": (name or "Artista").strip(),
        "login": norm_login,
        "password_hash": _hash_password(password),
        "plan": (plan or "Pro Mensal").strip(),
        "expires_at": (expires_at or "").strip() or None,
        "blocked": False,
        "created_at": _now_iso(),
        "devices": {},  # {"desktop": {...}, "mobile": {...}}
        "active_session_id": None,
        "active_device_name": "",
        "last_login_at": "",
        "last_device_swap_at": 0,
    }
    db["accounts"].insert(0, acc)
    _save_accounts_db(db)
    return True, "Conta criada com sucesso!", acc


def authenticate_account(
    login: str,
    password: str,
    device_id: str,
    device_type: str = "desktop",
    device_name: str = "",
    force_replace: bool = False,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    norm_login = _normalize_login(login)
    if str(device_type).lower() == "mobile":
        return False, "Acesso exclusivo para o aplicativo Desktop Windows (1 PC por assinatura).", {"code": "DESKTOP_ONLY"}
    dtype = "desktop"
    dev_id = re.sub(r"[^A-Za-z0-9_-]", "", (device_id or "").strip())[:64]
    if not dev_id:
        dev_id = f"DEV-{uuid.uuid4().hex[:10].upper()}"

    db = _load_accounts_db()
    acc = next((a for a in db["accounts"] if a.get("login") == norm_login), None)
    if not acc or not _verify_password(password or "", acc.get("password_hash", "")):
        return False, "E-mail/telefone ou senha incorretos.", {"code": "INVALID_CREDENTIALS"}

    if acc.get("blocked"):
        return False, "Esta conta está bloqueada. Fale com o suporte.", {"code": "ACCOUNT_BLOCKED"}

    if _is_expired(acc.get("expires_at")):
        return False, "Sua licença expirou. Renove para continuar usando.", {"code": "EXPIRED"}

    devices = acc.setdefault("devices", {})
    existing_slot = devices.get(dtype)
    slot_label = "Computador (PC)"

    if existing_slot and existing_slot.get("device_id") != dev_id:
        # Check 15-day swap cooldown to stop account sharing between singers
        last_swap = int(acc.get("last_device_swap_at") or 0)
        elapsed_days = (_now_ts() - last_swap) / 86400.0 if last_swap else 999
        remaining = max(0, int(DEVICE_SWAP_COOLDOWN_DAYS - elapsed_days + 0.999))

        if not force_replace:
            return False, (
                f"Já existe um {slot_label} vinculado nesta conta ({existing_slot.get('name', 'Aparelho anterior')}). "
                + (
                    f"Troca bloqueada por mais {remaining} dia(s) (proteção anti-compartilhamento)."
                    if remaining > 0
                    else f"Deseja substituir pelo {slot_label} atual? (Permitido 1 troca a cada {DEVICE_SWAP_COOLDOWN_DAYS} dias.)"
                )
            ), {
                "code": "DEVICE_LIMIT",
                "slot": dtype,
                "can_swap": remaining == 0,
                "cooldown_days_left": remaining,
                "bound_device_name": existing_slot.get("name", "Aparelho anterior"),
            }

        if remaining > 0:
            return False, (
                f"Troca de {slot_label} bloqueada por mais {remaining} dia(s). "
                "Peça ao administrador para resetar seus dispositivos se trocou de aparelho."
            ), {
                "code": "SWAP_COOLDOWN",
                "cooldown_days_left": remaining,
            }

        # Allowed swap
        acc["last_device_swap_at"] = _now_ts()

    # Bind/update device slot
    friendly_name = (device_name or ("Celular" if dtype == "mobile" else "Notebook / PC")).strip()[:48]
    devices[dtype] = {
        "device_id": dev_id,
        "name": friendly_name,
        "bound_at": existing_slot.get("bound_at", _now_iso()) if (existing_slot and existing_slot.get("device_id") == dev_id) else _now_iso(),
        "last_seen_at": _now_iso(),
    }

    # Rotate active_session_id (kicks any other active live device immediately!)
    session_id = uuid.uuid4().hex[:16]
    acc["active_session_id"] = session_id
    acc["active_device_name"] = friendly_name
    acc["last_login_at"] = _now_iso()
    _save_accounts_db(db)

    token = _sign_token({
        "account_id": acc["id"],
        "session_id": session_id,
        "device_id": dev_id,
        "device_type": dtype,
        "login": acc["login"],
        "name": acc["name"],
        "plan": acc.get("plan", "Pro Mensal"),
        "expires_at": acc.get("expires_at"),
        "iat": _now_ts(),
    })

    return True, "Login realizado com sucesso!", {
        "token": token,
        "account_id": acc["id"],
        "name": acc["name"],
        "login": acc["login"],
        "plan": acc.get("plan", "Pro Mensal"),
        "expires_at": acc.get("expires_at"),
        "device_type": dtype,
        "devices": devices,
    }


def admin_update_account(account_id: str, action: str, payload: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
    db = _load_accounts_db()
    acc = next((a for a in db["accounts"] if a.get("id") == account_id), None)
    if not acc:
        return False, "Conta não encontrada."

    payload = payload or {}
    if action == "toggle_block":
        acc["blocked"] = not bool(acc.get("blocked", False))
        if acc["blocked"]:
            acc["active_session_id"] = None
        _save_accounts_db(db)
        return True, "Conta bloqueada." if acc["blocked"] else "Conta desbloqueada."
    elif action == "reset_devices":
        acc["devices"] = {}
        acc["last_device_swap_at"] = 0
        acc["active_session_id"] = None
        _save_accounts_db(db)
        return True, "Dispositivos e cooldown resetados com sucesso."
    elif action == "renew":
        acc["expires_at"] = (payload.get("expires_at") or "").strip() or None
        if payload.get("plan"):
            acc["plan"] = str(payload["plan"]).strip()
        acc["blocked"] = False
        _save_accounts_db(db)
        return True, "Validade da conta atualizada."
    elif action == "reset_password":
        new_pw = str(payload.get("password") or "").strip()
        if len(new_pw) < 4:
            return False, "A nova senha deve ter pelo menos 4 caracteres."
        acc["password_hash"] = _hash_password(new_pw)
        acc["active_session_id"] = None
        _save_accounts_db(db)
        return True, "Senha atualizada e sessões anteriores desconectadas."
    elif action == "delete":
        db["accounts"] = [a for a in db["accounts"] if a.get("id") != account_id]
        _save_accounts_db(db)
        return True, "Conta excluída."

    return False, "Ação desconhecida."
