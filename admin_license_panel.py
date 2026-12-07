"""
tunemusic Pro • Painel de Gestão e Emissão de Licenças
Permite ao administrador gerar, consultar e enviar chaves criptográficas
vinculadas ao hardware dos clientes pelo WhatsApp ou e-mail.
"""

import os
import json
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Dict, Any, List
from fastapi import APIRouter, HTTPException, Depends, Header, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from pydantic import BaseModel

from license_engine import (
    generate_license_key,
    verify_license_key,
    get_system_hwid,
    DATA_DIR
)
from account_engine import list_accounts, create_account, admin_update_account

router = APIRouter()

ADMIN_SECRET = os.getenv("TUNEMUSIC_ADMIN_SECRET", "tunemusic2026")
LICENCAS_JSON = DATA_DIR / "licencas_emitidas.json"
LICENCAS_TXT = DATA_DIR / "licencas_emitidas.txt"


def format_whatsapp_delivery(client: str, hwid: str, plan: str, email: str, issued: str, expires_display: str, key: str) -> str:
    """Format formatted text ready to copy-paste into WhatsApp."""
    return f"""🎵 *tunemusic Pro • Licença Oficial de Acesso*
━━━━━━━━━━━━━━━━━━━━━━━━━━
Olá *{client}*, sua licença do *tunemusic Pro* foi emitida e liberada com sucesso!

👤 *Cliente:* {client}
🖥️ *ID do Computador:* `{hwid}`
⭐ *Plano:* {plan}
🔒 *Validade:* {expires_display}
📅 *Emissão:* {issued}

━━━━━━━━━━━━━━━━━━━━━━━━━━
🔑 *SUA CHAVE DE ATIVAÇÃO:*
(Copie a linha inteira abaixo)

`{key}`

━━━━━━━━━━━━━━━━━━━━━━━━━━
📋 *PASSO A PASSO PARA ATIVAR:*
1. Abra o aplicativo *tunemusic Pro* no seu computador.
2. Na janela de Ativação, cole a Chave acima no campo indicado.
3. Clique no botão *🚀 Ativar tunemusic Pro*.
4. Pronto! O sistema será desbloqueado na hora com acesso total e a coroa dourada 👑 no topo!

Em caso de dúvidas, estamos à disposição. Bom show! 🎤🎸"""


