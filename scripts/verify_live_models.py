"""Opt-in live model & route verification harness for Deeter.

Defaults to --dry-run ($0 spend), inspecting configured keys, models, pricing
coverage, and deterministic isolation rules. Pass --run-live to execute tiny,
isolated smoke tests across every configured model tier (<$0.10 total spend)
against a temporary SQLite database without touching production data.

Usage:
    python scripts/verify_live_models.py                  # $0 dry-run inventory
    python scripts/verify_live_models.py --run-live       # run all live checks
    python scripts/verify_live_models.py --run-live --only recipe_ocr_image,kitchen_haiku
"""

from __future__ import annotations

import argparse
import io
import json
import os
import struct
import sys
import tempfile
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import ai, ai_usage  # noqa: E402
from core.connector import agent as claude_agent  # noqa: E402
from core.conversation.included_provider import API_KEY_ENV as PILOT_KEY_ENV, IncludedProvider, MODEL as PILOT_MODEL  # noqa: E402
from core.invitations import Invitations  # noqa: E402
from database import Database, reset_current_user_id, set_current_user_id  # noqa: E402
from recipe_ocr_service import RecipeOCRService  # noqa: E402


CHECKS = (
    "recipe_ocr_image",
    "voice_transcribe",
    "kitchen_haiku",
    "deep_sonnet",
    "owner_sonnet",
    "included_pilot",
    "structured_provider",
    "strava_block",
)


def _sample_wav_bytes(duration_sec=0.5, sample_rate=16000):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack("<" + "h" * int(sample_rate * duration_sec), *([0] * int(sample_rate * duration_sec))))
    return buf.getvalue()


def _sample_recipe_png(path: Path):
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (600, 320), "white")
    draw = ImageDraw.Draw(img)
    lines = [
        "Simple Garlic Toast",
        "Ingredients:",
        "- 2 slices sourdough bread",
        "- 1 tbsp butter",
        "- 1 clove garlic",
        "Directions:",
        "1. Toast bread until golden.",
        "2. Spread butter and rub with garlic.",
    ]
    y = 20
    for line in lines:
        draw.text((20, y), line, fill="black")
        y += 32
    img.save(path, format="PNG")


def inventory_snapshot():
    """Return a secret-free summary of configured keys, models, and pricing readiness."""
    openai_key = bool((os.getenv("OPENAI_API_KEY") or "").strip())
    outside_openai = bool((os.getenv(ai_usage.OUTSIDE_OPENAI_KEY_ENV) or "").strip())
    anthropic_key = bool((os.getenv("ANTHROPIC_API_KEY") or "").strip())
    outside_anthropic = bool((os.getenv(ai_usage.OUTSIDE_ANTHROPIC_KEY_ENV) or "").strip())
    pilot_key = bool((os.getenv(PILOT_KEY_ENV) or "").strip())
    ocr_model = os.getenv("RECIPE_OCR_MODEL") or os.getenv("OPENAI_MODEL") or "gpt-5.4-mini"
    transcribe_model = os.getenv("OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe")
    pilot_claude = claude_agent.pilot_model_name()
    owner_claude = claude_agent.model_name()
    pricing = {
        ocr_model: ai_usage._cost("openai", ocr_model, 1000, 200) is not None,
        transcribe_model: ai_usage._cost("openai", transcribe_model, None, None) is not None,
        pilot_claude: ai_usage._cost("anthropic", pilot_claude, 1000, 200) is not None,
        owner_claude: ai_usage._cost("anthropic", owner_claude, 1000, 200) is not None,
        PILOT_MODEL: ai_usage._cost("openai", PILOT_MODEL, 1000, 200) is not None,
    }
    return {
        "keys_configured": {
            "OPENAI_API_KEY": openai_key,
            "OUTSIDE_OPENAI_API_KEY": outside_openai,
            "ANTHROPIC_API_KEY": anthropic_key,
            "OUTSIDE_ANTHROPIC_API_KEY": outside_anthropic,
            "ASK_INCLUDED_OPENAI_API_KEY": pilot_key,
        },
        "models": {
            "recipe_ocr": ocr_model,
            "voice_transcription": transcribe_model,
            "pilot_dock_chat": pilot_claude,
            "owner_and_deep_chat": owner_claude,
            "included_ask_pilot": PILOT_MODEL,
        },
        "limits": {
            "default_daily": ai_usage.DEFAULT_DAILY_LIMIT,
            "default_monthly": ai_usage.DEFAULT_MONTHLY_LIMIT,
            "deep_daily": ai_usage._int_env(ai_usage.DEEP_DAILY_LIMIT_ENV, ai_usage.DEFAULT_DEEP_DAILY_LIMIT),
            "deep_monthly": ai_usage._int_env(ai_usage.DEEP_MONTHLY_LIMIT_ENV, ai_usage.DEFAULT_DEEP_MONTHLY_LIMIT),
            "beta_budget_usd": (ai_usage._money_env(ai_usage.BETA_BUDGET_ENV, ai_usage.DEFAULT_BETA_BUDGET_USD) or 0) / 1_000_000,
            "non_owner_daily_global": ai_usage._global_limit(),
            "included_pilot_enabled": os.getenv("ASK_INCLUDED_API_ENABLED", "").lower() in {"1", "true", "yes", "on"},
            "companion_enabled": os.getenv("ASK_COMPANION_ENABLED", "true").lower() not in {"0", "false", "no", "off"},
        },
        "pricing_known": pricing,
    }


