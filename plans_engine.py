"""
Dynamic Monthly Plans Engine for tunemusic Pro.
Stored persistently in /app/data/plans.json (Coolify volume safe).
"""
import json
import os
import uuid
from pathlib import Path
from typing import Dict, List, Optional

DATA_DIR = Path(__file__).parent / "data"
PLANS_FILE = DATA_DIR / "plans.json"

DEFAULT_PLANS = [
    {
        "id": "plan-stage-pro-mensal",
        "name": "Stage Pro Mensal",
        "subtitle": "Teleprompter + VS sincronizado para cantores e duplas",
        "price_brl": 149.00,
        "billing": "mensal",
        "badge": "MAIS ESCOLHIDO",
        "featured": True,
        "active": True,
        "cta_text": "Assinar pelo Chat",
        "cta_url": "",
        "features": [
            "tunemusic DAW integrada (VS multipistas com plugins VST3/CLAP)",
            "Importação direta de projetos Pro Tools (.ptx e .aaf)",
            "Sincronização automática de letras com IA (Gemini Audio)",
            "Teleprompter Telão HDMI + Blocos Mistos (Só Nome + Com Letra)",
            "Roda 100% Offline no show — Zero lag e zero internet no palco",
            "Suporte direto no chat dentro do app"
        ]
    },
    {
        "id": "plan-banda-pro-mensal",
        "name": "Banda & Produtor Mensal",
        "subtitle": "Para produtoras, bandas completas e técnicos de VS",
        "price_brl": 249.00,
        "billing": "mensal",
        "badge": "ESTÚDIO + PALCO",
        "featured": False,
        "active": True,
        "cta_text": "Falar com Consultor",
        "cta_url": "",
        "features": [
            "Tudo do plano Stage Pro Mensal",
            "Roteamento multicanal discreto (Click, Guia, Metais, Bateria)",
            "Exportação de pistas WAV + Session Info para Pro Tools",
            "Exportação de Vídeo MP4 1080p sincronizado",
            "Transcrição IA ilimitada de músicas inéditas",
            "Atendimento prioritário em tempo real"
        ]
    }
]


def _ensure_plans_file():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not PLANS_FILE.exists():
        with open(PLANS_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_PLANS, f, indent=2, ensure_ascii=False)


def list_plans(only_active: bool = False) -> List[Dict]:
    _ensure_plans_file()
    try:
        with open(PLANS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            data = DEFAULT_PLANS
    except Exception:
        data = DEFAULT_PLANS
    if only_active:
        return [p for p in data if p.get("active", True)]
    return data


def save_plans(plans: List[Dict]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(PLANS_FILE, "w", encoding="utf-8") as f:
        json.dump(plans, f, indent=2, ensure_ascii=False)


def upsert_plan(payload: Dict) -> Dict:
    plans = list_plans(only_active=False)
    pid = str(payload.get("id") or "").strip()
    if not pid:
        pid = "plan-" + uuid.uuid4().hex[:8]

    features_raw = payload.get("features", [])
    if isinstance(features_raw, str):
        features = [line.strip() for line in features_raw.splitlines() if line.strip()]
    elif isinstance(features_raw, list):
        features = [str(x).strip() for x in features_raw if str(x).strip()]
    else:
        features = []

    try:
        price = round(float(str(payload.get("price_brl", 0)).replace(",", ".")), 2)
    except Exception:
        price = 0.0

    plan_obj = {
        "id": pid,
        "name": str(payload.get("name") or "Plano Mensal").strip(),
        "subtitle": str(payload.get("subtitle") or "").strip(),
        "price_brl": max(0.0, price),
        "billing": "mensal",
        "badge": str(payload.get("badge") or "").strip(),
        "featured": bool(payload.get("featured", False)),
        "active": bool(payload.get("active", True)),
        "cta_text": str(payload.get("cta_text") or "Assinar pelo Chat").strip(),
        "cta_url": str(payload.get("cta_url") or "").strip(),
        "features": features,
    }

    updated = False
    for i, existing in enumerate(plans):
        if existing.get("id") == pid:
            plans[i] = plan_obj
            updated = True
            break
    if not updated:
        plans.append(plan_obj)

    save_plans(plans)
    return plan_obj


def delete_plan(plan_id: str) -> bool:
    plans = list_plans(only_active=False)
    new_plans = [p for p in plans if p.get("id") != plan_id]
    if len(new_plans) == len(plans):
        return False
    save_plans(new_plans)
    return True