def load_all_records() -> List[Dict[str, Any]]:
    if not LICENCAS_JSON.exists():
        return []
    try:
        data = json.loads(LICENCAS_JSON.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def save_record(rec: Dict[str, Any]):
    records = load_all_records()
    records.append(rec)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    LICENCAS_JSON.write_text(json.dumps(records, indent=2, ensure_ascii=False), encoding="utf-8")
    
    with open(LICENCAS_TXT, "a", encoding="utf-8") as f:
        f.write(f"\n[{rec['issued']}] CLIENTE: {rec['client']} | HWID: {rec['hwid']} | PLANO: {rec['plan']} | EXP: {rec['expires'] or 'Vitalícia'}\n")
        f.write(f"CHAVE: {rec['key']}\n")
        f.write("-" * 80 + "\n")


class GenerateRequest(BaseModel):
    client: str
    hwid: str
    plan_type: str = "vitalicio"  # vitalicio, anual, mensal, demo
    email: Optional[str] = ""
    whatsapp: Optional[str] = ""
    admin_secret: str


class LoginRequest(BaseModel):
    admin_secret: str


@router.post("/api/admin/login")
async def admin_login(data: LoginRequest):
    if data.admin_secret != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Senha administrativa incorreta.")
    return {"ok": True, "message": "Autenticado com sucesso."}


@router.get("/api/admin/licenses")
async def list_licenses(secret: Optional[str] = None, authorization: Optional[str] = Header(None)):
    token = secret or (authorization.replace("Bearer ", "") if authorization else "")
    if token != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Não autorizado.")
    records = load_all_records()
    return {"ok": True, "licenses": records, "total": len(records)}


@router.post("/api/admin/licenses/create")
async def create_license(data: GenerateRequest):
    if data.admin_secret != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Não autorizado.")

    client = data.client.strip()
    hwid = data.hwid.strip().upper()

    if not client:
        raise HTTPException(status_code=400, detail="Nome do cliente é obrigatório.")
    if hwid not in ("ALL", "GLOBAL", "UNIVERSAL") and (not hwid.startswith("TUNE-") or len(hwid) < 15):
        raise HTTPException(status_code=400, detail="ID da máquina inválido. O ID deve começar com TUNE-XXXX-XXXX...")

    # Calculate expiration
    expires_str = None
    plan_display = "tunemusic Pro Vitalício"
    expires_display = "Vitalícia (Sem expiração)"

    if data.plan_type == "anual":
        exp_date = datetime.now() + timedelta(days=365)
        expires_str = exp_date.strftime("%Y-%m-%d")
        plan_display = "tunemusic Pro Anual (1 Ano)"
        expires_display = f"{expires_str} (365 Dias)"
    elif data.plan_type == "mensal":
        exp_date = datetime.now() + timedelta(days=30)
        expires_str = exp_date.strftime("%Y-%m-%d")
        plan_display = "tunemusic Pro Mensal (30 Dias)"
        expires_display = f"{expires_str} (30 Dias)"
    elif data.plan_type == "demo":
        exp_date = datetime.now() + timedelta(days=7)
        expires_str = exp_date.strftime("%Y-%m-%d")
        plan_display = "tunemusic Pro Demonstração (7 Dias)"
        expires_display = f"{expires_str} (7 Dias)"

    issued_now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    key = generate_license_key(
        client_name=client,
        target_hwid=hwid,
        plan_name=plan_display,
        client_email=data.email or "",
        expires_at=expires_str
    )

    whatsapp_msg = format_whatsapp_delivery(
        client=client,
        hwid=hwid,
        plan=plan_display,
        email=data.email or "",
        issued=issued_now,
        expires_display=expires_display,
        key=key
    )

    rec = {
        "client": client,
        "email": data.email or "",
        "whatsapp": data.whatsapp or "",
        "hwid": hwid,
        "plan": plan_display,
        "plan_type": data.plan_type,
        "issued": issued_now,
        "expires": expires_str,
        "expires_display": expires_display,
        "key": key
    }
    save_record(rec)

    return {
        "ok": True,
        "license": rec,
        "whatsapp_message": whatsapp_msg
    }


class CreateAccountRequest(BaseModel):
    name: str
    login: str
    password: str
    plan_type: str = "mensal"  # mensal, anual, vitalicio, demo
    admin_secret: str


class AccountActionRequest(BaseModel):
    action: str  # toggle_block, reset_devices, renew, reset_password, delete
    admin_secret: str
    plan: Optional[str] = None
    expires_at: Optional[str] = None
    password: Optional[str] = None


@router.get("/api/admin/accounts")
async def admin_list_accounts(secret: Optional[str] = None, authorization: Optional[str] = Header(None)):
    token = secret or (authorization.replace("Bearer ", "") if authorization else "")
    if token != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Não autorizado.")
    return {"ok": True, "accounts": list_accounts()}


@router.post("/api/admin/accounts/create")
async def admin_create_account(data: CreateAccountRequest):
    if data.admin_secret != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Não autorizado.")

    expires_str = None
    plan_display = "Pro Vitalício"
    expires_display = "Vitalícia (Sem expiração)"

    if data.plan_type == "anual":
        expires_str = (datetime.now() + timedelta(days=365)).strftime("%Y-%m-%d")
        plan_display = "Pro Anual (1 Ano)"
        expires_display = f"{expires_str} (365 Dias)"
    elif data.plan_type == "mensal":
        expires_str = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        plan_display = "Pro Mensal (30 Dias)"
        expires_display = f"{expires_str} (30 Dias)"
    elif data.plan_type == "demo":
        expires_str = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
        plan_display = "Demonstração (7 Dias)"
        expires_display = f"{expires_str} (7 Dias)"

    ok, msg, acc = create_account(
        name=data.name,
        login=data.login,
        password=data.password,
        plan=plan_display,
        expires_at=expires_str,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)

    wa_msg = (
        f"🎵 *SEU ACESSO TUNEMUSIC STUDIO PRO ESTÁ LIBERADO!* 🎵\n\n"
        f"👤 *Artista:* {acc['name']}\n"
        f"💎 *Plano:* {plan_display}\n"
        f"⏳ *Validade:* {expires_display}\n\n"
        f"🔑 *SEUS DADOS DE ACESSO (PC + CELULAR):*\n"
        f"• *Login:* {acc['login']}\n"
        f"• *Senha:* {data.password}\n\n"
        f"📱 *Acesse no Celular ou PC:* https://tunemuic.tech/app\n"
        f"📺 *Seu repertório sincroniza automaticamente entre Notebook e Celular!*\n"
        f"_(Limite de 1 PC + 1 Celular • 1 palco ativo por vez)_"
    )
    return {"ok": True, "message": msg, "account": acc, "whatsapp_message": wa_msg}


@router.post("/api/admin/accounts/{account_id}/action")
async def admin_account_action(account_id: str, data: AccountActionRequest):
    if data.admin_secret != ADMIN_SECRET:
        raise HTTPException(status_code=401, detail="Não autorizado.")
    ok, msg = admin_update_account(
        account_id=account_id,
        action=data.action,
        payload={"plan": data.plan, "expires_at": data.expires_at, "password": data.password},
    )
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.get("/admin", response_class=HTMLResponse)
@router.get("/admin/licencas", response_class=HTMLResponse)
async def admin_dashboard_page():
    html_content = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>tunemusic Pro • Painel de Gestão de Licenças</title>
  <link rel="icon" type="image/png" href="/LOGO.png">
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&family=JetBrains+Mono:wght@400;600&display=swap" rel="stylesheet">
  <style>
    :root {
      --bg: #0b0c0e;
      --card-bg: #121417;
      --card-border: rgba(255, 255, 255, 0.08);
      --card-hover: rgba(232, 168, 56, 0.35);
      --cyan: #e8a838;
      --cyan-glow: rgba(232, 168, 56, 0.25);
      --gold: #e8a838;
      --green: #22c55e;
      --text: #f4f5f7;
      --muted: #9aa1ae;
      --danger: #ef4444;
    }

    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background-color: var(--bg);
      color: var(--text);
      font-family: 'Plus Jakarta Sans', -apple-system, sans-serif;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }

    /* HEADER */
    header {
      background: rgba(13, 18, 29, 0.95);
      backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--card-border);
      padding: 16px 28px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      position: sticky;
      top: 0;
      z-index: 50;
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand img {
      height: 38px;
      width: auto;
      filter: drop-shadow(0 0 10px rgba(232, 168, 56, 0.3));
    }
    .brand-title {
      font-size: 1.25rem;
      font-weight: 800;
      letter-spacing: -0.5px;
      color: #fff;
    }
    .brand-badge {
      font-size: 0.65rem;
      background: rgba(232, 168, 56, 0.12);
      color: var(--cyan);
      border: 1px solid rgba(232, 168, 56, 0.3);
      padding: 3px 8px;
      border-radius: 999px;
      font-weight: 700;
      letter-spacing: 0.5px;
      text-transform: uppercase;
    }

    /* CONTAINER */
    .container {
      max-width: 1200px;
      width: 100%;
      margin: 0 auto;
      padding: 32px 20px;
      flex: 1;
    }

    /* STATS ROW */
    .stats-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 16px;
      margin-bottom: 32px;
    }
    .stat-card {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 14px;
      padding: 20px;
      display: flex;
      align-items: center;
      gap: 16px;
      transition: all 0.2s ease;
    }
    .stat-card:hover {
      border-color: var(--cyan);
      box-shadow: 0 4px 20px rgba(232, 168, 56, 0.08);
    }
    .stat-icon {
      font-size: 2rem;
      background: rgba(255, 255, 255, 0.04);
      width: 52px;
      height: 52px;
      display: flex;
      align-items: center;
      justify-content: center;
      border-radius: 12px;
      border: 1px solid rgba(255, 255, 255, 0.08);
    }
    .stat-val {
      font-size: 1.8rem;
      font-weight: 800;
      color: #fff;
      line-height: 1.1;
    }
    .stat-lbl {
      font-size: 0.8rem;
      color: var(--muted);
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.5px;
    }

    /* MAIN PANELS */
    .grid-layout {
      display: grid;
      grid-template-columns: 1.1fr 1.3fr;
      gap: 24px;
    }
    @media (max-width: 900px) {
      .grid-layout { grid-template-columns: 1fr; }
    }

    .panel {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 16px;
      padding: 24px;
      box-shadow: 0 8px 30px rgba(0, 0, 0, 0.3);
    }
    .panel-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 20px;
      padding-bottom: 12px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.07);
    }
    .panel-title {
      font-size: 1.1rem;
      font-weight: 700;
      display: flex;
      align-items: center;
      gap: 10px;
      color: #fff;
    }

    /* FORM ELEMENTS */
    .form-group {
      margin-bottom: 16px;
    }
    .form-label {
      display: block;
      font-size: 0.82rem;
      font-weight: 600;
      color: var(--muted);
      margin-bottom: 6px;
      text-transform: uppercase;
      letter-spacing: 0.3px;
    }
    .form-control {
      width: 100%;
      background: rgba(5, 7, 12, 0.8);
      border: 1px solid rgba(255, 255, 255, 0.12);
      border-radius: 10px;
      padding: 12px 14px;
      font-size: 0.95rem;
      color: #fff;
      font-family: inherit;
      outline: none;
      transition: all 0.2s;
    }
    .form-control:focus {
      border-color: var(--cyan);
      box-shadow: 0 0 12px var(--cyan-glow);
    }
    .form-control.mono {
      font-family: 'JetBrains Mono', monospace;
      letter-spacing: 0.5px;
    }

    .btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      padding: 13px 20px;
      border-radius: 10px;
      font-size: 0.95rem;
      font-weight: 700;
      cursor: pointer;
      transition: all 0.2s ease;
      border: none;
      outline: none;
      text-decoration: none;
    }
    .btn-cyan {
      background: #e8a838;
      color: #030814;
      box-shadow: 0 4px 18px rgba(232, 168, 56, 0.35);
      width: 100%;
    }
    .btn-cyan:hover {
      box-shadow: 0 6px 24px rgba(232, 168, 56, 0.55);
      transform: translateY(-1px);
    }
    .btn-secondary {
      background: rgba(255, 255, 255, 0.08);
      color: #fff;
      border: 1px solid rgba(255, 255, 255, 0.15);
    }
    .btn-secondary:hover {
      background: rgba(255, 255, 255, 0.15);
    }
    .btn-whatsapp {
      background: #25d366;
      color: #fff;
      font-weight: 700;
    }
    .btn-whatsapp:hover {
      background: #20bd5a;
      box-shadow: 0 4px 15px rgba(37, 211, 102, 0.4);
    }

    /* CARD GERADO */
    .result-box {
      background: rgba(232, 168, 56, 0.04);
      border: 1px solid rgba(232, 168, 56, 0.3);
      border-radius: 12px;
      padding: 18px;
      margin-top: 20px;
      display: none;
    }
    .key-display {
      background: #03060a;
      border: 1px dashed var(--cyan);
      border-radius: 8px;
      padding: 12px;
      font-family: 'JetBrains Mono', monospace;
      font-size: 0.78rem;
      color: var(--cyan);
      word-break: break-all;
      margin: 12px 0;
      user-select: all;
    }
    .btn-row {
      display: flex;
      gap: 10px;
      margin-top: 10px;
    }
    .btn-row .btn {
      flex: 1;
    }

    /* TABLE */
    .table-container {
      overflow-x: auto;
      max-height: 520px;
      overflow-y: auto;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.85rem;
    }
    th {
      background: rgba(5, 8, 15, 0.9);
      color: var(--muted);
      font-weight: 700;
      text-transform: uppercase;
      font-size: 0.72rem;
      letter-spacing: 0.5px;
      padding: 12px;
      text-align: left;
      border-bottom: 1px solid rgba(255, 255, 255, 0.08);
      position: sticky;
      top: 0;
    }
    td {
      padding: 12px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.04);
      color: #e2e8f0;
    }
    tr:hover td {
      background: rgba(255, 255, 255, 0.02);
    }
    .badge-pill {
      font-size: 0.7rem;
      font-weight: 700;
      padding: 2px 7px;
      border-radius: 6px;
      display: inline-block;
    }
    .badge-pro { background: rgba(245, 158, 11, 0.15); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.3); }
    .badge-time { background: rgba(232, 168, 56, 0.15); color: var(--cyan); border: 1px solid rgba(232, 168, 56, 0.3); }

    /* AUTH MODAL */
    #authOverlay {
      position: fixed;
      inset: 0;
      background: rgba(3, 6, 12, 0.95);
      backdrop-filter: blur(16px);
      display: flex;
      align-items: center;
      justify-content: center;
      z-index: 100;
      padding: 20px;
    }
    .auth-card {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 16px;
      padding: 32px;
      max-width: 400px;
      width: 100%;
      text-align: center;
      box-shadow: 0 10px 40px rgba(232, 168, 56, 0.15);
    }
    .auth-card img {
      height: 50px;
      margin-bottom: 16px;
      filter: drop-shadow(0 0 15px var(--cyan-glow));
    }
    .auth-title {
      font-size: 1.3rem;
      font-weight: 800;
      margin-bottom: 8px;
    }
    .auth-sub {
      font-size: 0.85rem;
      color: var(--muted);
      margin-bottom: 24px;
    }

    .toast {
      position: fixed;
      bottom: 24px;
      right: 24px;
      background: #10b981;
      color: #fff;
      padding: 12px 20px;
      border-radius: 8px;
      font-weight: 700;
      font-size: 0.9rem;
      box-shadow: 0 6px 20px rgba(0,0,0,0.4);
      display: none;
      z-index: 200;
    }
  </style>