def _setup_temp_env(tmp_dir: Path):
    db = Database(str(tmp_dir / "verify.db"))
    db.init()
    owner = db.create_user("owner@verify.test", "Owner", "x", role="admin")
    cook = db.create_user("cook@verify.test", "Cook", "x")
    strava_runner = db.create_user("strava@verify.test", "Strava", "x")
    invites = Invitations(db)
    kitchen_inv = invites.create("kitchen", "cook@verify.test", "Cook", owner)
    invites.accept(kitchen_inv["token"], "cook@verify.test", cook)
    trainer_inv = invites.create("trainer", "strava@verify.test", "Strava", owner)
    accepted = invites.accept(trainer_inv["token"], "strava@verify.test", strava_runner)
    from apps.trainer import onboarding as trainer_onboarding
    onb = trainer_onboarding.Onboarding(db)
    onb.invited(strava_runner, accepted["id"])
    onb.accept(strava_runner, "strava", True, True)
    ai_usage.configure(db)
    return db, owner, cook, strava_runner


def _latest_settled_usd(db, user_id):
    row = db.connect().execute(
        "SELECT COALESCE(settled_microdollars, reserved_microdollars) FROM ai_usage_reservations "
        "WHERE user_id=? ORDER BY id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    return (row[0] / 1_000_000) if row else 0.0


def run_live_checks(selected=CHECKS):
    """Run selected live checks against an isolated temp DB. Returns list of result dicts."""
    results = []
    old_global = os.environ.get(ai_usage.GLOBAL_LIMIT_ENV)
    if not old_global:
        os.environ[ai_usage.GLOBAL_LIMIT_ENV] = "100"
    with tempfile.TemporaryDirectory(prefix="dieter-live-verify-") as tmp:
        tmp_path = Path(tmp)
        db, owner, cook, strava_runner = _setup_temp_env(tmp_path)
        try:
            for name in selected:
                started = time.monotonic()
                try:
                    if name == "strava_block":
                        from apps.trainer import source_policy
                        access = source_policy.trainer_ai_access(db, strava_runner)
                        ok = not access["allowed"]
                        results.append({"check": name, "model": "none", "status": "PASS" if ok else "FAIL",
                                        "ms": round((time.monotonic() - started) * 1000), "usd": 0.0,
                                        "detail": access.get("reason", "")})
                    elif name == "recipe_ocr_image":
                        token = set_current_user_id(cook)
                        try:
                            svc = RecipeOCRService(tmp_path)
                            if not svc.available:
                                results.append({"check": name, "model": svc.model, "status": "SKIP", "ms": 0, "usd": 0.0,
                                                "detail": "OPENAI_API_KEY / OUTSIDE_OPENAI_API_KEY unset"})
                                continue
                            img_path = tmp_path / "garlic_toast.png"
                            _sample_recipe_png(img_path)
                            out = svc.extract_group({"id": 1, "label": "Garlic Toast",
                                                     "images": [{"filename": img_path.name, "side": "front",
                                                                 "content_type": "image/png", "original_filename": img_path.name}]})
                            usd = _latest_settled_usd(db, cook)
                            ok = out.get("status") == "extracted" and "garlic" in (out.get("ingredients_text", "").lower() + out.get("instructions_text", "").lower()) and usd < 0.05
                            results.append({"check": name, "model": svc.model, "status": "PASS" if ok else "FAIL",
                                            "ms": round((time.monotonic() - started) * 1000), "usd": usd,
                                            "detail": out.get("error") or f"extracted ({len(out.get('ingredients_text', ''))} chars)"})
                        finally:
                            reset_current_user_id(token)
                    elif name == "voice_transcribe":
                        token = set_current_user_id(cook)
                        try:
                            key = ai_usage.openai_api_key()
                            model = os.getenv("OPENAI_TRANSCRIPTION_MODEL", "gpt-4o-mini-transcribe")
                            if not key:
                                results.append({"check": name, "model": model, "status": "SKIP", "ms": 0, "usd": 0.0,
                                                "detail": "OPENAI_API_KEY / OUTSIDE_OPENAI_API_KEY unset"})
                                continue
                            from openai import OpenAI
                            ai_usage.check(feature_key="voice_transcription")
                            wav_path = tmp_path / "clip.wav"
                            wav_path.write_bytes(_sample_wav_bytes())
                            with wav_path.open("rb") as audio_file:
                                OpenAI(api_key=key).audio.transcriptions.create(model=model, file=audio_file)
                            ai_usage.record("openai", model)
                            usd = _latest_settled_usd(db, cook)
                            ok = 0 < usd <= 0.01
                            results.append({"check": name, "model": model, "status": "PASS" if ok else "FAIL",
                                            "ms": round((time.monotonic() - started) * 1000), "usd": usd,
                                            "detail": f"settled ${usd:.4f}"})
                        finally:
                            reset_current_user_id(token)
                    elif name in ("kitchen_haiku", "deep_sonnet", "owner_sonnet"):
                        uid = owner if name == "owner_sonnet" else cook
                        model = claude_agent.pilot_model_name() if name == "kitchen_haiku" else claude_agent.model_name()
                        fkey = "deep_chat" if name == "deep_sonnet" else "kitchen_chat"
                        token = set_current_user_id(uid)
                        try:
                            if not claude_agent.available():
                                results.append({"check": name, "model": model, "status": "SKIP", "ms": 0, "usd": 0.0,
                                                "detail": "ANTHROPIC_API_KEY unset"})
                                continue
                            before_calls = ai_usage.status(uid).get("daily", {}).get("used", 0) if uid == cook else 0
                            reply = claude_agent.run(
                                "Reply in 5 words or fewer.",
                                [{"role": "user", "content": "What is a quick buttermilk substitute?"}],
                                [], lambda *_: "", max_rounds=1, max_tokens=40, model=model, feature_key=fkey,
                            )
                            after_calls = ai_usage.status(uid).get("daily", {}).get("used", 0) if uid == cook else 0
                            usd = _latest_settled_usd(db, uid) if uid == cook else 0.0
                            ok = bool(reply.strip()) and (uid == owner or after_calls == before_calls + 1)
                            results.append({"check": name, "model": model, "status": "PASS" if ok else "FAIL",
                                            "ms": round((time.monotonic() - started) * 1000), "usd": usd,
                                            "detail": reply[:60]})
                        finally:
                            reset_current_user_id(token)
                    elif name == "included_pilot":
                        if not (os.getenv(PILOT_KEY_ENV) or "").strip():
                            results.append({"check": name, "model": PILOT_MODEL, "status": "SKIP", "ms": 0, "usd": 0.0,
                                            "detail": f"{PILOT_KEY_ENV} unset"})
                            continue
                        provider = IncludedProvider(db, enabled=True)
                        out = provider.answer(cook, {"capability": "kitchen.assistance"},
                                              [{"role": "user", "text": "Reply in 5 words: quick substitute for buttermilk?"}])
                        row = db.connect().execute(
                            "SELECT actual_units, status FROM conversation_allowance_reservations ORDER BY id DESC LIMIT 1"
                        ).fetchone()
                        usd = (row[0] / 1_000_000) if row else 0.0
                        ok = bool(out.get("text")) and row is not None and row[1] == "reconciled"
                        results.append({"check": name, "model": PILOT_MODEL, "status": "PASS" if ok else "FAIL",
                                        "ms": round((time.monotonic() - started) * 1000), "usd": usd,
                                        "detail": str(out.get("text", ""))[:60]})
                    elif name == "structured_provider":
                        prov = ai.get_provider("memory")
                        needed = "OPENAI_API_KEY" if prov.name == "openai" else "ANTHROPIC_API_KEY"
                        if not (os.getenv(needed) or "").strip():
                            results.append({"check": name, "model": prov.model, "status": "SKIP", "ms": 0, "usd": 0.0,
                                            "detail": f"{needed} unset"})
                            continue
                        token = set_current_user_id(owner)
                        try:
                            data, _ = prov.structured(
                                "Return ok=true.", "Health check.",
                                {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
                                name="health_check", max_tokens=64,
                            )
                            ok = data.get("ok") is True
                            results.append({"check": name, "model": prov.model, "status": "PASS" if ok else "FAIL",
                                            "ms": round((time.monotonic() - started) * 1000), "usd": 0.0,
                                            "detail": json.dumps(data)})
                        finally:
                            reset_current_user_id(token)
                except Exception as exc:
                    results.append({"check": name, "model": "?", "status": "FAIL",
                                    "ms": round((time.monotonic() - started) * 1000), "usd": 0.0,
                                    "detail": f"{type(exc).__name__}: {exc}"[:100]})
        finally:
            ai_usage.configure(None)
            if db.conn:
                db.conn.close()
            if old_global is None:
                os.environ.pop(ai_usage.GLOBAL_LIMIT_ENV, None)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description="Verify Deeter AI models, routes, and quotas.")
    parser.add_argument("--run-live", action="store_true", help="Execute live smoke tests (<$0.10 total spend).")
    parser.add_argument("--only", default="", help=f"Comma-separated checks ({', '.join(CHECKS)}).")
    parser.add_argument("--json", action="store_true", help="Output JSON.")
    args = parser.parse_args(argv)

    snapshot = inventory_snapshot()
    if not args.run_live:
        if args.json:
            print(json.dumps({"mode": "dry_run", "snapshot": snapshot}, indent=2))
        else:
            print("Deeter AI Configuration Dry-Run ($0 spend):")
            print(json.dumps(snapshot, indent=2))
            if not all(snapshot["pricing_known"].values()):
                print("WARNING: Some configured models lack pricing entries in core/ai_usage.py!", file=sys.stderr)
                return 1
        return 0

    selected = tuple(c.strip() for c in args.only.split(",") if c.strip()) if args.only else CHECKS
    unknown = [c for c in selected if c not in CHECKS]
    if unknown:
        print(f"Unknown checks: {', '.join(unknown)}. Valid: {', '.join(CHECKS)}", file=sys.stderr)
        return 2
    results = run_live_checks(selected)
    if args.json:
        print(json.dumps({"mode": "live", "snapshot": snapshot, "results": results}, indent=2))
    else:
        print(f"{'CHECK':<22} {'MODEL':<26} {'STATUS':<6} {'MS':>6} {'USD':>8}  DETAIL")
        for row in results:
            print(f"{row['check']:<22} {row['model']:<26} {row['status']:<6} {row['ms']:>6} {row['usd']:>8.4f}  {row['detail']}")
        total_usd = sum(r["usd"] for r in results)
        print(f"\nTotal metered test spend: ${total_usd:.4f}")
    return 1 if any(r["status"] == "FAIL" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