</head>
<body>

  <!-- MODAL DE AUTENTICAÇÃO -->
  <div id="authOverlay">
    <div class="auth-card">
      <img src="/LOGO.png" alt="tunemusic">
      <h2 class="auth-title">Painel Administrativo</h2>
      <p class="auth-sub">Digite sua Chave Mestre de Administrador para gerenciar e emitir licenças.</p>
      <form onsubmit="handleAuthSubmit(event);">
        <div class="form-group">
          <input type="password" id="authSecretInput" class="form-control" placeholder="Chave Mestre..." required autofocus>
        </div>
        <button type="submit" class="btn btn-cyan">Acessar Painel</button>
        <p id="authErrorMsg" style="color:var(--danger);font-size:0.8rem;margin-top:10px;display:none;">Chave incorreta. Tente novamente.</p>
      </form>
    </div>
  </div>

  <!-- HEADER -->
  <header>
    <div class="brand">
      <img src="/LOGO.png" alt="tunemusic Pro">
      <div>
        <span class="brand-title">tunemusic <span style="color:var(--cyan)">Pro</span></span>
        <span class="brand-badge">Admin Licenças</span>
      </div>
    </div>
    <div style="display:flex;align-items:center;gap:12px;">
      <a href="/download/installer" class="btn btn-secondary" style="font-size:0.82rem;padding:8px 14px;" title="Baixar Instalador Windows .exe para enviar aos clientes">
        <span>⬇️</span> <span>Instalador (.exe)</span>
      </a>
      <button class="btn btn-secondary" onclick="logoutAdmin();" style="font-size:0.82rem;padding:8px 14px;">
        Sair
      </button>
    </div>
  </header>

  <div class="container">
    <!-- STATS -->
    <div class="stats-grid">
      <div class="stat-card">
        <div class="stat-icon">💎</div>
        <div>
          <div class="stat-val" id="statTotal">0</div>
          <div class="stat-lbl">Licenças Emitidas</div>
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-icon">👑</div>
        <div>
          <div class="stat-val" id="statVitalicias" style="color:var(--gold);">0</div>
          <div class="stat-lbl">Vitalícias Ativas</div>
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-icon">📅</div>
        <div>
          <div class="stat-val" id="statPeriodicas" style="color:var(--cyan);">0</div>
          <div class="stat-lbl">Assinaturas (Anual/Mensal)</div>
        </div>
      </div>
      <div class="stat-card">
        <div class="stat-icon">🛡️</div>
        <div>
          <div class="stat-val" style="color:var(--green);font-size:1.3rem;">1 PC Lock</div>
          <div class="stat-lbl">Proteção HMAC Ativa</div>
        </div>
      </div>
    </div>

    <!-- SELETOR DE MODO (CONTAS | PLANOS MENSAIS | CHAT AO VIVO | CHAVES ANTIGAS) -->
    <div style="display:flex;gap:10px;margin-bottom:20px;flex-wrap:wrap;">
      <button type="button" id="admTabAccounts" class="btn btn-cyan" style="width:auto;padding:10px 18px;" onclick="switchAdminSection('accounts');">Contas de Artistas (1 PC + 1 Celular)</button>
      <button type="button" id="admTabPlans" class="btn btn-secondary" style="width:auto;padding:10px 18px;" onclick="switchAdminSection('plans');">Planos Mensais (Preços)</button>
      <button type="button" id="admTabChat" class="btn btn-secondary" style="width:auto;padding:10px 18px;" onclick="switchAdminSection('chat');">Chat Suporte Ao Vivo <span id="admChatUnreadBadge" style="display:none;margin-left:6px;background:#ef4444;color:#fff;padding:1px 7px;border-radius:999px;font-size:0.72rem;">0</span></button>
      <button type="button" id="admTabLegacy" class="btn btn-secondary" style="width:auto;padding:10px 18px;" onclick="switchAdminSection('legacy');">Chaves Seriais Antigas (HWID)</button>
    </div>

    <!-- MAIN GRID (LEGADO - OCULTO POR PADRÃO) -->
    <div id="adminLegacySection" class="grid-layout" style="display:none;">
      
      <!-- FORM DE EMISSÃO -->
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title"><span>⚡</span> Emitir Nova Licença</h3>
          <span style="font-size:0.75rem;color:var(--muted);">Hardware-Locked</span>
        </div>

        <form id="licenseForm" onsubmit="handleGenerate(event);">
          <div class="form-group">
            <label class="form-label">Nome do Cliente ou Banda *</label>
            <input type="text" id="inpClient" class="form-control" placeholder="Ex: Banda Som Maior - João" required>
          </div>

          <div class="form-group">
            <label class="form-label">ID do Computador do Cliente (HWID) *</label>
            <input type="text" id="inpHwid" class="form-control mono" placeholder="Ex: TUNE-9400-F282-B955-38FE" required>
            <small style="color:var(--muted);font-size:0.75rem;display:block;margin-top:4px;">
              💡 O cliente copia esse ID diretamente da tela de ativação do tunemusic Pro.
            </small>
          </div>

          <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
            <div class="form-group">
              <label class="form-label">WhatsApp (Opcional)</label>
              <input type="text" id="inpWhatsapp" class="form-control" placeholder="Ex: 11999999999">
            </div>
            <div class="form-group">
              <label class="form-label">E-mail (Opcional)</label>
              <input type="email" id="inpEmail" class="form-control" placeholder="cliente@email.com">
            </div>
          </div>

          <div class="form-group">
            <label class="form-label">Plano de Acesso</label>
            <select id="inpPlan" class="form-control">
              <option value="vitalicio">👑 Vitalício (Sem Expiração - R$ Recomendado)</option>
              <option value="anual">📅 Anual (365 Dias de Acesso)</option>
              <option value="mensal">🗓️ Mensal (30 Dias de Acesso)</option>
              <option value="demo">⏳ Degustação / Demonstração (7 Dias)</option>
            </select>
          </div>

          <button type="submit" id="btnSubmit" class="btn btn-cyan">
            <span>🔐</span> <span>Gerar Chave de Ativação</span>
          </button>
        </form>

        <!-- RESULTADO DA GERAÇÃO -->
        <div id="resultBox" class="result-box">
          <div style="display:flex;align-items:center;justify-content:space-between;">
            <span style="font-weight:700;color:var(--green);font-size:0.9rem;">✔️ Chave Gerada com Sucesso!</span>
            <span id="resPlanBadge" class="badge-pill badge-pro">Vitalício</span>
          </div>
          
          <div class="key-display" id="resKeyDisplay">TM-...</div>

          <div class="btn-row">
            <button type="button" class="btn btn-whatsapp" onclick="copyWhatsappMessage();">
              <span>📲</span> <span>Copiar Mensagem WhatsApp</span>
            </button>
            <button type="button" class="btn btn-secondary" onclick="openDirectWhatsapp();" id="btnDirectWa">
              <span>💬</span> <span>Abrir no WhatsApp</span>
            </button>
          </div>
        </div>

      </div>

      <!-- HISTÓRICO DE LICENÇAS -->
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title"><span>📋</span> Licenças Emitidas</h3>
          <input type="text" id="tableFilter" oninput="filterLicenses();" class="form-control" style="max-width:200px;padding:6px 10px;font-size:0.8rem;" placeholder="Buscar cliente ou HWID...">
        </div>

        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>Cliente</th>
                <th>HWID</th>
                <th>Plano</th>
                <th>Emissão</th>
                <th>Ações</th>
              </tr>
            </thead>
            <tbody id="licensesTbody">
              <tr>
                <td colspan="5" style="text-align:center;color:var(--muted);padding:30px;">
                  Carregando registros...
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

    </div>

    <!-- CONTAS DE ARTISTAS (1 PC WINDOWS EXCLUSIVO • ANTI-COMPARTILHAMENTO) -->
    <div id="adminAccountsSection" class="grid-layout">
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title"><span>👤</span> Nova Conta de Artista (1 PC Windows)</h3>
        </div>
        <form id="createAccountForm" onsubmit="handleCreateAccount(event)">
          <div class="form-group">
            <label>Nome do Artista / Dupla</label>
            <input type="text" id="accName" class="form-control" placeholder="Ex: Maurício e Eduardo" required>
          </div>
          <div class="form-group">
            <label>Login (E-mail ou WhatsApp)</label>
            <input type="text" id="accLogin" class="form-control" placeholder="Ex: cantor@email.com ou 62999999999" required>
          </div>
          <div class="form-group">
            <label>Senha de Acesso</label>
            <input type="text" id="accPassword" class="form-control" placeholder="Ex: show2026" required>
          </div>
          <div class="form-group">
            <label>Plano & Validade</label>
            <select id="accPlan" class="form-control">
              <option value="mensal">Pro Mensal (30 Dias)</option>
              <option value="anual">Pro Anual (365 Dias)</option>
              <option value="vitalicio">Pro Vitalício (Sem expiração)</option>
              <option value="demo">Teste / Demonstração (7 Dias)</option>
            </select>
          </div>
          <button type="submit" id="btnCreateAcc" class="btn btn-cyan" style="width:100%;">
            Criar Conta (1 PC Windows)
          </button>
        </form>
        <div id="accResultBox" style="display:none;margin-top:14px;padding:12px;border-radius:10px;background:rgba(16,185,129,0.1);border:1px solid rgba(16,185,129,0.35);">
          <div style="font-weight:700;color:#10b981;margin-bottom:8px;">Conta criada com sucesso!</div>
          <button type="button" class="btn btn-whatsapp" style="width:100%;" onclick="copyAccountWhatsapp();">Copiar Dados de Acesso p/ WhatsApp</button>
        </div>
      </div>

      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title"><span>🔐</span> Contas Ativas (Anti-Compartilhamento)</h3>
          <span style="font-size:0.75rem;color:var(--muted);">1 PC Windows exclusivo • 1 sessão simultânea</span>
        </div>
        <div class="table-container">
          <table>
            <thead>
              <tr>
                <th>Artista / Login</th>
                <th>Dispositivos</th>
                <th>Validade</th>
                <th>Ações</th>
              </tr>
            </thead>
            <tbody id="accountsTbody">
              <tr><td colspan="4" style="text-align:center;color:var(--muted);padding:24px;">Carregando contas...</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>

    <!-- SEÇÃO DE GERENCIAMENTO DE PLANOS MENSAIS -->
    <div id="adminPlansSection" class="grid-layout" style="display:none;">
      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title" id="planFormTitle">Criar / Editar Plano Mensal</h3>
          <button type="button" class="btn btn-secondary" style="width:auto;padding:5px 10px;font-size:0.76rem;" onclick="resetPlanForm();">+ Novo Plano</button>
        </div>
        <form id="planForm" onsubmit="handleSavePlan(event);">
          <input type="hidden" id="planId">
          <div class="form-group">
            <label class="form-label">Nome do Plano *</label>
            <input type="text" id="planName" class="form-control" placeholder="Ex: Stage Pro Mensal" required>
          </div>
          <div class="form-group">
            <label class="form-label">Subtítulo</label>
            <input type="text" id="planSubtitle" class="form-control" placeholder="Ex: Teleprompter + DAW para cantores e duplas">
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <div class="form-group">
              <label class="form-label">Valor Mensal (R$) *</label>
              <input type="number" step="0.01" id="planPrice" class="form-control" placeholder="149.00" required>
            </div>
            <div class="form-group">
              <label class="form-label">Selo / Badge (Opcional)</label>
              <input type="text" id="planBadge" class="form-control" placeholder="Ex: MAIS ESCOLHIDO">
            </div>
          </div>
          <div class="form-group">
            <label class="form-label">Benefícios (1 por linha)</label>
            <textarea id="planFeatures" class="form-control" rows="5" placeholder="tunemusic DAW integrada&#10;Importação Pro Tools (.ptx)&#10;Sincronização IA"></textarea>
          </div>
          <div style="display:flex;gap:16px;margin-bottom:14px;font-size:0.84rem;">
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="planFeatured"> Destacar no Site</label>
            <label style="display:flex;align-items:center;gap:6px;cursor:pointer;"><input type="checkbox" id="planActive" checked> Plano Ativo no Site</label>
          </div>
          <button type="submit" class="btn btn-cyan" style="width:100%;">Salvar Plano Mensal</button>
        </form>
      </div>

      <div class="panel">
        <div class="panel-header">
          <h3 class="panel-title">Planos Mensais Publicados no Site</h3>
          <span style="font-size:0.75rem;color:var(--muted);">Atualização imediata na Landing Page</span>
        </div>
        <div id="adminPlansList" style="display:flex;flex-direction:column;gap:10px;"></div>
      </div>
    </div>

    <!-- SEÇÃO DE CHAT DE SUPORTE AO VIVO (SITE + DESKTOP) -->
    <div id="adminChatSection" class="grid-layout" style="display:none;grid-template-columns:320px 1fr;">
      <div class="panel" style="display:flex;flex-direction:column;max-height:600px;">
        <div class="panel-header">
          <h3 class="panel-title">Conversas Ao Vivo</h3>
          <span id="admChatWsStatus" style="font-size:0.72rem;color:#10b981;font-weight:700;">● ONLINE</span>
        </div>
        <div id="adminChatSessionsList" style="display:flex;flex-direction:column;gap:8px;overflow-y:auto;flex:1;">
          <div style="color:var(--muted);font-size:0.82rem;text-align:center;padding:24px;">Nenhuma conversa ainda.</div>
        </div>
      </div>

      <div class="panel" style="display:flex;flex-direction:column;height:600px;">
        <div class="panel-header">
          <div>
            <h3 class="panel-title" id="admChatActiveTitle">Selecione uma conversa</h3>
            <div id="admChatActiveSub" style="font-size:0.74rem;color:var(--muted);">Mensagens do Site e do App Desktop chegam aqui em tempo real</div>
          </div>
          <button type="button" id="admChatDeleteBtn" class="btn btn-secondary" style="display:none;width:auto;padding:5px 10px;font-size:0.75rem;color:#f87171;" onclick="deleteActiveChatSession();">Apagar</button>
        </div>
        <div id="adminChatMessages" style="flex:1;overflow-y:auto;display:flex;flex-direction:column;gap:8px;padding:10px;background:#090b0f;border-radius:8px;margin-bottom:10px;"></div>
        <form onsubmit="sendAdminChatReply(event);" style="display:flex;gap:8px;">
          <input type="text" id="adminChatInput" class="form-control" placeholder="Digite sua resposta ao vivo..." autocomplete="off">
          <button type="submit" class="btn btn-cyan" style="width:auto;padding:0 18px;">Enviar</button>
        </form>
      </div>
    </div>
  </div>

  <div id="toast" class="toast">Mensagem copiada para a Área de Transferência!</div>

  <script>
    let currentAdminSecret = localStorage.getItem('tunemusic_admin_secret') || '';
    let allLicenses = [];
    let lastGeneratedWhatsapp = '';
    let lastPhone = '';

    function showToast(msg) {
      const t = document.getElementById('toast');
      t.textContent = msg;
      t.style.display = 'block';
      setTimeout(() => { t.style.display = 'none'; }, 3000);
    }

    async function checkAuth() {
      if (!currentAdminSecret) {
        document.getElementById('authOverlay').style.display = 'flex';
        return;
      }
      try {
        const res = await fetch('/api/admin/licenses?secret=' + encodeURIComponent(currentAdminSecret));
        if (res.ok) {
          document.getElementById('authOverlay').style.display = 'none';
          const data = await res.json();
          allLicenses = data.licenses || [];
          renderStatsAndTable();
          loadAccountsAdmin();
          loadPlansAdmin();
          initAdminSupportChat();
        } else {
          document.getElementById('authOverlay').style.display = 'flex';
        }
      } catch (e) {
        document.getElementById('authOverlay').style.display = 'flex';
      }
    }

    async function handleAuthSubmit(e) {
      e.preventDefault();
      const val = document.getElementById('authSecretInput').value.trim();
      const err = document.getElementById('authErrorMsg');
      err.style.display = 'none';

      try {
        const res = await fetch('/api/admin/login', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ admin_secret: val })
        });
        if (res.ok) {
          currentAdminSecret = val;
          localStorage.setItem('tunemusic_admin_secret', val);
          document.getElementById('authOverlay').style.display = 'none';
          checkAuth();
        } else {
          err.style.display = 'block';
        }
      } catch (err) {
        err.style.display = 'block';
      }
    }

    function logoutAdmin() {
      localStorage.removeItem('tunemusic_admin_secret');
      currentAdminSecret = '';
      location.reload();
    }

    async function handleGenerate(e) {
      e.preventDefault();
      const btn = document.getElementById('btnSubmit');
      btn.disabled = true;
      btn.innerHTML = '<span>⏳</span> <span>Assinando Criptograficamente...</span>';

      const payload = {
        client: document.getElementById('inpClient').value.trim(),
        hwid: document.getElementById('inpHwid').value.trim(),
        whatsapp: document.getElementById('inpWhatsapp').value.trim(),
        email: document.getElementById('inpEmail').value.trim(),
        plan_type: document.getElementById('inpPlan').value,
        admin_secret: currentAdminSecret
      };

      try {
        const res = await fetch('/api/admin/licenses/create', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload)
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          const rec = data.license;
          lastGeneratedWhatsapp = data.whatsapp_message;
          lastPhone = payload.whatsapp.replace(/\\D/g, '');

          document.getElementById('resKeyDisplay').textContent = rec.key;
          document.getElementById('resPlanBadge').textContent = rec.plan;
          document.getElementById('resultBox').style.display = 'block';

          if (!lastPhone) {
            document.getElementById('btnDirectWa').style.display = 'none';
          } else {
            document.getElementById('btnDirectWa').style.display = 'inline-flex';
          }

          showToast('✔️ Licença criada com sucesso!');
          checkAuth(); // reload table
        } else {
          alert('Erro ao emitir: ' + (data.detail || 'Falha ao processar'));
        }
      } catch (err) {
        alert('Erro de conexão: ' + err.message);
      } finally {
        btn.disabled = false;
        btn.innerHTML = '<span>🔐</span> <span>Gerar Chave de Ativação</span>';
      }
    }

    function copyWhatsappMessage() {
      if (!lastGeneratedWhatsapp) return;
      navigator.clipboard.writeText(lastGeneratedWhatsapp).then(() => {
        showToast('📋 Mensagem completa copiada para o WhatsApp!');
      });
    }

    function openDirectWhatsapp() {
      if (!lastGeneratedWhatsapp) return;
      let clean = lastPhone.replace(/\\D/g, '');
      if (clean.length === 10 || clean.length === 11) {
        clean = '55' + clean;
      }
      const url = 'https://api.whatsapp.com/send?phone=' + clean + '&text=' + encodeURIComponent(lastGeneratedWhatsapp);
      window.open(url, '_blank');
    }

    function renderStatsAndTable() {
      document.getElementById('statTotal').textContent = allLicenses.length;
      const vit = allLicenses.filter(l => l.plan_type === 'vitalicio' || !l.expires).length;
      document.getElementById('statVitalicias').textContent = vit;
      document.getElementById('statPeriodicas').textContent = (allLicenses.length - vit);

      filterLicenses();
    }

    function filterLicenses() {
      const q = (document.getElementById('tableFilter').value || '').toLowerCase().trim();
      const tbody = document.getElementById('licensesTbody');
      
      const filtered = allLicenses.filter(l => {
        return (l.client || '').toLowerCase().includes(q) || (l.hwid || '').toLowerCase().includes(q);
      });

      if (!filtered.length) {
        tbody.innerHTML = '<tr><td colspan="5" style="text-align:center;color:var(--muted);padding:30px;">Nenhuma licença encontrada.</td></tr>';
        return;
      }

      tbody.innerHTML = filtered.slice().reverse().map(l => {
        const isVit = l.plan_type === 'vitalicio' || !l.expires;
        const badge = isVit ? '<span class="badge-pill badge-pro">Vitalício</span>' : '<span class="badge-pill badge-time">' + (l.expires || 'Anual') + '</span>';
        const keyEsc = (l.key || '').replace(/'/g, "\\\\'");
        const clientEsc = (l.client || '').replace(/'/g, "\\\\'");
        return `
          <tr>
            <td>
              <strong style="color:#fff;">${l.client}</strong>
              ${l.whatsapp ? '<br><small style="color:var(--muted);">📱 ' + l.whatsapp + '</small>' : ''}
            </td>
            <td><code style="font-family:'JetBrains Mono';color:var(--cyan);font-size:0.75rem;">${l.hwid}</code></td>
            <td>${badge}</td>
            <td style="font-size:0.75rem;color:var(--muted);">${(l.issued || '').substring(0, 10)}</td>
            <td>
              <button class="btn btn-secondary" style="padding:4px 8px;font-size:0.75rem;" onclick="copySpecificKey('${keyEsc}')" title="Copiar Chave de Licença">
                🔑 Copiar
              </button>
            </td>
          </tr>
        `;
      }).join('');
    }

    function copySpecificKey(k) {
      navigator.clipboard.writeText(k).then(() => {
        showToast('🔑 Chave copiada!');
      });
    }

    let lastAccountWhatsapp = '';

    async function loadAccountsAdmin() {
      try {
        const res = await fetch('/api/admin/accounts?secret=' + encodeURIComponent(currentAdminSecret));
        if (!res.ok) return;
        const data = await res.json();
        const accounts = data.accounts || [];
        const tbody = document.getElementById('accountsTbody');
        if (!tbody) return;
        if (!accounts.length) {
          tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:var(--muted);padding:24px;">Nenhuma conta de artista criada ainda.</td></tr>';
          return;
        }
        tbody.innerHTML = accounts.map(a => {
          const devs = a.devices || {};
          const pcLabel = devs.desktop ? 'PC: ' + (devs.desktop.name || 'Vinculado') : 'PC: Livre';
          const mobLabel = devs.mobile ? 'Celular: ' + (devs.mobile.name || 'Vinculado') : 'Celular: Livre';
          const statusColor = a.blocked ? '#ef4444' : (a.expired ? '#f59e0b' : '#10b981');
          const statusTxt = a.blocked ? 'BLOQUEADA' : (a.expired ? 'EXPIRADA' : (a.expires_at || 'Vitalícia'));
          return `
            <tr>
              <td>
                <strong style="color:#fff;">${a.name}</strong><br>
                <code style="font-size:0.75rem;color:var(--cyan);">${a.login}</code>
              </td>
              <td style="font-size:0.75rem;color:var(--muted);line-height:1.5;">
                <div>${pcLabel}</div>
                <div>${mobLabel}</div>
              </td>
              <td>
                <span style="color:${statusColor};font-weight:700;font-size:0.78rem;">${statusTxt}</span><br>
                <small style="color:var(--muted);">${a.plan || ''}</small>
              </td>
              <td style="display:flex;gap:4px;flex-wrap:wrap;">
                <button class="btn btn-secondary" style="padding:4px 7px;font-size:0.72rem;" onclick="accountAction('${a.id}','reset_devices')" title="Libera novos aparelhos">Resetar PC/Cel</button>
                <button class="btn btn-secondary" style="padding:4px 7px;font-size:0.72rem;" onclick="renewAccount30d('${a.id}')">+30d</button>
                <button class="btn btn-secondary" style="padding:4px 7px;font-size:0.72rem;color:${a.blocked ? '#10b981' : '#f87171'};" onclick="accountAction('${a.id}','toggle_block')">${a.blocked ? 'Desbloquear' : 'Bloquear'}</button>
              </td>
            </tr>
          `;
        }).join('');
      } catch (e) {}
    }

    async function handleCreateAccount(e) {
      e.preventDefault();
      const btn = document.getElementById('btnCreateAcc');
      btn.disabled = true;
      try {
        const res = await fetch('/api/admin/accounts/create', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: document.getElementById('accName').value.trim(),
            login: document.getElementById('accLogin').value.trim(),
            password: document.getElementById('accPassword').value.trim(),
            plan_type: document.getElementById('accPlan').value,
            admin_secret: currentAdminSecret
          })
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          lastAccountWhatsapp = data.whatsapp_message || '';
          document.getElementById('accResultBox').style.display = 'block';
          document.getElementById('createAccountForm').reset();
          showToast('Conta de artista criada!');
          loadAccountsAdmin();
        } else {
          alert('Erro: ' + (data.detail || 'Falha ao criar conta'));
        }
      } catch (err) {
        alert('Erro de conexão: ' + err.message);
      } finally {
        btn.disabled = false;
      }
    }

    function copyAccountWhatsapp() {
      if (!lastAccountWhatsapp) return;
      navigator.clipboard.writeText(lastAccountWhatsapp).then(() => showToast('Dados de acesso copiados para o WhatsApp!'));
    }

    async function accountAction(id, action, extra) {
      try {
        const res = await fetch('/api/admin/accounts/' + encodeURIComponent(id) + '/action', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(Object.assign({ action: action, admin_secret: currentAdminSecret }, extra || {}))
        });
        const data = await res.json();
        if (res.ok && data.ok) {
          showToast(data.message || 'Atualizado!');
          loadAccountsAdmin();
        } else {
          alert(data.detail || 'Erro na ação');
        }
      } catch (e) {}
    }

    function renewAccount30d(id) {
      const d = new Date();
      d.setDate(d.getDate() + 30);
      const iso = d.toISOString().slice(0, 10);
      accountAction(id, 'renew', { expires_at: iso, plan: 'Pro Mensal (30 Dias)' });
    }

    function switchAdminSection(sec) {
      const map = {
        accounts: ['adminAccountsSection', 'admTabAccounts'],
        plans: ['adminPlansSection', 'admTabPlans'],
        chat: ['adminChatSection', 'admTabChat'],
        legacy: ['adminLegacySection', 'admTabLegacy'],
      };
      Object.keys(map).forEach((k) => {
        const el = document.getElementById(map[k][0]);
        const btn = document.getElementById(map[k][1]);
        if (el) el.style.display = k === sec ? 'grid' : 'none';
        if (btn) btn.className = k === sec ? 'btn btn-cyan' : 'btn btn-secondary';
      });
      if (sec === 'plans') loadPlansAdmin();
      if (sec === 'chat') renderAdminChatSessions();
    }

    // ===== PLANS CRUD =====
    let adminPlansCache = [];
    async function loadPlansAdmin() {
      try {
        const res = await fetch('/api/admin/plans?secret=' + encodeURIComponent(currentAdminSecret));
        const data = await res.json();
        if (res.ok && data.ok) {
          adminPlansCache = data.plans || [];
          renderPlansAdmin();
        }
      } catch (_) {}
    }

    function renderPlansAdmin() {
      const box = document.getElementById('adminPlansList');
      if (!box) return;
      if (!adminPlansCache.length) {
        box.innerHTML = '<div style="color:var(--muted);text-align:center;padding:24px;">Nenhum plano cadastrado.</div>';
        return;
      }
      box.innerHTML = adminPlansCache.map((p) => `
        <div style="background:#0b0c0e;border:1px solid ${p.featured ? 'rgba(232,168,56,0.5)' : 'rgba(255,255,255,0.08)'};border-radius:10px;padding:12px 14px;display:flex;justify-content:space-between;align-items:center;gap:12px;">
          <div>
            <div style="font-weight:800;font-size:0.95rem;color:#f4f5f7;">${p.name} ${p.badge ? `<span style="font-size:0.68rem;background:rgba(232,168,56,0.16);color:#e8a838;padding:2px 6px;border-radius:4px;margin-left:6px;">${p.badge}</span>` : ''} ${p.active ? '' : '<span style="color:#f87171;font-size:0.7rem;">(Oculto)</span>'}</div>
            <div style="font-size:0.86rem;font-weight:800;color:#e8a838;margin-top:3px;">R$ ${Number(p.price_brl || 0).toFixed(2).replace('.', ',')} / mês</div>
            <div style="font-size:0.74rem;color:var(--muted);margin-top:2px;">${(p.features || []).length} benefícios • ${p.subtitle || ''}</div>
          </div>
          <div style="display:flex;gap:6px;">
            <button type="button" class="btn btn-secondary" style="width:auto;padding:6px 10px;font-size:0.76rem;" onclick="editPlanAdmin('${p.id}');">Editar</button>
            <button type="button" class="btn btn-secondary" style="width:auto;padding:6px 10px;font-size:0.76rem;color:#f87171;" onclick="deletePlanAdmin('${p.id}');">Excluir</button>
          </div>
        </div>
      `).join('');
    }

    function resetPlanForm() {
      document.getElementById('planId').value = '';
      document.getElementById('planName').value = '';
      document.getElementById('planSubtitle').value = '';
      document.getElementById('planPrice').value = '';
      document.getElementById('planBadge').value = '';
      document.getElementById('planFeatures').value = '';
      document.getElementById('planFeatured').checked = false;
      document.getElementById('planActive').checked = true;
      document.getElementById('planFormTitle').textContent = 'Criar Novo Plano Mensal';
    }

    function editPlanAdmin(id) {
      const p = adminPlansCache.find((x) => x.id === id);
      if (!p) return;
      document.getElementById('planId').value = p.id;
      document.getElementById('planName').value = p.name || '';
      document.getElementById('planSubtitle').value = p.subtitle || '';
      document.getElementById('planPrice').value = p.price_brl != null ? p.price_brl : '';
      document.getElementById('planBadge').value = p.badge || '';
      document.getElementById('planFeatures').value = (p.features || []).join('\\n');
      document.getElementById('planFeatured').checked = !!p.featured;
      document.getElementById('planActive').checked = p.active !== false;
      document.getElementById('planFormTitle').textContent = 'Editando: ' + p.name;
    }

    async function handleSavePlan(e) {
      e.preventDefault();
      const payload = {
        admin_secret: currentAdminSecret,
        id: document.getElementById('planId').value.trim(),
        name: document.getElementById('planName').value.trim(),
        subtitle: document.getElementById('planSubtitle').value.trim(),
        price_brl: document.getElementById('planPrice').value,
        badge: document.getElementById('planBadge').value.trim(),
        features: document.getElementById('planFeatures').value,
        featured: document.getElementById('planFeatured').checked,
        active: document.getElementById('planActive').checked,
      };
      const res = await fetch('/api/admin/plans', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (res.ok && data.ok) {
        adminPlansCache = data.plans || [];
        renderPlansAdmin();
        resetPlanForm();
        showToast('Plano mensal salvo e atualizado no site!');
      } else {
        alert(data.detail || 'Erro ao salvar plano.');
      }
    }

    async function deletePlanAdmin(id) {
      if (!confirm('Excluir este plano mensal?')) return;
      const res = await fetch('/api/admin/plans/' + encodeURIComponent(id) + '?secret=' + encodeURIComponent(currentAdminSecret), { method: 'DELETE' });
      const data = await res.json();
      if (res.ok && data.ok) {
        adminPlansCache = data.plans || [];
        renderPlansAdmin();
        showToast('Plano removido.');
      }
    }

    // ===== REAL-TIME SUPPORT CHAT (ADMIN) =====
    let adminChatSessions = [];
    let activeChatSessionId = null;
    let adminChatWs = null;

    function initAdminSupportChat() {
      if (adminChatWs && adminChatWs.readyState <= 1) return;
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      adminChatWs = new WebSocket(`${proto}//${location.host}/ws/admin/support?secret=${encodeURIComponent(currentAdminSecret)}`);
      adminChatWs.onopen = () => {
        const st = document.getElementById('admChatWsStatus');
        if (st) { st.textContent = '● ONLINE'; st.style.color = '#10b981'; }
      };
      adminChatWs.onclose = () => {
        const st = document.getElementById('admChatWsStatus');
        if (st) { st.textContent = '○ RECONECTANDO...'; st.style.color = '#f59e0b'; }
        setTimeout(() => { if (currentAdminSecret) initAdminSupportChat(); }, 3000);
      };
      adminChatWs.onmessage = (ev) => {
        try {
          const msg = JSON.parse(ev.data);
          if (msg.type === 'sessions') {
            adminChatSessions = msg.sessions || [];
            renderAdminChatSessions();
          } else if (msg.type === 'message' && msg.session) {
            const idx = adminChatSessions.findIndex((s) => s.session_id === msg.session.session_id);
            if (idx >= 0) adminChatSessions[idx] = msg.session;
            else adminChatSessions.unshift(msg.session);
            adminChatSessions.sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));
            renderAdminChatSessions();
            if (activeChatSessionId === msg.session.session_id) {
              renderActiveChatMessages(msg.session);
            }
          }
        } catch (_) {}
      };
    }

    function renderAdminChatSessions() {
      const list = document.getElementById('adminChatSessionsList');
      const badge = document.getElementById('admChatUnreadBadge');
      const totalUnread = adminChatSessions.reduce((acc, s) => acc + (Number(s.unread_admin) || 0), 0);
      if (badge) {
        badge.style.display = totalUnread > 0 ? 'inline-block' : 'none';
        badge.textContent = String(totalUnread);
      }
      if (!list) return;
      if (!adminChatSessions.length) {
        list.innerHTML = '<div style="color:var(--muted);font-size:0.82rem;text-align:center;padding:24px;">Nenhuma conversa ainda.</div>';
        return;
      }
      list.innerHTML = adminChatSessions.map((s) => {
        const last = (s.messages || [])[s.messages.length - 1];
        const active = s.session_id === activeChatSessionId;
        const srcTag = s.source === 'desktop' ? 'DESKTOP' : 'SITE';
        return `
          <div onclick="selectAdminChatSession('${s.session_id}');" style="cursor:pointer;padding:10px 12px;border-radius:8px;background:${active ? 'rgba(232,168,56,0.14)' : '#0b0c0e'};border:1px solid ${active ? '#e8a838' : 'rgba(255,255,255,0.08)'};">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;">
              <strong style="font-size:0.84rem;color:#f4f5f7;">${s.name || 'Visitante'}</strong>
              <span style="font-size:0.65rem;padding:2px 6px;border-radius:4px;background:rgba(255,255,255,0.06);color:#e8a838;">${srcTag}</span>
            </div>
            <div style="font-size:0.75rem;color:var(--muted);margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${last ? last.text : ''}</div>
            ${s.unread_admin > 0 ? `<div style="margin-top:4px;font-size:0.68rem;color:#ef4444;font-weight:800;">● ${s.unread_admin} nova(s)</div>` : ''}
          </div>`;
      }).join('');
    }

    async function selectAdminChatSession(sid) {
      activeChatSessionId = sid;
      const sess = adminChatSessions.find((s) => s.session_id === sid);
      if (sess) {
        sess.unread_admin = 0;
        renderAdminChatSessions();
        renderActiveChatMessages(sess);
        try {
          await fetch('/api/admin/support/read/' + encodeURIComponent(sid), {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ admin_secret: currentAdminSecret })
          });
        } catch (_) {}
      }
    }

    function renderActiveChatMessages(sess) {
      document.getElementById('admChatActiveTitle').textContent = sess.name || 'Visitante';
      document.getElementById('admChatActiveSub').textContent = `Origem: ${sess.source === 'desktop' ? 'App Desktop tunemusic Pro' : 'Site tunemuic.tech'} • ID: ${sess.session_id}`;
      document.getElementById('admChatDeleteBtn').style.display = 'inline-block';
      const box = document.getElementById('adminChatMessages');
      box.innerHTML = (sess.messages || []).map((m) => {
        const isAdm = m.sender === 'admin';
        const timeStr = new Date(m.ts || Date.now()).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
        return `
          <div style="align-self:${isAdm ? 'flex-end' : 'flex-start'};max-width:78%;background:${isAdm ? '#e8a838' : '#181b22'};color:${isAdm ? '#0b0c0e' : '#f4f5f7'};padding:8px 12px;border-radius:10px;font-size:0.84rem;line-height:1.4;">
            <div>${String(m.text || '').replace(/</g, '&lt;')}</div>
            <div style="font-size:0.65rem;opacity:0.7;margin-top:3px;text-align:right;">${timeStr}</div>
          </div>`;
      }).join('');
      box.scrollTop = box.scrollHeight;
    }

    async function sendAdminChatReply(e) {
      e.preventDefault();
      const inp = document.getElementById('adminChatInput');
      const text = (inp.value || '').trim();
      if (!text || !activeChatSessionId) return;
      inp.value = '';
      if (adminChatWs && adminChatWs.readyState === 1) {
        adminChatWs.send(JSON.stringify({ type: 'reply', session_id: activeChatSessionId, text }));
      } else {
        await fetch('/api/admin/support/reply', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ admin_secret: currentAdminSecret, session_id: activeChatSessionId, text })
        });
      }
    }

    async function deleteActiveChatSession() {
      if (!activeChatSessionId || !confirm('Apagar todo o histórico desta conversa?')) return;
      await fetch('/api/admin/support/session/' + encodeURIComponent(activeChatSessionId) + '?secret=' + encodeURIComponent(currentAdminSecret), { method: 'DELETE' });
      adminChatSessions = adminChatSessions.filter((s) => s.session_id !== activeChatSessionId);
      activeChatSessionId = null;
      document.getElementById('adminChatMessages').innerHTML = '';
      document.getElementById('admChatActiveTitle').textContent = 'Selecione uma conversa';
      document.getElementById('admChatDeleteBtn').style.display = 'none';
      renderAdminChatSessions();
    }

    // Init
    checkAuth();
  </script>
</body>
</html>
"""
    return HTMLResponse(content=html_content)


@router.get("/download/installer")
async def download_installer():
    """Serves the Windows installer exe for clients."""
    candidates = [
        Path("tunemusic Pro Setup 1.0.0.exe"),
        Path("extracted_stageprompter/dist_app/tunemusic Pro Setup 1.0.0.exe")
    ]
    for p in candidates:
        if p.exists():
            return FileResponse(
                path=str(p),
                filename="tunemusic Pro Setup 1.0.0.exe",
                media_type="application/vnd.microsoft.portable-executable"
            )
    raise HTTPException(status_code=404, detail="Instalador não encontrado no servidor.")
