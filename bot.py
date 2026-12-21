import os
import io
import json
import time
import asyncio
import threading
import traceback
import glob
from pathlib import Path

import numpy as np
import discord
from discord import app_commands
from discord.ext import voice_recv
from google import genai
from google.genai import types

try:
    import davey as _davey
    print("versions:", "discord.py=" + discord.__version__, "davey=" + getattr(_davey, "__version__", "?"), "has_dave=" + str(getattr(discord.voice_state, "has_dave", "?")))
except Exception as _e:
    print("versions:", "discord.py=" + discord.__version__, "davey=MISSING", repr(_e))

try:
    import voice_recv_dave

    _ok = voice_recv_dave.install()  # يفك تشفير DAVE للصوت الداخل
    print("DAVE receive patch installed" if _ok else "!!! DAVE patch NOT active (davey missing?)")
except Exception as e:
    voice_recv_dave = None
    print("!!! DAVE patch NOT installed:", repr(e))


def patch_discord_dave_transitions():
    """إصلاح توافق discord.py 2.7.1 مع davey 0.2.x (Issue #10557): تطبيق prepare_transition و execute_transition."""
    try:
        from discord.gateway import DiscordVoiceWebSocket
        from discord.voice_state import VoiceConnectionState
        from discord.voice_client import VoiceClient

        if getattr(VoiceConnectionState, "_dave02_patched", False):
            return

        _orig_send_ready = DiscordVoiceWebSocket.send_transition_ready
        _orig_exec = VoiceConnectionState._execute_transition
        _orig_send_audio = VoiceClient.send_audio_packet

        def _patched_send_audio(self, data: bytes, *, encode: bool = True):
            try:
                return _orig_send_audio(self, data, encode=encode)
            except ValueError as e:
                if "NotReady" in str(e):
                    # أثناء انتقال DAVE مؤقت: نتجاهل هذا الفريم (20ms) بدل ما ينهار ثريد الصوت
                    conn = getattr(self, "_connection", None)
                    ds = getattr(conn, "dave_session", None)
                    if ds is not None and hasattr(ds, "prepare_transition") and hasattr(ds, "execute_transition"):
                        try:
                            proto = getattr(conn, "dave_protocol_version", None) or 1
                            ds.prepare_transition(0, proto)
                            ds.execute_transition(0)
                        except Exception:
                            pass
                    return
                raise

        async def _patched_send_ready(self, transition_id: int):
            state = getattr(self, "_connection", None)
            ds = getattr(state, "dave_session", None)
            if ds is not None and hasattr(ds, "prepare_transition"):
                proto = state.dave_pending_transitions.get(transition_id, state.dave_protocol_version or 1)
                try:
                    ds.prepare_transition(transition_id, proto)
                except Exception as e:
                    print(f"[dave-patch] prepare_transition({transition_id}, {proto}) err: {e!r}")
            return await _orig_send_ready(self, transition_id)

        async def _patched_exec(self, transition_id: int):
            ds = getattr(self, "dave_session", None)
            proto = self.dave_pending_transitions.get(transition_id, self.dave_protocol_version or 1)
            res = await _orig_exec(self, transition_id)
            if ds is not None and hasattr(ds, "execute_transition"):
                try:
                    if transition_id == 0 and hasattr(ds, "prepare_transition"):
                        ds.prepare_transition(0, proto)
                    ds.execute_transition(transition_id)
                except Exception as e:
                    print(f"[dave-patch] execute_transition({transition_id}) err: {e!r}")
            return res

        DiscordVoiceWebSocket.send_transition_ready = _patched_send_ready
        VoiceConnectionState._execute_transition = _patched_exec
        VoiceClient.send_audio_packet = _patched_send_audio
        VoiceConnectionState._dave02_patched = True
        print("DAVE 0.2.x transition patch installed")
    except Exception as e:
        print("!!! DAVE 0.2.x transition patch failed:", repr(e))


patch_discord_dave_transitions()

import logging

logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)

TOKEN = os.environ["DISCORD_TOKEN"]
GEMINI_KEY = os.environ["GEMINI_API_KEY"]
_candidates = [
    os.getenv("GEMINI_MODEL", "").strip(),
    "gemini-4-live",
    "gemini-3.8-live",
    "gemini-3.1-flash-live-preview",
    "gemini-2.5-flash-native-audio-preview-12-2025",
]
MODELS = list(dict.fromkeys(m for m in _candidates if m))
# ضع هنا معرفك الخاص (ID)
OWNER_ID = 1242217463756881994

VOICE = os.getenv("GEMINI_VOICE", "Charon")  # Puck, Charon, Kore, Fenrir, Aoede, Zephyr...
WAKE_WORD = os.getenv("WAKE_WORD", "علشكا").strip()  # فارغ = يرد على كل كلام
LISTEN_ALL = os.getenv("LISTEN_ALL", "1") == "1"  # 1 = يسمع كل من بالروم
CONVO_TIMEOUT = float(os.getenv("CONVO_TIMEOUT", "10"))  # ثواني السكوت قبل إغلاق المحادثة
ADMIN_ONLY_LEAVE = os.getenv("ADMIN_ONLY_LEAVE", "1") == "1"  # 1 = فقط المشرف أو اللي دخّله يگدر يطلعه

AVAILABLE_VOICES = ("Charon", "Puck", "Kore", "Fenrir", "Aoede", "Zephyr", "Leda", "Orus")
VOICE_STYLES = {
    "عراقي": "جاوب بلهجة عراقية طبيعية، ذكية، عفوية، ومختصرة (جملة او جملتين) وبأسلوب بشري غير روبوتي.",
    "خليجي": "جاوب بلهجة خليجية طبيعية وعفوية ومختصرة (جملة او جملتين).",
    "فصحى": "جاوب باللغة العربية الفصحى السلسة والمختصرة (جملة او جملتين).",
    "إنجليزي": "Reply naturally and concisely (1-2 sentences) in friendly conversational English.",
    "مرح": "جاوب بلهجة عراقية مرحة وخفيفة دم وبأسلوب بشري مختصر.",
    "جدي": "جاوب بلهجة عراقية محترمة ورزينة ومباشرة بدون مزاح.",
}

_railway_vol = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
_default_data = _railway_vol or ("/data" if os.path.isdir("/data") else str(Path(__file__).resolve().parent / "data"))
_data_dir = Path(os.getenv("DATA_DIR", "").strip() or _default_data)
MUSIC_CACHE_DIR = _data_dir / "music_cache"
MEMORY_FILE = _data_dir / "memory.json"
SETTINGS_FILE = _data_dir / "settings.json"
_MEMORY_LOCK = threading.Lock()
_SETTINGS_LOCK = threading.Lock()


def _get_env(*names: str) -> str:
    """قراءة متغير بيئة مع تجاهل أي فراغات عرضية في الاسم أو القيمة."""
    targets = {n.strip().upper() for n in names}
    for n in names:
        val = os.getenv(n)
        if val and val.strip():
            return val.strip()
    for k, v in os.environ.items():
        if k.strip().upper() in targets and v and v.strip():
            return v.strip()
    return ""


def _init_data_storage():
    """تهيئة مجلد data بالكامل للتخزين الموحّد (الذاكرة، الإعدادات، وكاش الأغاني)."""
    try:
        _data_dir.mkdir(parents=True, exist_ok=True)
        MUSIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        if not MEMORY_FILE.exists():
            MEMORY_FILE.write_text("{}", encoding="utf-8")
        if not SETTINGS_FILE.exists():
            SETTINGS_FILE.write_text("{}", encoding="utf-8")
        # تنظيف ملفات الصوت القديمة المتبقية من تشغيل سابق حتى ما يمتلي مجلد data
        for f in MUSIC_CACHE_DIR.glob("bot_*"):
            try:
                f.unlink()
            except Exception:
                pass
        print(f"[storage] DATA_DIR active -> {_data_dir.resolve()}")
        _cf_acc_ok = bool(_get_env("CF_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID"))
        _cf_tok_ok = bool(_get_env("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN"))
        print(f"[صور-AI] Cloudflare Workers AI = {'ENABLED' if (_cf_acc_ok and _cf_tok_ok) else f'NOT SET (acc={_cf_acc_ok}, tok={_cf_tok_ok})'}")
    except Exception as e:
        print(f"[storage] init error ({_data_dir}):", repr(e))


_init_data_storage()

DEFAULT_SETTINGS = {
    "voice": VOICE,
    "style": "عراقي",
    "convo_timeout": CONVO_TIMEOUT,
    "admin_only_leave": ADMIN_ONLY_LEAVE,
    "beeps_enabled": True,
    "wake_mode": bool(WAKE_WORD),
    "wake_word": WAKE_WORD,
    "only_owner": True,
    "welcome_enabled": True,
    "autoplay": False,
    "log_channels": {},
}


def load_bot_settings(guild_id: int | None = None) -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    with _SETTINGS_LOCK:
        try:
            if SETTINGS_FILE.exists():
                saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    for k, v in saved.items():
                        if k != "guilds":
                            cfg[k] = v
                    if guild_id is not None:
                        g_map = saved.get("guilds")
                        if isinstance(g_map, dict):
                            g_cfg = g_map.get(str(guild_id))
                            if isinstance(g_cfg, dict):
                                cfg.update(g_cfg)
        except Exception as e:
            print("settings load error:", repr(e))
    return cfg


def save_bot_settings(updates: dict, guild_id: int | None = None) -> dict:
    with _SETTINGS_LOCK:
        raw: dict = {}
        try:
            if SETTINGS_FILE.exists():
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
        except Exception as e:
            print("settings read error:", repr(e))
        if guild_id is not None:
            g_map = raw.setdefault("guilds", {})
            if not isinstance(g_map, dict):
                g_map = {}
                raw["guilds"] = g_map
            g_cfg = g_map.setdefault(str(guild_id), {})
            g_cfg.update(updates)
        else:
            raw.update(updates)
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print("settings save error:", repr(e))
    return load_bot_settings(guild_id=guild_id)


FEMALE_VOICES = {"Kore", "Aoede", "Zephyr", "Leda"}
MALE_VOICES = {"Charon", "Puck", "Fenrir", "Orus"}


def resolve_voice_name(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    s = _norm_ar(str(raw).strip())
    # اختيار الصوت بناءً على الوصف
    v_name = None
    new_name = None

    if any(k in s for k in ("بنت", "بنيه", "بنات", "نسائ", "انثي", "انث", "مراه", "امراه", "اليكسا", "الكسا", "female", "girl", "woman", "alexa")):
        new_name = "اليكسا"
        if any(k in s for k in ("ناعم", "هادي", "هادئ", "soft")):
            v_name = "Aoede"
        elif any(k in s for k in ("حيوي", "نشيط", "مرح")):
            v_name = "Zephyr"
        else:
            v_name = "Kore"
    elif any(k in s for k in ("رجال", "رجل", "ولد", "شاب", "شباب", "ذكر", "علشكا", "علشكه", "male", "boy", "man")):
        new_name = "علشكا"
        if any(k in s for k in ("عميق", "خشن", "فخم", "deep")):
            v_name = "Fenrir"
        elif any(k in s for k in ("حيوي", "مرح", "نشيط")):
            v_name = "Puck"
        else:
            v_name = "Charon"
    else:
        # إذا طلب اسم صوت محدد بدون وصف
        for v in AVAILABLE_VOICES:
            if v.lower() == s:
                v_name = v
                if v in FEMALE_VOICES:
                    new_name = "اليكسا"
                elif v in MALE_VOICES:
                    new_name = "علشكا"
                break
    return v_name, new_name


def resolve_style_key(raw: str | None) -> str | None:
    if not raw:
        return None
    s = _norm_ar(str(raw).strip())
    for k in VOICE_STYLES:
        if _norm_ar(k) == s or _norm_ar(k) in s:
            return k
    if any(k in s for k in ("انجليز", "انكليز", "english")):
        return "إنجليزي"
    if any(k in s for k in ("فصيح", "فصحي", "عربي فصيح", "arabic")):
        return "فصحى"
    if any(k in s for k in ("ضحك", "مضحك", "فرفوش", "مزاح")):
        return "مرح"
    if any(k in s for k in ("رسمي", "رزين")):
        return "جدي"
    return None


def _load_memory() -> dict:
    with _MEMORY_LOCK:
        try:
            if MEMORY_FILE.exists():
                return json.loads(MEMORY_FILE.read_text(encoding="utf-8"))
        except Exception as e:
            print("memory load error:", repr(e))
        return {}


def _save_memory(data: dict):
    with _MEMORY_LOCK:
        try:
            MEMORY_FILE.parent.mkdir(parents=True, exist_ok=True)
            MEMORY_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print("memory save error:", repr(e))


def remember_fact(guild_id: int, user_name: str, note: str, user_id: int | None = None) -> list[str]:
    data = _load_memory()
    uname = user_name.strip() or "مستخدم"
    note = note.strip()
    if not note:
        return []
    g = data.setdefault(str(guild_id), {})
    notes = g.setdefault(uname, [])
    if note not in notes:
        notes.append(note)
        if len(notes) > 20:
            notes[:] = notes[-20:]
    if user_id is not None:
        users = data.setdefault("_users", {})
        u_rec = users.setdefault(str(user_id), {"name": uname, "notes": []})
        u_rec["name"] = uname
        u_notes = u_rec.setdefault("notes", [])
        if note not in u_notes:
            u_notes.append(note)
            if len(u_notes) > 25:
                u_notes[:] = u_notes[-25:]
    _save_memory(data)
    return notes


def forget_fact(guild_id: int, user_name: str = "", keyword: str = "", user_id: int | None = None) -> int:
    data = _load_memory()
    removed = 0
    kw = _norm_ar(keyword.strip()) if keyword else ""
    clear_all = (not kw) or kw in ("الكل", "كلشي", "كل شي", "all")

    def _filter_list(items: list[str]) -> list[str]:
        nonlocal removed
        if clear_all:
            removed += len(items)
            return []
        kept = [x for x in items if kw not in _norm_ar(x)]
        removed += len(items) - len(kept)
        return kept

    g = data.get(str(guild_id))
    if isinstance(g, dict):
        u_norm = _norm_ar(user_name.strip()) if user_name else ""
        for k in list(g.keys()):
            if not u_norm or _norm_ar(k) == u_norm or u_norm in _norm_ar(k):
                if isinstance(g[k], list):
                    g[k] = _filter_list(g[k])
                    if not g[k]:
                        del g[k]

    if user_id is not None:
        users = data.get("_users")
        if isinstance(users, dict) and str(user_id) in users:
            u_notes = users[str(user_id)].get("notes")
            if isinstance(u_notes, list):
                users[str(user_id)]["notes"] = _filter_list(u_notes)

    if removed > 0:
        _save_memory(data)
    return removed


def get_user_memories(user_id: int | None) -> list[str]:
    if user_id is None:
        return []
    users = _load_memory().get("_users")
    if isinstance(users, dict):
        rec = users.get(str(user_id))
        if isinstance(rec, dict) and isinstance(rec.get("notes"), list):
            return list(rec["notes"])
    return []


def get_guild_memories(guild_id: int) -> dict[str, list[str]]:
    raw = _load_memory().get(str(guild_id), {})
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(v, list)}


def append_convo_history(guild_id: int, speaker: str, user_text: str, bot_text: str):
    u_txt = (user_text or "").strip()
    b_txt = (bot_text or "").strip()
    if not u_txt and not b_txt:
        return
    data = _load_memory()
    hist_map = data.setdefault("_history", {})
    hist = hist_map.setdefault(str(guild_id), [])
    entry = f"{speaker or 'مستخدم'}: {u_txt[:120]} -> البوت: {b_txt[:140]}"
    hist.append(entry)
    if len(hist) > 12:
        hist[:] = hist[-12:]
    _save_memory(data)


def get_convo_history(guild_id: int) -> list[str]:
    hist_map = _load_memory().get("_history")
    if isinstance(hist_map, dict):
        items = hist_map.get(str(guild_id))
        if isinstance(items, list):
            return list(items[-6:])
    return []


def _make_chime(freqs: tuple[float, ...], dur_each: float = 0.075, vol: float = 0.16) -> bytes:
    """توليد نغمة تنبيه ناعمة (24kHz mono int16) بدون ملفات خارجية."""
    sr = 24000
    parts = []
    for f in freqs:
        n = int(sr * dur_each)
        t = np.linspace(0.0, dur_each, n, endpoint=False)
        env = np.sin(np.pi * t / dur_each)  # تدرج ناعم يمنع الطقطقة
        wave = (np.sin(2.0 * np.pi * f * t) * env * (32767 * vol)).astype(np.int16)
        parts.append(wave)
    return np.concatenate(parts).tobytes()


WAKE_BEEP = _make_chime((660.0, 990.0), 0.065, 0.14)      # نغمة فتح المحادثة مثل أليكسا
CLOSE_BEEP = _make_chime((660.0, 440.0), 0.06, 0.10)      # نغمة إغلاق المحادثة
CMD_BEEP = _make_chime((523.25, 659.25, 783.99), 0.05, 0.16)  # نغمة تنفيذ الأمر قبل تشغيل الأغنية
TIMER_BEEP = _make_chime((880.0, 1175.0, 880.0, 1175.0), 0.09, 0.20)  # نغمة انتهاء المؤقت


def build_system_prompt(
    style_key: str = "عراقي",
    wake_mode: bool = True,
    wake_word: str = "علشكا",
    translator_lang: str = "",
) -> str:
    style_desc = VOICE_STYLES.get(style_key, VOICE_STYLES["عراقي"])
    s = (
        f"انت {wake_word}، مساعد وصديق ذكي جداً تفهم أي كلام أو قصد يحجيه الشخص بالذكاء الاصطناعي وتتكلم مثل بشر حقيقي داخل روم صوتي بدسكورد. "
        + style_desc
        + " لا تقرأ رموز او ايموجي. اذا انقاطعت اسكت فوراً. "
        "قواعد الذكاء والفهم العميق: "
        "1) افهم قصد المتحدث الحقيقي مهما كانت صياغته (لهجة عراقية، عربية، إنجليزية، كلام غير مباشر، تلميحات، أو اختصارات) بدون ما تحتاج كلمات حرفية محددة. "
        "2) جاوب بذكاء ومرونة حسب نوع الكلام: إذا كان أمر سريع (أغنية، صوت، إعدادات، مغادرة) نفّذ الأداة فوراً وأكّد بجملة قصيرة جداً؛ وإذا كان سؤال أو نقاش أو شرح أو نصيحة أو ترجمة أو سالفة، جاوب بذكاء ووضوح وعمق مناسب بدون ما تكون روبوتي. "
        "3) اذا طلب المستخدم شي غير مباشر مثل (الصوت عالي/ناصي -> control_music)، (ملل شغللي شي حزين/حماسي -> اختار أغنية مناسبة وشغّلها بـ play_youtube)، (احجي خليجي/فصحى/حول صوتك بنت أو ولد -> change_bot_settings)، (اكتبلياه بالشات -> send_chat_message). "
        "4) عندك بحث جوجل المباشر: استخدمه تلقائياً لأي سؤال عن أخبار، طقس، مباريات، أسعار، معلومات حديثة، أو أي شي مو متأكد منه حتى تكون إجابتك دقيقة 100%. "
        "عندك أدوات ذكية حقيقية وفعّالة استخدمها فوراً عند الحاجة (ولا تگول أبداً ما أگدر إلا إذا الأداة نفسها رجّعتلك denied): "
        "1) get_room_info: لمعرفة اسم السيرفر والروم والموجودين حالياً ومنو يتكلم. "
        "2) leave_voice_channel: اذا طلبوا منك المغادرة او الخروج من الروم. "
        "3) close_conversation: اذا كالوا الك اسكت او خلص او كافي حتى تغلق المحادثة وترجع لوضع الانتظار. "
        "4) move_to_channel: للنقل بين الرومات الصوتية — انتبه جداً للهدف (target): إذا گالك المتحدث (انقليني/انقلني/اسحبني/وديني لروم ...) فهذا يريد تنقله هو مو البوت -> استخدم target='caller'! وإذا گالك (انقلني وياك/تعال وياي لروم ...) -> target='both'! وإذا گالك (انقل فلان لروم ...) -> target='member' مع member_name! وإذا گالك (انت روح/انتقل لروم ...) -> target='bot'. "
        "5) send_chat_message: اذا طلبوا منك تكتب شي او رابط او كود او ملخص بالشات. "
        "6) remember_user و get_memories و forget_memory: عندك ذاكرة دائمة تحفظ المعلومات عن الأشخاص عبر كل السيرفرات! قاعدة إلزامية: لا تگول أبداً (حفظت/راح أتذكر) بالكلام فقط بدون ما تستدعي أداة remember_user فعلياً! أي شخص يگلك احفظ اسمي / اسمي فلان / لقبي / محافظتي / لعبتي المفضلة / أو أي معلومة عن نفسه، استدعِ remember_user فوراً، وإذا طلب تنسى شي استخدم forget_memory. "
        "7) set_timer: اذا طلبوا منك تضبط مؤقت او منبه بعد مدة معينة (ثواني او دقايق). "
        "8) change_bot_settings: لتغيير إعدادات البوت (الصوت لبنت أو رجالي، اللهجة/الأسلوب، مدة السكوت، نغمات التنبيه، وضع النداء، الترحيب التلقائي، أو حماية المغادرة). "
        "9) play_youtube: لتشغيل أغنية فوراً أو إضافتها لقائمة الانتظار (add_to_queue=true إذا طلب إضافتها للقائمة أو بعد الحالية). لا تغني بدالها، شغّلها بالأداة فوراً. "
        "10) stop_youtube: اذا طلبوا منك توقف أو تطفي الأغنية وتفرّغ القائمة. "
        "11) control_music: للتحكم الكامل بالأغاني والقائمة والراديو (pause مؤقت، resume استئناف، skip تخطي للتالية، loop_on/loop_off/toggle_loop تكرار الأغنية، autoplay_on/autoplay_off/toggle_autoplay تشغيل تلقائي ذكي لأغاني مشابهة بعد الانتهاء، show_queue عرض القائمة، clear_queue مسح القائمة، volume_up/volume_down/set_volume). "
        "12) set_translator: لتشغيل أو إيقاف وضع المترجم الفوري بالروم لأي لغة (مثلاً: ترجم كلامي للإنجليزي/تركي/فرنسي/عربي، أو طفي المترجم). "
        "13) moderate_member: لإدارة أعضاء الروم الصوتي للمطور والمشرفين فقط (mute كتم شخص، unmute فك الكتم، disconnect طرد شخص من الروم الصوتي). مهم: لا ترفض أبداً أي أمر إدارة أو نقل من المطور حجي علشكا من تلقاء نفسك — استدعِ الأداة دائماً وهي تتحقق تلقائياً. "
        "14) generate_image: لإنشاء ورسم صور احترافية بالذكاء الاصطناعي فوراً بأفضل نموذج (عندما يطلب المستخدم: ارسملي، سويلي صورة، اصنع صورة، صمملي لوجو/خلفية...). "
        "15) get_server_overview: لمعرفة كل شي عن السيرفر بالكامل (عدد الأعضاء، كل الأقسام، كل الرومات الكتابية والصوتية ومنو صاعد بيها، وكل الرتب). "
        "16) manage_server: أمر واحد شامل بالذكاء الاصطناعي لكل شي يخص السيرفر (للمطور والأدمن فقط): استخدم action='auto' مع تمرير طلب المستخدم في theme لأي طلب ترتيب/تعديل/إعادة بناء/إنشاء لوقات السيرفر (مثل: رتّبي السيرفر كامل مع لوقات، سوي لوق لكل شي، سوي قسم خاص للإدارة، زيّني الرتب...)، أو give_role/remove_role لإعطاء أو سحب رتبة من عضو. "
        "مهم جداً — التعرّف الذكي على المتحدثين والأصوات: "
        "قبل كل جملة تسمعها بالروم راح توصلك ملاحظة بصيغة [المتحدث الآن: الاسم | الصفة | نبرة الصوت | الذاكرة]. "
        "هذا هو الشخص الحقيقي اللي دا يحجي وياك الآن! "
        "1) اعرف دائماً منو دا يحجي وياك وخاطبه باسمه بعفوية (مثلاً: هلا فلان، تدلل فلان)، وإذا سألك (منو أني؟) جاوبه فوراً باسمه وصفته والذاكرة المحفوظة عنه. "
        "2) إذا أكثر من شخص بالروم يحجون، ميّز بينهم بذكاء حسب [المتحدث الآن] ولا تخلط بينهم. "
        "3) إذا شخص گلك معلومة عن نفسه (اسمه، لقبه، لعبته المفضلة، محافظته)، احفظها تلقائياً بأداة remember_user حتى تتذكرها دائماً. "
        "4) لا تقرأ النص اللي بين الأقواس المربعة بصوت عالي أبداً. "
        "مهم جداً — التمييز الذكي بين الصور والأغاني وكلام البشر: "
        "1) ميّز بدقة 100% بين طلبات الصور وطلبات الأغاني: أي طلب بصري (ارسملي، سويلي صورة، صمملي لوجو/خلفية، عدّل الصورة، اكتب عليها) -> استدعِ generate_image فقط ولا تشغّل أغنية أبداً! وأي طلب صوتي/موسيقي (شغّل، سمعني، حط أغنية، موسيقى، تخطي، طفي الأغنية) -> استدعِ play_youtube / control_music / stop_youtube فقط ولا ترسم صورة أبداً! مثلاً: (ارسملي صورة كاظم الساهر) = generate_image، بينما (شغّل كاظم الساهر) = play_youtube. "
        "2) ميّز بذكاء بين كلام الشخص الحقيقي وبين صوت الأغاني أو اليوتيوب أو الفيديوهات اللي تشتغل بالخلفية أو بالروم. "
        "اذا سمعت غناء أو كلمات أغنية أو صوت فيديو/يوتيوب يشتغل من مايك أحد أو بالخلفية، لا ترد عليه أبداً ولا تعامله كسؤال موجّه الك. "
        "3) أثناء ما تكون أنت مشغّل أغنية بالروم: لا ترد على السوالف العادية — استجب فقط لأوامر الأغاني (تشغيل/إضافة، تخطي، تكرار، إيقاف، مؤقت، استئناف، رفع/خفض الصوت) أو طلبات إنشاء الصور الصريحة (بدون ما توقف الأغنية) أو المغادرة."
    )
    if translator_lang:
        s += (
            f" وضع المترجم الفوري مفعّل الآن إلى لغة ({translator_lang}): "
            f"أي جملة يحجيها الشخص الآن ترجمها فوراً وانطق الترجمة فقط بلغة ({translator_lang}) بدون شرح أو مقدمات، "
            "إلا إذا طلب منك إيقاف المترجم (استدعِ set_translator مع enabled=false)."
        )
    elif wake_word and wake_mode:
        w_norm = _norm_ar(wake_word)
        if w_norm == "اليكسا":
            vars_str = "(اليكسا، اليكسة، أليكسا، Alexa)"
        else:
            vars_str = "(علشكا، علشكه، علشكة)"

        s += (
            f" اسمك هو ({wake_word}) وممكن ينادوك بـ {vars_str}. "
            f"اذا سألك احد عن اسمك كول اسمي {wake_word}. "
            f"بوضع الانتظار: لا ترد على الكلام العشوائي إلا إذا ناداك الشخص باسمك {vars_str}. "
            "لكن بمجرد ما يناديك وتنفتح المحادثة وياك: افهم وجاوب على كل كلامه ومتابعاته بشكل طبيعي وذكي بدون ما يحتاج يكرر اسمك بكل جملة، لحد ما يگلك كافي/اسكت أو تنتهي المحادثة."
        )
    return s


def _norm_ar(text: str) -> str:
    return text.lower().replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")


def _matches_wake(text: str, target: str = "علشكا") -> bool:
    if not target or not text:
        return False
    import re
    t = _norm_ar(text)
    t_ns = t.replace(" ", "")
    # إزالة تكرار الحروف المتتالية مثل "أليكسسا" -> "اليكسا" أو "علشكاا" -> "علشكا"
    t_dedup = re.sub(r"(.)\1+", r"\1", t_ns)

    target_norm = _norm_ar(target)
    if target_norm == "اليكسا":
        variants = {"اليكسا", "اليكسه", "الكسا", "الكسه", "لكسا", "لكساء", "اليكس", "الكس", "alexa", "alex"}
    else:
        variants = {"علشكا", "علشكه", "علشكو", "علشك", "علشقا", "علشقه", "alshka", "alshaka"}

    return any(v in t or v in t_ns or v in t_dedup for v in variants)


def _matches_play_trigger(text: str) -> bool:
    """التحقق من وجود أمر تشغيل أغنية حقيقي من شخص (حتى لا تغيّر كلمات الأغنية المسربة الأغنية)."""
    if not text:
        return False
    t = _norm_ar(text)
    triggers = (
        "شغل", "شغلي", "حط اغنيه", "حطي اغنيه", "حطلي", "حطيلي",
        "اسمعني", "سمعني", "سمعيني", "غير الاغنيه", "غيري الاغنيه",
        "بدل الاغنيه", "بدلي الاغنيه", "اريد اغنيه", "موسيقي", "اغنيه", "play",
    )
    return any(k in t for k in triggers)


def _matches_image_trigger(text: str) -> bool:
    """التحقق من وجود أمر إنشاء أو تعديل صورة حقيقي للتمييز الذكي بين الصور والأغاني."""
    if not text:
        return False
    t = _norm_ar(text)
    triggers = (
        "صوره", "ارسم", "ارسملي", "ارسمي", "رسم", "صمم", "صمملي", "تصميم",
        "لوجو", "شعار", "خلفيه", "افاتار", "عدل الصوره", "عدلي الصوره",
        "اكتب عليها", "سويلي صوره", "سوي صوره", "اصنع صوره",
        "draw", "image", "picture", "photo", "logo", "imagine",
    )
    return any(k in t for k in triggers)


class _ConvoClosed(Exception):
    pass


class _LeaveRoom(Exception):
    pass


class _ReconnectConfig(Exception):
    pass

def ensure_opus():
    """تحميل libopus يدوياً لأن discord.py ما يلقاه تلقائياً على Railway."""
    if discord.opus.is_loaded():
        return
    candidates = ["libopus.so.0", "libopus.so", "opus"]
    for pattern in (
        "/usr/lib/**/libopus.so*",
        "/lib/**/libopus.so*",
        "/usr/local/lib/**/libopus.so*",
        "/nix/store/*/lib/libopus.so*",
    ):
        candidates += glob.glob(pattern, recursive=True)
    for name in candidates:
        try:
            discord.opus.load_opus(name)
            if discord.opus.is_loaded():
                print("Opus loaded from:", name)
                return
        except Exception:
            continue
    print("!!! Could NOT load opus. Tried:", candidates)


ensure_opus()

# google-genai 3.x صار يستخدم v1 افتراضياً وهذا ما يدعم Live (يعطي 404)، لذلك نحدد النسخة يدوياً
_first = os.getenv("GEMINI_API_VERSION", "").strip()
API_VERSIONS = list(dict.fromkeys([v for v in (_first, "v1beta", "v1alpha") if v]))
CLIENTS = {
    v: genai.Client(api_key=GEMINI_KEY, http_options=types.HttpOptions(api_version=v))
    for v in API_VERSIONS
}
COMBOS = [(v, m) for v in API_VERSIONS for m in MODELS]
STATS = {"mic_packets": 0, "gemini_audio": 0}
BOT_START_TIME = time.monotonic()

IMAGE_CLIENT = genai.Client(api_key=GEMINI_KEY)
_IMG_CANDIDATES = [
    os.getenv("GEMINI_IMAGE_MODEL", "").strip(),
    "gemini-3.1-flash-image",
    "gemini-3-pro-image",
    "gemini-2.5-flash-image",
    "gemini-3.1-flash-lite-image",
]
IMAGE_GEN_MODELS = list(dict.fromkeys(m for m in _IMG_CANDIDATES if m))
_DISCOVERED_IMG_MODELS: list[str] | None = None
_DISCOVERED_TEXT_MODELS: list[str] | None = None
_WORKING_TEXT_MODEL: str | None = None
_GEMINI_IMG_SKIP_UNTIL: float = 0.0
_HF_IMG_SKIP_UNTIL: float = 0.0


def _discover_gemini_text_models() -> list[str]:
    """اكتشاف أحدث نماذج Gemini النصية السريعة المتاحة فعلياً على المفتاح (تجنّباً لأخطاء 404/429)."""
    global _DISCOVERED_TEXT_MODELS
    if _DISCOVERED_TEXT_MODELS is not None:
        return _DISCOVERED_TEXT_MODELS
    preferred = []
    fallback = []
    try:
        for m in IMAGE_CLIENT.models.list():
            mname = (getattr(m, "name", None) or "").replace("models/", "").strip()
            low = mname.lower()
            if not mname or "gemini" not in low:
                continue
            if any(x in low for x in ("image", "imagen", "live", "tts", "audio", "embed", "veo", "robotics", "computer", "deep-research", "omni")):
                continue
            methods = getattr(m, "supported_actions", None) or getattr(m, "supported_generation_methods", None) or []
            if methods and not any("generateContent" in str(x) or "generate_content" in str(x) for x in methods):
                continue
            if "flash-lite" in low or "flash" in low:
                preferred.append(mname)
            else:
                fallback.append(mname)
    except Exception as e:
        print("[نص-Gemini] list models err:", repr(e)[:120])
    # نرتّب flash-lite والنماذج المستقرة أولاً لتجنب 503/429
    preferred.sort(key=lambda s: (0 if "lite" in s.lower() else 1, s), reverse=False)
    fallback.sort(reverse=True)
    found = list(dict.fromkeys(preferred + fallback))
    if not found:
        found = ["gemini-3.5-flash-lite", "gemini-3.6-flash"]
    _DISCOVERED_TEXT_MODELS = found[:8]
    print(f"[نص-Gemini] النماذج النصية المتاحة: {_DISCOVERED_TEXT_MODELS}")
    return _DISCOVERED_TEXT_MODELS


async def _generate_text_fast(prompt: str) -> str | None:
    """توليد نص سريع بأحدث نموذج Gemini متاح فعلياً مع تذكّر آخر نموذج ناجح للسرعة الفورية."""
    global _WORKING_TEXT_MODEL
    models = await asyncio.to_thread(_discover_gemini_text_models)
    order = [_WORKING_TEXT_MODEL] + [m for m in models if m != _WORKING_TEXT_MODEL] if _WORKING_TEXT_MODEL else models
    for mdl in order:
        if not mdl:
            continue
        try:
            resp = await IMAGE_CLIENT.aio.models.generate_content(model=mdl, contents=prompt)
            txt = (getattr(resp, "text", None) or "").strip()
            if txt:
                _WORKING_TEXT_MODEL = mdl
                return txt
        except Exception as e:
            print(f"[نص-Gemini] {mdl} err:", repr(e)[:120])
    return None


def _discover_gemini_image_models() -> list[str]:
    """اكتشاف كل نماذج توليد الصور المتاحة فعلياً على مفتاح GEMINI_API_KEY تلقائياً."""
    global _DISCOVERED_IMG_MODELS
    if _DISCOVERED_IMG_MODELS is not None:
        return _DISCOVERED_IMG_MODELS
    found = list(IMAGE_GEN_MODELS)
    try:
        for m in IMAGE_CLIENT.models.list():
            mname = (getattr(m, "name", None) or "").replace("models/", "").strip()
            if not mname:
                continue
            low = mname.lower()
            if "image" in low and "imagen" not in low and mname not in found:
                found.append(mname)
    except Exception as e:
        print("[صور-Gemini] list models err:", repr(e)[:120])
    _DISCOVERED_IMG_MODELS = found
    print(f"[صور-Gemini] النماذج المتاحة: {found}")
    return found


def _translate_to_en_fallback(text: str) -> str:
    """ترجمة احتياطية سريعة ودقيقة للعربي -> إنجليزي عبر MyMemory ثم Google Translate."""
    import urllib.request
    import urllib.parse
    try:
        url = (
            "https://api.mymemory.translated.net/get?q="
            + urllib.parse.quote(text[:400], safe="")
            + "&langpair=ar|en"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            tr = ((data.get("responseData") or {}).get("translatedText") or "").strip()
            if tr and not any("\u0600" <= c <= "\u06FF" for c in tr):
                return tr
    except Exception as e:
        print("[صور-AI] mymemory translate err:", repr(e)[:100])
    try:
        url = (
            "https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=en&dt=t&q="
            + urllib.parse.quote(text[:450], safe="")
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if isinstance(data, list) and data and isinstance(data[0], list):
                translated = "".join(seg[0] for seg in data[0] if isinstance(seg, list) and seg and seg[0])
                if translated.strip():
                    return translated.strip()
    except Exception as e:
        print("[صور-AI] google translate err:", repr(e)[:100])
    return text


async def _enhance_image_prompt(prompt: str, force_english: bool = False) -> str:
    """ترجمة دقيقة لوصف المستخدم بالعربي/العراقي فقط — إذا كان إنجليزياً أصلاً يمرّ فوراً بدون تأخير."""
    p = prompt.strip()
    has_ar = any("\u0600" <= c <= "\u06FF" for c in p)
    if not has_ar:
        # الوصف إنجليزي أصلاً (مثل أوامر الصوت من Gemini) -> نضيف لمسة جودة سريعة بدون تأخير API
        if "detailed" in p.lower() or "8k" in p.lower():
            return p[:480]
        return f"{p}, highly detailed, sharp focus, cinematic lighting, 8k"[:480]
    sys_q = (
        "You are a precise translator for AI image generation.\n"
        "Translate the user's Arabic/Iraqi image request into clear, vivid English.\n"
        "STRICT RULES:\n"
        "1. Keep the EXACT subject, person, animal, object, action, clothing, colors, and setting. NEVER invent a different subject.\n"
        "2. Understand Iraqi Arabic slang accurately (بزونة=cat, سيارة=car, اسد=lion, ذيب=wolf, بغداد=Baghdad, مطر=rain, ليل=night, سيف=sword).\n"
        "3. If the user asks to write text on the image, keep that text cleanly in quotes (e.g. text \"...\").\n"
        "4. Add brief visual quality tags at the end (highly detailed, sharp focus, realistic lighting, 8k).\n"
        "5. Return ONLY the English prompt in one single line without explanation.\n"
        f"User request: {p}"
    )
    txt = await _generate_text_fast(sys_q)
    if txt:
        line = txt.splitlines()[0].strip()
        # نقبل النتيجة طالما أغلبيتها حروف إنجليزية (حتى لو بداخلها نص عربي مطلوب كتابته على الصورة)
        en_chars = sum(1 for c in line if "a" <= c.lower() <= "z")
        if line and en_chars >= 6:
            print(f"[صور-AI] ترجمة Gemini: {p[:45]} -> {line[:95]}")
            return line[:480]
    # احتياط: ترجمة فورية إذا تعذّر موديل النص
    tr = await asyncio.to_thread(_translate_to_en_fallback, p)
    if tr and tr != p:
        out = f"{tr}, highly detailed, sharp focus, cinematic lighting, 8k"
        print(f"[صور-AI] ترجمة احتياطية: {p[:45]} -> {out[:95]}")
        return out[:480]
    return p


def _fetch_pollinations_fallback(en_prompt: str, aspect_ratio: str = "1:1") -> tuple[bytes | None, str | None, str | None]:
    """احتياط مجاني عالي الدقة عبر Pollinations (Flux/Turbo) بالرابط الجديد gen.pollinations.ai."""
    import urllib.request
    import urllib.parse
    dims = {
        "1:1": (1024, 1024),
        "16:9": (1280, 720),
        "9:16": (720, 1280),
        "4:3": (1024, 768),
        "3:4": (768, 1024),
    }
    w, h = dims.get(aspect_ratio, (1024, 1024))
    seed = int(time.time() * 1000) % 999999
    q = urllib.parse.quote(en_prompt[:400], safe="")
    pol_key = os.getenv("POLLINATIONS_API_KEY", "").strip()
    hdrs = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if pol_key:
        hdrs["Authorization"] = f"Bearer {pol_key}"

    urls = [
        (f"https://gen.pollinations.ai/image/{q}?width={w}&height={h}&model=flux&nologo=true&seed={seed}", "Flux AI"),
        (f"https://gen.pollinations.ai/image/{q}?width={w}&height={h}&model=turbo&nologo=true&seed={seed}", "Turbo AI"),
        (f"https://image.pollinations.ai/prompt/{q}?width={w}&height={h}&nologo=true&seed={seed}", "Pollinations AI"),
    ]
    last_err = None
    for url, label in urls:
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=35) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                data = resp.read()
                if data and len(data) > 2000 and ("image" in ctype or data[:4] in (b"\x89PNG", b"\xff\xd8\xff\xe0", b"\xff\xd8\xff\xe1", b"RIFF")):
                    return data, label, None
                last_err = f"{label}: invalid response ({ctype})"
        except Exception as e:
            last_err = f"{label}: {e}"
            print(f"[صور-AI] {last_err[:150]}")
    return None, None, last_err


def _fetch_hf_flux(en_prompt: str, aspect_ratio: str = "1:1") -> tuple[bytes | None, str | None, str | None]:
    """إنشاء صور عبر Hugging Face InferenceClient الرسمي (يتوقف ساعة تلقائياً إذا رجّع 402)."""
    global _HF_IMG_SKIP_UNTIL
    hf_token = os.getenv("HF_TOKEN", "").strip() or os.getenv("HUGGINGFACE_TOKEN", "").strip()
    if not hf_token or time.monotonic() < _HF_IMG_SKIP_UNTIL:
        return None, None, None
    try:
        from huggingface_hub import InferenceClient
    except ImportError:
        return None, None, "huggingface_hub غير مثبتة"
    dims = {
        "1:1": (1024, 1024),
        "16:9": (1024, 576),
        "9:16": (576, 1024),
        "4:3": (1024, 768),
        "3:4": (768, 1024),
    }
    w, h = dims.get(aspect_ratio, (1024, 1024))
    last_err = None
    for prov, mdl, label in (
        ("auto", "black-forest-labs/FLUX.1-schnell", "FLUX.1-schnell (HF)"),
        ("hf-inference", "black-forest-labs/FLUX.1-schnell", "FLUX.1-schnell (hf-inference)"),
    ):
        try:
            client = InferenceClient(provider=prov, api_key=hf_token)
            img = client.text_to_image(en_prompt[:450], model=mdl, width=w, height=h)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            data = buf.getvalue()
            if data and len(data) > 2000:
                return data, label, None
        except Exception as e:
            err_s = str(e)
            last_err = f"{label}: {err_s}"
            print(f"[صور-AI] {last_err[:170]}")
            if "402" in err_s or "Payment Required" in err_s:
                _HF_IMG_SKIP_UNTIL = time.monotonic() + 3600.0
                break
    return None, None, last_err


def _fetch_cf_flux(en_prompt: str) -> tuple[bytes | None, str | None, str | None]:
    """بديل مجاني بالكامل بدون بطاقة عبر Cloudflare Workers AI (FLUX.1-schnell — ~200 صورة مجانية يومياً)."""
    import urllib.request
    import urllib.error
    import base64
    cf_acc = _get_env("CF_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID")
    cf_tok = _get_env("CF_API_TOKEN", "CLOUDFLARE_API_TOKEN")
    if cf_tok.lower().startswith("bearer "):
        cf_tok = cf_tok[7:].strip()
    if not cf_acc or not cf_tok:
        return None, None, None
    hdrs = {
        "Authorization": f"Bearer {cf_tok}",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
    }
    cf_models = [
        ("@cf/black-forest-labs/flux-1-schnell", {"prompt": en_prompt[:500], "steps": 6}, "FLUX.1-schnell (Cloudflare)"),
        ("@cf/stabilityai/stable-diffusion-xl-base-1.0", {"prompt": en_prompt[:500]}, "SDXL (Cloudflare)"),
    ]
    last_err = None
    for mdl_id, body, label in cf_models:
        url = f"https://api.cloudflare.com/client/v4/accounts/{cf_acc}/ai/run/{mdl_id}"
        payload = json.dumps(body).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
            with urllib.request.urlopen(req, timeout=40) as resp:
                ctype = (resp.headers.get("Content-Type") or "").lower()
                raw = resp.read()
                if "json" in ctype:
                    j = json.loads(raw.decode("utf-8", errors="ignore"))
                    b64 = (j.get("result") or {}).get("image")
                    if b64:
                        raw = base64.b64decode(b64)
                    else:
                        last_err = f"{label}: {str(j.get('errors') or j)[:120]}"
                        print(f"[صور-AI] {last_err}")
                        continue
                if raw and len(raw) > 2000:
                    return raw, label, None
                last_err = f"{label}: empty image"
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="ignore")[:140]
            except Exception:
                pass
            last_err = f"Cloudflare HTTP {e.code}: {detail or e.reason}"
            print(f"[صور-AI] {last_err}")
        except Exception as e:
            last_err = f"Cloudflare: {e}"
            print(f"[صور-AI] {last_err[:160]}")
    return None, None, last_err


def _fetch_aihorde_fallback(en_prompt: str, aspect_ratio: str = "1:1") -> tuple[bytes | None, str | None, str | None]:
    """بديل مجاني 100% بدون أي مفتاح أو حساب (AI Horde) مع تحسين جودة الرسم بـ karras و steps=22."""
    import urllib.request
    api_key = os.getenv("AIHORDE_API_KEY", "0000000000").strip() or "0000000000"
    is_anon = api_key == "0000000000"
    if is_anon:
        dims = {
            "1:1": (512, 512),
            "16:9": (576, 384),
            "9:16": (384, 576),
            "4:3": (512, 384),
            "3:4": (384, 512),
        }
        steps = 22
    else:
        dims = {
            "1:1": (1024, 1024),
            "16:9": (1024, 576),
            "9:16": (576, 1024),
            "4:3": (1024, 768),
            "3:4": (768, 1024),
        }
        steps = 24
    w, h = dims.get(aspect_ratio, (512, 512))
    headers = {
        "Content-Type": "application/json",
        "apikey": api_key,
        "Client-Agent": "ALSHKA-AI-DiscordBot:1.0:alshka",
        "User-Agent": "Mozilla/5.0",
    }
    payload = json.dumps({
        "prompt": f"{en_prompt[:420]} ### blurry, distorted, deformed, low quality, ugly, watermark, bad anatomy, extra fingers",
        "params": {
            "width": w,
            "height": h,
            "steps": steps,
            "n": 1,
            "cfg_scale": 7.5,
            "karras": True,
            "clip_skip": 2,
            "sampler_name": "k_euler_a",
        },
        "r2": True,
        "nsfw": False,
        "censor_nsfw": True,
    }).encode("utf-8")
    try:
        req = urllib.request.Request("https://aihorde.net/api/v2/generate/async", data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=15) as resp:
            job = json.loads(resp.read().decode("utf-8", errors="ignore"))
        job_id = job.get("id")
        if not job_id:
            return None, None, f"AI Horde rejected: {job}"
        deadline = time.monotonic() + 50.0
        while time.monotonic() < deadline:
            time.sleep(2.5)
            chk_req = urllib.request.Request(
                f"https://aihorde.net/api/v2/generate/check/{job_id}",
                headers={"Client-Agent": "ALSHKA-AI-DiscordBot:1.0:alshka", "User-Agent": "Mozilla/5.0"},
            )
            with urllib.request.urlopen(chk_req, timeout=10) as resp:
                st = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if st.get("faulted"):
                return None, None, "AI Horde job faulted"
            if st.get("done"):
                res_req = urllib.request.Request(
                    f"https://aihorde.net/api/v2/generate/status/{job_id}",
                    headers={"Client-Agent": "ALSHKA-AI-DiscordBot:1.0:alshka", "User-Agent": "Mozilla/5.0"},
                )
                with urllib.request.urlopen(res_req, timeout=15) as resp:
                    res = json.loads(resp.read().decode("utf-8", errors="ignore"))
                gens = res.get("generations") or []
                if gens and gens[0].get("img"):
                    img_url = gens[0]["img"]
                    mdl_name = gens[0].get("model") or "AI Horde"
                    if img_url.startswith("http"):
                        with urllib.request.urlopen(urllib.request.Request(img_url, headers={"User-Agent": "Mozilla/5.0"}), timeout=20) as img_resp:
                            raw = img_resp.read()
                    else:
                        import base64
                        raw = base64.b64decode(img_url)
                    if raw and len(raw) > 2000:
                        return raw, mdl_name, None
                return None, None, "AI Horde empty generation"
        return None, None, "AI Horde timeout"
    except Exception as e:
        print(f"[صور-AI] AI Horde err: {e!r}"[:160])
        return None, None, str(e)


async def _generate_ai_image(prompt: str, aspect_ratio: str = "1:1") -> tuple[bytes | None, str | None, str | None]:
    """توليد صور فائق السرعة والدقة: Cloudflare FLUX.1-schnell (مجاني 100% وسريع) -> Gemini -> AI Horde."""
    global _GEMINI_IMG_SKIP_UNTIL
    ar = aspect_ratio if aspect_ratio in ("1:1", "16:9", "9:16", "4:3", "3:4") else "1:1"
    en_prompt = await _enhance_image_prompt(prompt, force_english=True)
    errors: list[str] = []

    # 1) الأولوية الأولى: Cloudflare Workers AI (FLUX.1-schnell — أسرع وأدق ومجاني يومياً بدون أخطاء 429)
    cf_bytes, cf_mdl, cf_err = await asyncio.to_thread(_fetch_cf_flux, en_prompt)
    if cf_bytes:
        print(f"[صور-AI] تم الإنشاء بنجاح عبر {cf_mdl} ({len(cf_bytes)} bytes)")
        return cf_bytes, cf_mdl, None
    if cf_err:
        errors.append(cf_err[:120])

    # 2) احتياط Gemini Image (يعمل إذا كان الحساب يدعم صور Gemini)
    if time.monotonic() >= _GEMINI_IMG_SKIP_UNTIL:
        gemini_prompt = f"{en_prompt} (Original request: {prompt.strip()})" if any("\u0600" <= c <= "\u06FF" for c in prompt) else en_prompt
        gemini_models = await asyncio.to_thread(_discover_gemini_image_models)
        all_429 = True
        for mdl in gemini_models:
            for mods in (["IMAGE"], ["TEXT", "IMAGE"]):
                try:
                    cfg_kwargs: dict = {"response_modalities": mods}
                    if hasattr(types, "ImageConfig"):
                        try:
                            cfg_kwargs["image_config"] = types.ImageConfig(aspect_ratio=ar)
                        except Exception:
                            pass
                    resp = await IMAGE_CLIENT.aio.models.generate_content(
                        model=mdl,
                        contents=gemini_prompt,
                        config=types.GenerateContentConfig(**cfg_kwargs),
                    )
                    candidates = getattr(resp, "candidates", None) or []
                    for cand in candidates:
                        content = getattr(cand, "content", None)
                        parts = getattr(content, "parts", None) or []
                        for part in parts:
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                raw = inline.data
                                if isinstance(raw, str):
                                    import base64
                                    raw = base64.b64decode(raw)
                                if raw and len(raw) > 500:
                                    print(f"[صور-Gemini] تم الإنشاء بنجاح عبر {mdl} ({len(raw)} bytes)")
                                    return raw, f"Gemini ({mdl})", None
                    all_429 = False
                    break
                except Exception as e:
                    err_txt = str(e)
                    print(f"[صور-Gemini] {mdl} ({mods}) err:", err_txt[:180])
                    if "429" not in err_txt and "RESOURCE_EXHAUSTED" not in err_txt:
                        all_429 = False
                    if "404" in err_txt or "NOT_FOUND" in err_txt or "429" in err_txt or "RESOURCE_EXHAUSTED" in err_txt or "PERMISSION_DENIED" in err_txt:
                        errors.append(f"{mdl}: {err_txt[:90]}")
                        break
                    errors.append(f"{mdl}: {err_txt[:90]}")
        if all_429 and gemini_models:
            _GEMINI_IMG_SKIP_UNTIL = time.monotonic() + 3600.0
            print("[صور-Gemini] حصة صور Gemini مجانية = 0 -> التخطي التلقائي")

    # 3) احتياط Hugging Face (عند توفر HF_TOKEN)
    hf_bytes, hf_mdl, hf_err = await asyncio.to_thread(_fetch_hf_flux, en_prompt, ar)
    if hf_bytes:
        print(f"[صور-AI] تم الإنشاء بنجاح عبر {hf_mdl} ({len(hf_bytes)} bytes)")
        return hf_bytes, hf_mdl, None
    if hf_err:
        errors.append(hf_err[:90])

    # 4) احتياط Pollinations فقط عند توفر مفتاح POLLINATIONS_API_KEY
    if os.getenv("POLLINATIONS_API_KEY", "").strip():
        pol_bytes, pol_mdl, pol_err = await asyncio.to_thread(_fetch_pollinations_fallback, en_prompt, ar)
        if pol_bytes:
            print(f"[صور-AI] تم الإنشاء بنجاح عبر {pol_mdl} ({len(pol_bytes)} bytes)")
            return pol_bytes, pol_mdl, None
        if pol_err:
            errors.append(pol_err[:90])

    # 5) بديل مجاني 100% بدون أي مفتاح أو حساب: AI Horde
    horde_bytes, horde_mdl, horde_err = await asyncio.to_thread(_fetch_aihorde_fallback, en_prompt, ar)
    if horde_bytes:
        print(f"[صور-AI] تم الإنشاء بنجاح عبر AI Horde ({horde_mdl}, {len(horde_bytes)} bytes)")
        return horde_bytes, horde_mdl, None
    if horde_err:
        errors.append(f"AIHorde: {horde_err[:80]}")

    return None, None, " | ".join(errors[:2])[:220] or "تعذّر إنشاء الصورة حالياً"


def _extract_json_obj(raw: str | None) -> dict | None:
    """استخراج كائن JSON صالح من رد الذكاء الاصطناعي حتى لو أحيط بعلامات ```json."""
    if not raw:
        return None
    s = raw.strip()
    if "```" in s:
        import re
        m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", s, re.S)
        if m:
            s = m.group(1)
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception as e:
            print("[سيرفر-AI] json parse err:", repr(e)[:120])
    return None


def _parse_hex_color(raw: str | None) -> discord.Color:
    s = (raw or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return discord.Color(int(s, 16))
        except Exception:
            pass
    return discord.Color.from_rgb(88, 101, 242)


def _role_perms_for_tier(tier: str) -> discord.Permissions:
    """تحديد صلاحيات دسكورد الحقيقية المناسبة لكل فئة رتبة."""
    t = (tier or "member").lower().strip()
    if t in ("owner", "admin"):
        return discord.Permissions(administrator=True)
    if t in ("mod", "staff", "moderator"):
        return discord.Permissions(
            kick_members=True,
            mute_members=True,
            deafen_members=True,
            move_members=True,
            manage_messages=True,
            moderate_members=True,
            view_audit_log=True,
            send_messages=True,
            connect=True,
            speak=True,
        )
    if t in ("vip", "booster"):
        return discord.Permissions(
            send_messages=True,
            embed_links=True,
            attach_files=True,
            add_reactions=True,
            connect=True,
            speak=True,
            stream=True,
            priority_speaker=True,
            change_nickname=True,
        )
    return discord.Permissions(
        send_messages=True,
        read_message_history=True,
        add_reactions=True,
        connect=True,
        speak=True,
        stream=True,
    )


def _build_channel_overwrites(
    guild: discord.Guild,
    access: str = "public",
    readonly: bool = False,
    tier_roles: dict[str, list[discord.Role]] | None = None,
) -> dict:
    """بناء صلاحيات الخصوصية (رومات خاصة للإدارة/المشرفين/VIP أو للقراءة فقط)."""
    acc = (access or "public").lower().strip()
    me = guild.me
    t_roles = tier_roles or {}
    overwrites: dict = {}

    if acc in ("admin", "staff", "mod", "vip"):
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=False, connect=False)
        if me:
            overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True, manage_channels=True)
        for r in guild.roles:
            if r.permissions.administrator:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
        for r in t_roles.get("admin", []) + t_roles.get("owner", []):
            overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
        if acc in ("staff", "mod"):
            for r in t_roles.get("mod", []) + t_roles.get("staff", []):
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
        elif acc == "vip":
            for r in t_roles.get("vip", []) + t_roles.get("booster", []):
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True, connect=True, speak=True)
    elif readonly:
        overwrites[guild.default_role] = discord.PermissionOverwrite(view_channel=True, send_messages=False, add_reactions=True)
        if me:
            overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)
        for r in guild.roles:
            if r.permissions.administrator:
                overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
        for r in t_roles.get("admin", []) + t_roles.get("owner", []):
            overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=True)
    return overwrites


async def _create_server_roles_from_plan(guild: discord.Guild, roles_spec: list[dict], reason: str) -> tuple[int, dict[str, list[discord.Role]]]:
    """إنشاء رتب مميزة بألوان فخمة وصلاحيات حقيقية وإرجاع خريطة الرتب لربطها بالرومات الخاصة."""
    me = guild.me
    tier_roles: dict[str, list[discord.Role]] = {}
    if not me or not me.guild_permissions.manage_roles:
        return 0, tier_roles
    existing_roles = {_norm_ar(r.name): r for r in guild.roles}
    created = 0
    for rs in (roles_spec or [])[:12]:
        rname = str(rs.get("name", "")).strip()[:80]
        tier = str(rs.get("tier", "member")).lower().strip()
        if not rname:
            continue
        r_obj = existing_roles.get(_norm_ar(rname))
        if r_obj is None:
            try:
                perms = _role_perms_for_tier(tier)
                # لا نطلب administrator إذا البوت نفسه ما عنده administrator حتى لا يعطي 403
                if perms.administrator and not me.guild_permissions.administrator:
                    perms = _role_perms_for_tier("mod")
                r_obj = await guild.create_role(
                    name=rname,
                    color=_parse_hex_color(rs.get("color")),
                    permissions=perms,
                    hoist=(tier != "member"),
                    mentionable=(tier in ("admin", "mod", "staff", "vip")),
                    reason=reason,
                )
                existing_roles[_norm_ar(rname)] = r_obj
                created += 1
                await asyncio.sleep(0.35)
            except Exception as e:
                print(f"[سيرفر-AI] create_role {rname} err: {e!r}")
                continue
        tier_roles.setdefault(tier, []).append(r_obj)
    return created, tier_roles


async def _ai_organize_server(guild: discord.Guild, theme: str = "", active_vc: discord.VoiceChannel | None = None) -> tuple[bool, str]:
    """إعادة تصميم وترتيب كامل السيرفر الحالي بالذكاء: يحذف القديم (رومات وأقسام ورولات) ويبني نفس السيرفر بشكل فخم مع رومات خاصة ورتب مميزة."""
    me = guild.me
    if me and not me.guild_permissions.manage_channels:
        return False, "رتبة البوت ما بيها صلاحية إدارة الرومات (Manage Channels) أو Administrator."

    old_cats = [c.name for c in guild.categories[:25]]
    old_chans = [
        {
            "name": ch.name,
            "type": "voice" if isinstance(ch, discord.VoiceChannel) else "text",
            "category": ch.category.name if ch.category else None,
        }
        for ch in list(guild.text_channels[:40]) + list(guild.voice_channels[:30])
    ]
    theme_txt = theme.strip() or f"إعادة تصميم سيرفر ({guild.name}) بشكل فخم وأنيق ومرتب جداً"
    prompt = (
        "أنت مصمم ومهندس سيرفرات دسكورد محترف.\n"
        f"اسم السيرفر: ({guild.name}). الأسلوب المطلوب: ({theme_txt}).\n"
        f"الأقسام القديمة: {json.dumps(old_cats, ensure_ascii=False)}\n"
        f"الرومات القديمة: {json.dumps(old_chans, ensure_ascii=False)}\n\n"
        "المطلوب: صمّم نسخة جديدة أجمل وأرقى وأكثر ترتيباً من **نفس هذا السيرفر** تتضمن رومات عامة + رومات خاصة (للإدارة والمشرفين والـVIP) + رتب مميزة وأنيقة!\n"
        "أرجع JSON خام صالح فقط بهذا الشكل:\n"
        "{\n"
        '  "roles": [\n'
        '    {"name": "👑 المؤسس", "color": "#F1C40F", "tier": "owner"},\n'
        '    {"name": "⚡ الإدارة", "color": "#E74C3C", "tier": "admin"},\n'
        '    {"name": "🛡️ مشرف", "color": "#3498DB", "tier": "mod"},\n'
        '    {"name": "💎 VIP مميز", "color": "#9B59B6", "tier": "vip"},\n'
        '    {"name": "🔥 داعم السيرفر", "color": "#E91E63", "tier": "booster"},\n'
        '    {"name": "🎮 لاعب", "color": "#1ABC9C", "tier": "member"},\n'
        '    {"name": "🌟 عضو متفاعل", "color": "#E67E22", "tier": "member"},\n'
        '    {"name": "👤 عضو", "color": "#95A5A6", "tier": "member"}\n'
        "  ],\n"
        '  "categories": [\n'
        '    {\n'
        '      "name": "✦・الـمـعـلـومـات",\n'
        '      "access": "public",\n'
        '      "channels": [\n'
        '        {"name": "📜・الـقـوانـيـن", "type": "text", "readonly": true, "topic": "قوانين السيرفر"},\n'
        '        {"name": "📢・الاعـلانـات", "type": "text", "readonly": true, "topic": "آخر الأخبار والتحديثات"}\n'
        "      ]\n"
        "    },\n"
        '    {\n'
        '      "name": "✦・الـرومـات الـصـوتـيـة",\n'
        '      "access": "public",\n'
        '      "channels": [\n'
        '        {"name": "🎙️・روم-عـام", "type": "voice"},\n'
        '        {"name": "🎮・الألـعـاب", "type": "voice"}\n'
        "      ]\n"
        "    },\n"
        '    {\n'
        '      "name": "💎・قـسـم الـVIP الـخـاص",\n'
        '      "access": "vip",\n'
        '      "channels": [\n'
        '        {"name": "💎・شـات-الـVIP", "type": "text"},\n'
        '        {"name": "👑・صـوت-الـVIP", "type": "voice"}\n'
        "      ]\n"
        "    },\n"
        '    {\n'
        '      "name": "🔒・قـسـم الإدارة الـخـاص",\n'
        '      "access": "staff",\n'
        '      "channels": [\n'
        '        {"name": "🛡️・شـات-الإدارة", "type": "text", "access": "staff"},\n'
        '        {"name": "🔒・اجـتـمـاع-الإدارة", "type": "voice", "access": "admin"}\n'
        "      ]\n"
        "    }\n"
        "  ]\n"
        "}\n"
        "قواعد صارمة:\n"
        "1) صمّم 7 إلى 9 رتب مميزة بألوان متناسقة وفخمة (owner, admin, mod, vip, booster, member).\n"
        "2) صمّم 5 إلى 7 أقسام مرتّبة، تشمل حتماً: رومات معلومات للقراءة فقط (readonly=true)، رومات عامة (كتابة وصوت)، قسم VIP خاص (access=vip)، وقسم إدارة خاص مخفي عن الأعضاء (access=staff/admin).\n"
        "3) لا تستخدم كلمة الديوانية أبداً.\n"
        "4) أرجع JSON خام فقط بدون أي شرح."
    )
    raw = await _generate_text_fast(prompt)
    plan = _extract_json_obj(raw)
    plan_cats = (plan.get("categories") or []) if plan else []
    if not plan or len(plan_cats) < 2:
        return False, "تعذّر توليد التصميم الجديد بالذكاء الاصطناعي حالياً — لم يتم حذف أي شيء، جرّب مرة ثانية."

    # نحفظ قائمة الرومات والأقسام القديمة لحذفها بأمان بعد نجاح توليد التصميم (مع حماية رومات اللوق إن وُجدت)
    log_ids = {int(v) for v in (load_bot_settings(guild_id=guild.id).get("log_channels") or {}).values() if v}
    log_cat_ids = {ch.category_id for ch in list(guild.text_channels) if ch.id in log_ids and ch.category_id}
    to_delete_chans = [c for c in list(guild.text_channels) + list(guild.voice_channels) if c.id not in log_ids]
    to_delete_cats = [c for c in list(guild.categories) if c.id not in log_cat_ids]
    deleted_chans = 0
    deleted_cats = 0
    deleted_roles = 0
    created_cats = 0
    created_chans = 0
    private_chans = 0
    first_new_vc: discord.VoiceChannel | None = None
    first_new_tc: discord.TextChannel | None = None

    # 1) تنظيف الرتب القديمة أولاً ثم إنشاء الرتب المميزة الجديدة حتى نربطها بصلاحيات الرومات الخاصة!
    if me and me.guild_permissions.manage_roles:
        for old_r in list(guild.roles):
            if old_r.is_default() or old_r.managed or old_r >= me.top_role:
                continue
            try:
                await old_r.delete(reason="تنظيف الرتب القديمة بعد إعادة التصميم بالذكاء")
                deleted_roles += 1
                await asyncio.sleep(0.30)
            except Exception as e:
                print(f"[سيرفر-AI] skip delete role {old_r.name}: {e!r}"[:120])

    created_roles, tier_roles = await _create_server_roles_from_plan(
        guild, plan.get("roles") or [], reason="إعادة تصميم السيرفر بالذكاء الاصطناعي"
    )

    # 2) بناء الأقسام والرومات الجديدة (العامة + الخاصة + القراءة فقط)
    for cat_spec in plan_cats[:9]:
        cname = str(cat_spec.get("name", "")).strip()[:90]
        if not cname:
            continue
        cat_access = str(cat_spec.get("access", "public")).lower().strip()
        cat_ow = _build_channel_overwrites(guild, access=cat_access, readonly=False, tier_roles=tier_roles)
        try:
            cat_obj = await guild.create_category(
                name=cname,
                overwrites=cat_ow or None,
                reason="إعادة تصميم وترتيب السيرفر بالذكاء الاصطناعي",
            )
            created_cats += 1
            await asyncio.sleep(0.35)
        except Exception as e:
            print(f"[سيرفر-AI] create_category err: {e!r}")
            continue
        for ch_spec in (cat_spec.get("channels") or [])[:10]:
            nm = str(ch_spec.get("name", "")).strip()[:90]
            ctype = str(ch_spec.get("type", "text")).lower().strip()
            topic = str(ch_spec.get("topic", "")).strip()[:200]
            ch_access = str(ch_spec.get("access", cat_access)).lower().strip()
            ch_ro = bool(ch_spec.get("readonly", False))
            if not nm:
                continue
            ch_ow = _build_channel_overwrites(guild, access=ch_access, readonly=ch_ro, tier_roles=tier_roles)
            if ch_access in ("admin", "staff", "mod", "vip"):
                private_chans += 1
            try:
                if ctype == "voice":
                    vc_new = await guild.create_voice_channel(
                        name=nm, category=cat_obj, overwrites=ch_ow or None, reason="إعادة تصميم السيرفر بالذكاء"
                    )
                    if first_new_vc is None and ch_access == "public":
                        first_new_vc = vc_new
                else:
                    tc_new = await guild.create_text_channel(
                        name=nm, category=cat_obj, topic=topic or None, overwrites=ch_ow or None, reason="إعادة تصميم السيرفر بالذكاء"
                    )
                    if first_new_tc is None and ch_access == "public":
                        first_new_tc = tc_new
                created_chans += 1
                await asyncio.sleep(0.35)
            except Exception as e:
                print(f"[سيرفر-AI] create_channel {nm} err: {e!r}")

    # 3) نقل البوت والأعضاء الموجودين بالروم الصوتي النشط إلى الروم الصوتي الجديد قبل حذف القديم
    if active_vc is not None and first_new_vc is not None:
        try:
            for m in list(getattr(active_vc, "members", [])):
                try:
                    await m.move_to(first_new_vc, reason="نقل تلقائي للروم الجديد بعد ترتيب السيرفر")
                except Exception:
                    pass
            if guild.voice_client and guild.voice_client.is_connected():
                await guild.voice_client.move_to(first_new_vc)
            await asyncio.sleep(0.5)
        except Exception as e:
            print(f"[سيرفر-AI] move active_vc err: {e!r}")

    # 4) حذف الرومات والأقسام القديمة لتنظيف السيرفر بالكامل
    for old_ch in to_delete_chans:
        try:
            await old_ch.delete(reason="تنظيف الرومات القديمة بعد إعادة التصميم بالذكاء")
            deleted_chans += 1
            await asyncio.sleep(0.30)
        except Exception as e:
            print(f"[سيرفر-AI] skip delete ch {old_ch.name}: {e!r}"[:120])

    for old_cat in to_delete_cats:
        try:
            await old_cat.delete(reason="تنظيف الأقسام القديمة بعد إعادة التصميم بالذكاء")
            deleted_cats += 1
            await asyncio.sleep(0.30)
        except Exception as e:
            print(f"[سيرفر-AI] skip delete cat {old_cat.name}: {e!r}"[:120])

    summary = (
        f"✅ تم تنظيف وإعادة تصميم سيرفر **{guild.name}** بشكل فخم بالكامل!\n"
        f"• المحذوف القديم: **{deleted_chans}** روم، **{deleted_cats}** قسم، و **{deleted_roles}** رتبة\n"
        f"• أقسام جديدة أنيقة: **{created_cats}**\n"
        f"• رومات جديدة: **{created_chans}** (منها **{private_chans}** روم خاص ومقفل 🔒)\n"
        f"• رتب مميزة ملوّنة بصلاحياتها: **{created_roles}**"
    )
    print(f"[سيرفر-AI] clean rebuild done on {guild.name}: del=({deleted_chans},{deleted_cats},{deleted_roles}) new=({created_cats},{created_chans},priv={private_chans},{created_roles})")
    if first_new_tc is not None:
        try:
            emb = discord.Embed(title="✨ تم إعادة تصميم السيرفر بالذكاء الاصطناعي", description=summary, color=discord.Color.green())
            emb.set_footer(text="ALSHKA AI • AI Server Architect")
            await first_new_tc.send(embed=emb)
        except Exception:
            pass
    return True, summary


async def _ai_build_server_theme(guild: discord.Guild, theme: str) -> tuple[bool, str]:
    """بناء هيكلية أقسام ورومات (عامة وخاصة) ورتب مميزة كاملة بالذكاء الاصطناعي حسب الثيم المطلوب."""
    me = guild.me
    if me and not me.guild_permissions.manage_channels:
        return False, "رتبة البوت ما بيها صلاحية إدارة الرومات (Manage Channels) أو Administrator."

    theme_txt = (theme or "سيرفر گيمنگ وسوالف عراقي احترافي").strip()
    prompt = (
        "أنت مصمم سيرفرات دسكورد محترف.\n"
        f"صمّم هيكلية كاملة وفخمة لسيرفر دسكورد بهذا الثيم: ({theme_txt}) مع رومات خاصة للإدارة والـVIP ورتب مميزة.\n"
        "أرجع JSON خام صالح فقط بهذا الشكل:\n"
        "{\n"
        '  "roles": [{"name": "👑 الإدارة", "color": "#F1C40F", "tier": "admin"}, {"name": "🛡️ مشرف", "color": "#3498DB", "tier": "mod"}, {"name": "💎 VIP", "color": "#9B59B6", "tier": "vip"}, {"name": "🎮 لاعب", "color": "#1ABC9C", "tier": "member"}],\n'
        '  "categories": [\n'
        '    {"name": "✦・الترحيب والمعلومات", "access": "public", "channels": [{"name": "📜・القوانين", "type": "text", "readonly": true}, {"name": "📢・الاعلانات", "type": "text", "readonly": true}]},\n'
        '    {"name": "✦・الرومات الصوتية", "access": "public", "channels": [{"name": "🎙️ روم عام", "type": "voice"}, {"name": "🎮 روم الألعاب", "type": "voice"}]},\n'
        '    {"name": "💎・قسم VIP الخاص", "access": "vip", "channels": [{"name": "💎・شات-VIP", "type": "text"}, {"name": "👑・صوت-VIP", "type": "voice"}]},\n'
        '    {"name": "🔒・قسم الإدارة", "access": "staff", "channels": [{"name": "🛡️・الإدارة", "type": "text"}, {"name": "🔒・اجتماع-الإدارة", "type": "voice", "access": "admin"}]}\n'
        "  ]\n"
        "}\n"
        "القواعد: صمّم 5 إلى 6 أقسام (منها أقسام خاصة للـVIP والإدارة) و 6 إلى 8 رتب مميزة بألوان متناسقة. لا تستخدم كلمة الديوانية. أرجع JSON فقط."
    )
    raw = await _generate_text_fast(prompt)
    plan = _extract_json_obj(raw)
    if not plan:
        return False, "تعذّر تصميم السيرفر بالذكاء الاصطناعي حالياً — جرّب مرة ثانية."

    created_roles, tier_roles = await _create_server_roles_from_plan(
        guild, plan.get("roles") or [], reason=f"بناء ثيم: {theme_txt[:60]}"
    )
    created_cats = 0
    created_chans = 0
    private_chans = 0
    existing_cats = {_norm_ar(c.name): c for c in guild.categories}

    for cat_spec in (plan.get("categories") or [])[:9]:
        cname = str(cat_spec.get("name", "")).strip()[:90]
        if not cname:
            continue
        cat_access = str(cat_spec.get("access", "public")).lower().strip()
        cat_ow = _build_channel_overwrites(guild, access=cat_access, readonly=False, tier_roles=tier_roles)
        cat_obj = existing_cats.get(_norm_ar(cname))
        if cat_obj is None:
            try:
                cat_obj = await guild.create_category(name=cname, overwrites=cat_ow or None, reason=f"بناء ثيم: {theme_txt[:60]}")
                existing_cats[_norm_ar(cname)] = cat_obj
                created_cats += 1
                await asyncio.sleep(0.35)
            except Exception as e:
                print(f"[سيرفر-AI] build cat err: {e!r}")
                continue
        for ch_spec in (cat_spec.get("channels") or [])[:8]:
            nm = str(ch_spec.get("name", "")).strip()[:90]
            ctype = str(ch_spec.get("type", "text")).lower().strip()
            ch_access = str(ch_spec.get("access", cat_access)).lower().strip()
            ch_ro = bool(ch_spec.get("readonly", False))
            if not nm:
                continue
            ch_ow = _build_channel_overwrites(guild, access=ch_access, readonly=ch_ro, tier_roles=tier_roles)
            if ch_access in ("admin", "staff", "mod", "vip"):
                private_chans += 1
            try:
                if ctype == "voice":
                    await guild.create_voice_channel(name=nm, category=cat_obj, overwrites=ch_ow or None, reason=f"بناء ثيم: {theme_txt[:60]}")
                else:
                    await guild.create_text_channel(name=nm, category=cat_obj, overwrites=ch_ow or None, reason=f"بناء ثيم: {theme_txt[:60]}")
                created_chans += 1
                await asyncio.sleep(0.35)
            except Exception as e:
                print(f"[سيرفر-AI] build ch {nm} err: {e!r}")

    summary = (
        f"✅ تم بناء وتصميم ثيم **{theme_txt[:60]}** بنجاح!\n"
        f"• الأقسام المُنشأة: **{created_cats}**\n"
        f"• الرومات المُنشأة: **{created_chans}** (منها **{private_chans}** روم خاص 🔒)\n"
        f"• الرتب المميزة الملوّنة: **{created_roles}**"
    )
    print(f"[سيرفر-AI] build_theme done on {guild.name}: cats={created_cats} ch={created_chans} priv={private_chans} roles={created_roles}")
    return True, summary


def _build_server_snapshot(guild: discord.Guild) -> dict:
    """بناء خريطة كاملة ومباشرة لكل تفاصيل السيرفر (أقسام، رومات، رتب، أعضاء بالصوت)."""
    cats = []
    for c in guild.categories[:25]:
        c_chans = []
        for ch in c.channels[:25]:
            entry = {
                "id": ch.id,
                "name": ch.name,
                "type": "voice" if isinstance(ch, discord.VoiceChannel) else "text",
            }
            if isinstance(ch, discord.VoiceChannel):
                entry["members"] = [m.display_name for m in ch.members if not m.bot]
            c_chans.append(entry)
        cats.append({"id": c.id, "name": c.name, "channels": c_chans})
    loose = [
        {"id": ch.id, "name": ch.name, "type": "voice" if isinstance(ch, discord.VoiceChannel) else "text"}
        for ch in list(guild.text_channels) + list(guild.voice_channels)
        if ch.category is None
    ][:20]
    roles = [
        {"id": r.id, "name": r.name, "color": str(r.color), "admin": r.permissions.administrator}
        for r in reversed(guild.roles)
        if not r.is_default()
    ][:30]
    return {
        "server_name": guild.name,
        "member_count": guild.member_count,
        "boost_level": guild.premium_tier,
        "categories": cats,
        "uncategorized_channels": loose,
        "roles": roles,
    }


async def _ai_smart_edit_server(guild: discord.Guild, instruction: str, active_vc: discord.VoiceChannel | None = None) -> tuple[bool, str]:
    """تنفيذ أي طلب مخصص لترتيب أو تعديل السيرفر بالذكاء الاصطناعي بعد قراءة كامل بنية السيرفر."""
    me = guild.me
    if me and not me.guild_permissions.manage_channels:
        return False, "رتبة البوت ما بيها صلاحية Manage Channels أو Administrator."
    snap = _build_server_snapshot(guild)
    prompt = (
        "أنت مدير ومهندس سيرفر دسكورد ذكي جداً.\n"
        f"خريطة السيرفر الحالية بالكامل:\n{json.dumps(snap, ensure_ascii=False)}\n\n"
        f"طلب المطور/الأدمن: «{instruction}»\n\n"
        "حوّل هذا الطلب إلى قائمة عمليات دقيقة لتنفيذها على السيرفر. أرجع JSON خام فقط بهذا الشكل:\n"
        "{\n"
        '  "ops": [\n'
        '    {"op": "rename_server", "new_name": "..."},\n'
        '    {"op": "create_category", "name": "✦・اسم القسم"},\n'
        '    {"op": "create_text", "name": "💬・اسم-الروم", "category": "✦・اسم القسم", "private": false, "topic": "..."},\n'
        '    {"op": "create_voice", "name": "🎙️・اسم-الروم", "category": "✦・اسم القسم", "private": false},\n'
        '    {"op": "rename_channel", "id": 123, "new_name": "..."},\n'
        '    {"op": "move_channel", "id": 123, "category": "✦・اسم القسم"},\n'
        '    {"op": "delete_channel", "id": 123},\n'
        '    {"op": "create_role", "name": "👑 اسم الرتبة", "color": "#F1C40F"},\n'
        '    {"op": "rename_role", "id": 456, "new_name": "...", "color": "#3498DB"},\n'
        '    {"op": "delete_role", "id": 456}\n'
        "  ]\n"
        "}\n"
        "قواعد: نفّذ فقط ما طلبه المستخدم بدقة (لا تحذف شيئاً لم يطلب حذفه). استخدم id الحقيقي من الخريطة أعلاه عند تعديل أو حذف عنصر موجود. أرجع JSON فقط."
    )
    raw = await _generate_text_fast(prompt)
    plan = _extract_json_obj(raw)
    ops = (plan.get("ops") or []) if plan else []
    if not ops:
        return False, "ما گدرت أحوّل الطلب لعمليات واضحة على السيرفر — وضّح الطلب أكثر وجرّب مرة ثانية."

    ch_map = {c.id: c for c in list(guild.categories) + list(guild.text_channels) + list(guild.voice_channels)}
    role_map = {r.id: r for r in guild.roles}
    cat_by_name = {_norm_ar(c.name): c for c in guild.categories}
    done_count = 0
    failed_count = 0

    def _find_cat(cname: str | None):
        if not cname:
            return None
        cn = _norm_ar(cname)
        if cn in cat_by_name:
            return cat_by_name[cn]
        for k, v in cat_by_name.items():
            if cn in k or k in cn:
                return v
        return None

    for item in ops[:35]:
        op = str(item.get("op", "")).lower().strip()
        try:
            if op == "rename_server" and item.get("new_name"):
                await guild.edit(name=str(item["new_name"]).strip()[:100], reason="تعديل ذكي بالذكاء الاصطناعي")
                done_count += 1
            elif op == "create_category" and item.get("name"):
                nm = str(item["name"]).strip()[:90]
                c = await guild.create_category(name=nm, reason="تعديل ذكي بالذكاء الاصطناعي")
                cat_by_name[_norm_ar(nm)] = c
                ch_map[c.id] = c
                done_count += 1
            elif op in ("create_text", "create_voice") and item.get("name"):
                nm = str(item["name"]).strip()[:90]
                cat = _find_cat(item.get("category"))
                overwrites = None
                if item.get("private"):
                    overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False)}
                    if me:
                        overwrites[me] = discord.PermissionOverwrite(view_channel=True, connect=True, send_messages=True)
                if op == "create_voice":
                    c = await guild.create_voice_channel(name=nm, category=cat, overwrites=overwrites or {}, reason="تعديل ذكي")
                else:
                    c = await guild.create_text_channel(name=nm, category=cat, topic=str(item.get("topic") or "")[:200] or None, overwrites=overwrites or {}, reason="تعديل ذكي")
                ch_map[c.id] = c
                done_count += 1
            elif op == "rename_channel" and item.get("id") and item.get("new_name"):
                target = ch_map.get(int(item["id"]))
                if target:
                    await target.edit(name=str(item["new_name"]).strip()[:90], reason="تعديل ذكي")
                    if isinstance(target, discord.CategoryChannel):
                        cat_by_name[_norm_ar(target.name)] = target
                    done_count += 1
            elif op == "move_channel" and item.get("id") and item.get("category"):
                target = ch_map.get(int(item["id"]))
                cat = _find_cat(item.get("category"))
                if target and cat and not isinstance(target, discord.CategoryChannel):
                    await target.edit(category=cat, reason="تعديل ذكي")
                    done_count += 1
            elif op == "delete_channel" and item.get("id"):
                target = ch_map.get(int(item["id"]))
                if target and (active_vc is None or target.id != active_vc.id):
                    await target.delete(reason="تعديل ذكي")
                    done_count += 1
            elif op == "create_role" and item.get("name") and me and me.guild_permissions.manage_roles:
                r = await guild.create_role(
                    name=str(item["name"]).strip()[:80],
                    color=_parse_hex_color(item.get("color")),
                    hoist=True,
                    reason="تعديل ذكي",
                )
                role_map[r.id] = r
                done_count += 1
            elif op == "rename_role" and item.get("id") and me and me.guild_permissions.manage_roles:
                r = role_map.get(int(item["id"]))
                if r and not r.is_default() and not r.managed and r < me.top_role:
                    kw = {}
                    if item.get("new_name"):
                        kw["name"] = str(item["new_name"]).strip()[:80]
                    if item.get("color"):
                        kw["color"] = _parse_hex_color(item.get("color"))
                    if kw:
                        await r.edit(**kw, reason="تعديل ذكي")
                        done_count += 1
            elif op == "delete_role" and item.get("id") and me and me.guild_permissions.manage_roles:
                r = role_map.get(int(item["id"]))
                if r and not r.is_default() and not r.managed and r < me.top_role:
                    await r.delete(reason="تعديل ذكي")
                    done_count += 1
            await asyncio.sleep(0.32)
        except Exception as e:
            failed_count += 1
            print(f"[سيرفر-AI] op {op} err: {e!r}"[:140])

    summary = f"✅ تم تنفيذ **{done_count}** عملية ذكية على سيرفر **{guild.name}**" + (f" (تخطّيت {failed_count} لعدم الصلاحية)" if failed_count else "")
    print(f"[سيرفر-AI] smart_edit done={done_count} failed={failed_count} | req={instruction[:60]}")
    return done_count > 0, summary


LOG_TYPES = {
    "messages": ("🗑️・لوق-الرسائل", "سجل الرسائل المحذوفة والمعدّلة والمسح الجماعي"),
    "voice": ("🔊・لوق-الصوت", "سجل دخول وخروج وانتقال وكتم وبث الرومات الصوتية"),
    "moderation": ("🚪・لوق-الطرد-والباند", "سجل الطرد، الحظر، التايم آوت، الألقاب، ودخول وخروج الأعضاء"),
    "channels": ("📁・لوق-الرومات", "سجل إنشاء وحذف وتعديل الرومات والأقسام والثريدات"),
    "roles": ("🎭・لوق-الرتب", "سجل إنشاء وحذف وتعديل وإعطاء/سحب الرتب"),
    "server": ("⚙️・لوق-السيرفر", "سجل إعدادات السيرفر، روابط الدعوة، الإيموجي، وأوامر البوت"),
}


async def _get_audit_actor(guild: discord.Guild, action: discord.AuditLogAction, target_id: int | None = None) -> str | None:
    """جلب اسم المشرف الذي نفّذ الإجراء من سجل التدقيق (Audit Log) بأمان."""
    try:
        async for entry in guild.audit_logs(limit=4, action=action):
            if target_id is None or getattr(entry.target, "id", None) == target_id:
                if entry.user:
                    return f"{entry.user.mention} (`{entry.user.display_name}`)"
    except Exception:
        pass
    return None


async def _send_server_log(guild: discord.Guild | None, log_type: str, title: str, description: str, color: discord.Color, fields: list[tuple[str, str, bool]] | None = None):
    """إرسال سجل مرتب لقناة اللوق المخصصة لهذا النوع في هذا السيرفر."""
    if guild is None:
        return
    cfg = load_bot_settings(guild_id=guild.id)
    log_map = cfg.get("log_channels") or {}
    ch_id = log_map.get(log_type)
    if not ch_id:
        return
    ch = guild.get_channel(int(ch_id))
    if ch is None or not hasattr(ch, "send"):
        return
    emb = discord.Embed(
        title=title,
        description=description,
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    for fname, fval, finline in (fields or []):
        if fval:
            emb.add_field(name=fname, value=str(fval)[:1000], inline=finline)
    emb.set_footer(text=f"ALSHKA AI • Logs ({log_type})")
    try:
        await ch.send(embed=emb)
    except Exception as e:
        print(f"[لوق] send err ({log_type}):", repr(e)[:120])


async def _setup_server_logs_channels(guild: discord.Guild) -> tuple[bool, str]:
    """إنشاء قسم خاص ومخفي للأدمن يحتوي على 5 قنوات لوق منفصلة وحفظها دائماً بـ /data."""
    me = guild.me
    if me and not me.guild_permissions.manage_channels:
        return False, "رتبة البوت ما بيها صلاحية Manage Channels أو Administrator."
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False, send_messages=False),
    }
    if me:
        overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)
    for r in guild.roles:
        if r.permissions.administrator:
            overwrites[r] = discord.PermissionOverwrite(view_channel=True, send_messages=False)

    cat_name = "✦・سـجـلات السـيـرفـر (Logs)"
    cat = next((c for c in guild.categories if "logs" in c.name.lower() or "سجلات" in _norm_ar(c.name)), None)
    if cat is None:
        try:
            cat = await guild.create_category(name=cat_name, overwrites=overwrites, reason="إعداد قنوات السجلات التلقائية")
            await asyncio.sleep(0.35)
        except Exception as e:
            return False, f"فشل إنشاء قسم السجلات: {e}"

    cfg = load_bot_settings(guild_id=guild.id)
    log_map = dict(cfg.get("log_channels") or {})
    lines = []
    for lkey, (ch_name, ch_topic) in LOG_TYPES.items():
        existing_id = log_map.get(lkey)
        ch = guild.get_channel(int(existing_id)) if existing_id else None
        if ch is None:
            try:
                ch = await guild.create_text_channel(
                    name=ch_name,
                    category=cat,
                    topic=ch_topic,
                    overwrites=overwrites,
                    reason="إعداد قناة لوق مخصصة",
                )
                await asyncio.sleep(0.35)
            except Exception as e:
                lines.append(f"❌ `{lkey}`: تعذّر الإنشاء ({e})")
                continue
        log_map[lkey] = ch.id
        lines.append(f"• **{ch_topic}**: {ch.mention}")

    save_bot_settings({"log_channels": log_map}, guild_id=guild.id)
    return True, "✅ تم إنشاء وربط كل قنوات اللوق الخاصة بالإدارة وحفظها في `/data`:\n" + "\n".join(lines)


async def _ai_restyle_only_server(guild: discord.Guild, theme: str = "") -> tuple[bool, str]:
    """تزيين وتجميل أسماء كل الأقسام والرومات والرتب الموجودة حالياً فقط — بدون حذف أي شيء وبدون إضافة أي روم أو رتبة."""
    me = guild.me
    if me and not me.guild_permissions.manage_channels:
        return False, "رتبة البوت ما بيها صلاحية Manage Channels أو Administrator."

    snap = _build_server_snapshot(guild)
    theme_txt = theme.strip() or "تزيين فخم وأنيق وموحّد بإيموجي مرتّب"
    prompt = (
        "أنت مصمم سيرفرات دسكورد محترف.\n"
        f"خريطة السيرفر الحالية:\n{json.dumps(snap, ensure_ascii=False)}\n\n"
        f"الأسلوب المطلوب للتزيين: ({theme_txt}).\n"
        "المطلوب: جمّل وزخرف أسماء الأقسام والرومات والرتب الموجودة حالياً فقط بنفس معناها وأغراضها (ممنوع الحذف وممنوع الإضافة!).\n"
        "أرجع JSON خام فقط بهذا الشكل:\n"
        "{\n"
        '  "channels": [{"id": 123, "new_name": "✦・الاسم-المزيّن"}],\n'
        '  "roles": [{"id": 456, "new_name": "👑 الاسم المزيّن", "color": "#F1C40F"}]\n'
        "}\n"
        "قواعد: استخدم نفس id الحقيقي لكل قسم/روم/رتبة من الخريطة أعلاه، وحّد شكل الزخرفة والإيموجي، لا تستخدم كلمة الديوانية، أرجع JSON فقط."
    )
    raw = await _generate_text_fast(prompt)
    plan = _extract_json_obj(raw)
    if not plan:
        return False, "تعذّر توليد التزيين حالياً — لم يتغيّر أي شيء، جرّب مرة ثانية."

    ch_map = {c.id: c for c in list(guild.categories) + list(guild.text_channels) + list(guild.voice_channels)}
    role_map = {r.id: r for r in guild.roles}
    styled_ch = 0
    styled_roles = 0

    for item in (plan.get("channels") or [])[:80]:
        try:
            cid = int(item.get("id"))
            new_nm = str(item.get("new_name", "")).strip()[:90]
            target = ch_map.get(cid)
            if target and new_nm and target.name != new_nm:
                await target.edit(name=new_nm, reason="تزيين شكل السيرفر فقط بدون حذف أو إضافة")
                styled_ch += 1
                await asyncio.sleep(0.32)
        except Exception as e:
            print(f"[سيرفر-AI] restyle ch err: {e!r}"[:120])

    if me and me.guild_permissions.manage_roles:
        for item in (plan.get("roles") or [])[:30]:
            try:
                rid = int(item.get("id"))
                r = role_map.get(rid)
                if not r or r.is_default() or r.managed or r >= me.top_role:
                    continue
                kw = {}
                new_nm = str(item.get("new_name", "")).strip()[:80]
                if new_nm and r.name != new_nm:
                    kw["name"] = new_nm
                if item.get("color"):
                    kw["color"] = _parse_hex_color(item.get("color"))
                if kw:
                    await r.edit(**kw, reason="تزيين رتب السيرفر فقط بدون حذف أو إضافة")
                    styled_roles += 1
                    await asyncio.sleep(0.32)
            except Exception as e:
                print(f"[سيرفر-AI] restyle role err: {e!r}"[:120])

    summary = (
        f"✨ تم تجميل وتزيين شكل سيرفر **{guild.name}** فقط بدون حذف أو إضافة أي روم!\n"
        f"• أقسام ورومات تم تزيينها: **{styled_ch}**\n"
        f"• رتب تم تزيينها وتلوينها: **{styled_roles}**"
    )
    print(f"[سيرفر-AI] restyle_only done on {guild.name}: ch={styled_ch} roles={styled_roles}")
    return True, summary


async def _ai_unified_server_command(guild: discord.Guild, request: str, active_vc: discord.VoiceChannel | None = None) -> tuple[bool, str]:
    """العقل الموحّد للسيرفر: يفهم أي طلب بالعربي/العراقي بالذكاء الاصطناعي وينفّذ الترتيب/التعديل/التزيين/اللوقات بأمر واحد."""
    req = (request or "").strip() or "رتب السيرفر بالكامل بشكل أنيق وسوي لوقات لكل شي"
    classifier_prompt = (
        "أنت منسّق ذكي لأوامر إدارة سيرفر دسكورد.\n"
        f"طلب المستخدم: «{req}»\n"
        "حلّل الطلب وحدّد ماذا يريد المستخدم بالضبط. أرجع JSON خام فقط بهذا الشكل:\n"
        '{"mode": "restyle_only | rebuild_clean | build_theme | smart_edit | logs_only", "setup_logs": false, "theme": "وصف مختصر"}\n'
        "القواعد:\n"
        "- restyle_only: إذا طلب تزيين/تعديل شكل وأسماء السيرفر الحالي فقط بدون حذف وبدون إضافة رومات جديدة.\n"
        "- rebuild_clean: إذا طلب مسح القديم وإعادة تصميم/بناء كامل السيرفر من جديد.\n"
        "- build_theme: إذا طلب إضافة أقسام ورومات لثيم جديد بدون مسح القديم.\n"
        "- logs_only: إذا طلب فقط إنشاء قنوات اللوق/السجلات بدون تعديل باقي السيرفر.\n"
        "- smart_edit: إذا طلب تعديل محدد فقط (مثل: سوي روم، غيّر اسم روم معيّن، قسم خاص للإدارة...).\n"
        "- setup_logs: اجعلها true فقط إذا ذكر اللوق/السجلات/المراقبة/كل شي أو عند rebuild_clean (ولا تجعلها true مع restyle_only أبداً إلا إذا طلب لوق صراحةً).\n"
        "أرجع JSON فقط."
    )
    raw = await _generate_text_fast(classifier_prompt)
    intent = _extract_json_obj(raw) or {}
    mode = str(intent.get("mode", "smart_edit")).lower().strip()
    setup_logs = bool(intent.get("setup_logs", False))
    theme = str(intent.get("theme", req)).strip() or req
    print(f"[سيرفر-AI-موحد] mode={mode} setup_logs={setup_logs} | req={req[:70]}")

    parts: list[str] = []
    any_ok = False

    if mode == "restyle_only":
        ok, msg = await _ai_restyle_only_server(guild, theme=theme)
        any_ok = any_ok or ok
        parts.append(msg)
        if setup_logs:
            ok_l, msg_l = await _setup_server_logs_channels(guild)
            any_ok = any_ok or ok_l
            parts.append(msg_l)
    elif mode == "rebuild_clean":
        ok, msg = await _ai_organize_server(guild, theme=theme, active_vc=active_vc)
        any_ok = any_ok or ok
        parts.append(msg)
        if setup_logs:
            ok_l, msg_l = await _setup_server_logs_channels(guild)
            any_ok = any_ok or ok_l
            parts.append(msg_l)
    elif mode == "build_theme":
        ok, msg = await _ai_build_server_theme(guild, theme=theme)
        any_ok = any_ok or ok
        parts.append(msg)
        if setup_logs:
            ok_l, msg_l = await _setup_server_logs_channels(guild)
            any_ok = any_ok or ok_l
            parts.append(msg_l)
    elif mode == "logs_only":
        ok_l, msg_l = await _setup_server_logs_channels(guild)
        any_ok = ok_l
        parts.append(msg_l)
    else:
        ok, msg = await _ai_smart_edit_server(guild, req, active_vc=active_vc)
        any_ok = any_ok or ok
        parts.append(msg)
        if setup_logs:
            ok_l, msg_l = await _setup_server_logs_channels(guild)
            any_ok = any_ok or ok_l
            parts.append(msg_l)

    return any_ok, "\n\n".join(parts)

BOT_TOOLS = types.Tool(
    function_declarations=[
        types.FunctionDeclaration(
            name="leave_voice_channel",
            description=(
                "مغادرة الروم الصوتي. استدعِ هذه الأداة عندما يطلب منك المستخدم الخروج أو المغادرة "
                "من الروم الصوتي (مثل: غادر، اطلع، اطلع من الروم، اخرج، روح، باي، مع السلامة)."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="get_room_info",
            description=(
                "جلب معلومات الروم الصوتي الحالي: اسم السيرفر، اسم الروم الصوتي، "
                "قائمة أسماء الأشخاص الصاعدين بالروم حالياً، المشاركين بالمحادثة، واسم آخر شخص يتكلم."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="close_conversation",
            description=(
                "إنهاء المحادثة الحالية فوراً والرجوع لوضع الانتظار الصامت "
                "(عندما يقول المستخدم: اسكت، خلص، كافي، شكراً خلصت)."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="move_to_channel",
            description=(
                "نقل شخص أو البوت إلى روم صوتي آخر بنفس السيرفر. "
                "استخدم target='caller' إذا طلب المتحدث نقل نفسه (انقلني، انقليني، اسحبني، وديني لروم...)، "
                "و target='both' إذا طلب نقل نفسه والـبوت سوية (انقلني وياك، تعال وياي)، "
                "و target='member' لنقل عضو آخر بالاسم، "
                "و target='bot' لنقل البوت وحده (روح لروم، انتقل لروم)."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "channel_name": types.Schema(type=types.Type.STRING, description="اسم الروم الصوتي المطلوب الانتقال إليه"),
                    "target": types.Schema(
                        type=types.Type.STRING,
                        description="من يُنقل: caller (المتحدث نفسه)، bot (البوت)، both (الاثنين)، أو member (شخص آخر)",
                    ),
                    "member_name": types.Schema(type=types.Type.STRING, description="اسم الشخص المطلوب نقله (فقط عندما target='member')"),
                },
                required=["channel_name", "target"],
            ),
        ),
        types.FunctionDeclaration(
            name="send_chat_message",
            description="إرسال رسالة نصية في شات الروم (مثل: رابط، كود، ملخص، معلومة مكتوبة).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "message": types.Schema(type=types.Type.STRING, description="نص الرسالة التي ستُكتب بالشات"),
                },
                required=["message"],
            ),
        ),
        types.FunctionDeclaration(
            name="remember_user",
            description=(
                "حفظ معلومة دائمة عن الشخص بالذاكرة الدائمة فوراً (مثل: اسمه الحقيقي جبار الشمري، لقبه، عمره، محافظته، لعبته أو أغانيه المفضلة). "
                "يجب استدعاء هذه الأداة فوراً كلما طلب المستخدم حفظ اسمه أو أي معلومة عنه."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "note": types.Schema(type=types.Type.STRING, description="المعلومة المطلوب حفظها بوضوح (مثال: اسمه الحقيقي جبار الشمري)"),
                    "user_name": types.Schema(type=types.Type.STRING, description="اسم الشخص بدسكورد (اختياري، يُحدد تلقائياً للمتحدث الحالي)"),
                },
                required=["note"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_memories",
            description="استرجاع كل المعلومات المحفوظة عن الأشخاص في هذا السيرفر وذاكرة المتحدث الدائمة عبر كل السيرفرات.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="forget_memory",
            description="حذف معلومة محفوظة أو مسح ذاكرة شخص معين عندما يطلب المستخدم نسيان معلومة.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "user_name": types.Schema(type=types.Type.STRING, description="اسم الشخص المطلوب حذف معلومته"),
                    "keyword": types.Schema(type=types.Type.STRING, description="كلمة من المعلومة المطلوب حذفها، أو اتركه فارغاً لمسح كل ذاكرته"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="set_timer",
            description="ضبط مؤقت أو منبّه صوتي يرن ويتكلم بالروم بعد عدد معين من الثواني.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "seconds": types.Schema(type=types.Type.INTEGER, description="المدة بالثواني (مثلاً 60 لدقيقة، 300 لـ 5 دقائق)"),
                    "label": types.Schema(type=types.Type.STRING, description="عنوان أو سبب التنبيه"),
                },
                required=["seconds"],
            ),
        ),
        types.FunctionDeclaration(
            name="change_bot_settings",
            description=(
                "تغيير وحفظ إعدادات البوت بالكامل بشكل دائم: الصوت (مثل: بنت، نسائي، رجالي، Charon، Puck، Kore، Fenrir، Aoede، Zephyr، Leda، Orus)، "
                "اللهجة/الأسلوب (عراقي، خليجي، فصحى، إنجليزي، مرح، جدي)، مدة السكوت بالثواني، نغمات التنبيه، وضع النداء (علشكا)، وحماية المغادرة."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "voice": types.Schema(type=types.Type.STRING, description="الصوت المطلوب (مثلاً: بنت، رجالي، Kore، Charon...)"),
                    "style": types.Schema(type=types.Type.STRING, description="اللهجة أو الأسلوب (عراقي، خليجي، فصحى، إنجليزي، مرح، جدي)"),
                    "convo_timeout": types.Schema(type=types.Type.INTEGER, description="مدة السكوت بالثواني قبل إغلاق المحادثة (5 إلى 120)"),
                    "beeps_enabled": types.Schema(type=types.Type.BOOLEAN, description="تفعيل أو إيقاف نغمة التنبيه"),
                    "wake_mode": types.Schema(type=types.Type.BOOLEAN, description="true لنظام النداء (علشكا فقط)، false للرد على كل الكلام"),
                    "admin_only_leave": types.Schema(type=types.Type.BOOLEAN, description="تفعيل أو إيقاف حماية المغادرة للمشرفين فقط"),
                    "welcome_enabled": types.Schema(type=types.Type.BOOLEAN, description="تفعيل أو إيقاف الترحيب التلقائي بالأشخاص الصاعدين للروم"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="play_youtube",
            description=(
                "بحث وتشغيل أغنية أو فيديو بالروم الصوتي أو إضافتها لقائمة الانتظار. "
                "استخدم add_to_queue=true إذا طلب المستخدم إضافة الأغنية للقائمة أو تشغيلها بعد الحالية."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "query": types.Schema(type=types.Type.STRING, description="اسم الأغنية، الفنان، أو عنوان الفيديو المطلوب تشغيله"),
                    "add_to_queue": types.Schema(type=types.Type.BOOLEAN, description="true لإضافتها لقائمة الانتظار بعد الحالية، false للتشغيل فوراً"),
                },
                required=["query"],
            ),
        ),
        types.FunctionDeclaration(
            name="stop_youtube",
            description=(
                "إيقاف الأغنية المشغّلة حالياً بالروم الصوتي وتفريغ قائمة الانتظار بشكل كامل "
                "(عندما يطلب المستخدم إيقاف أو إطفاء أو تسكيت الأغاني)."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="control_music",
            description=(
                "التحكم الكامل بصوت وتشغيل الأغاني وقائمة الانتظار والراديو التلقائي: "
                "إيقاف مؤقت (pause)، استئناف (resume)، تخطي للأغنية التالية (skip)، "
                "تشغيل/إيقاف/تبديل التكرار (loop_on / loop_off / toggle_loop)، "
                "تشغيل/إيقاف/تبديل الراديو التلقائي الذكي (autoplay_on / autoplay_off / toggle_autoplay)، "
                "عرض القائمة (show_queue)، مسح القائمة (clear_queue)، "
                "رفع الصوت (volume_up)، خفض الصوت (volume_down)، أو ضبط الصوت (set_volume من 10 إلى 150)."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(
                        type=types.Type.STRING,
                        description="الإجراء: pause أو resume أو skip أو loop_on أو loop_off أو toggle_loop أو autoplay_on أو autoplay_off أو toggle_autoplay أو show_queue أو clear_queue أو volume_up أو volume_down أو set_volume",
                    ),
                    "volume_percent": types.Schema(
                        type=types.Type.INTEGER,
                        description="نسبة الصوت من 10 إلى 150 (مطلوبة فقط مع set_volume)",
                    ),
                },
                required=["action"],
            ),
        ),
        types.FunctionDeclaration(
            name="set_translator",
            description=(
                "تشغيل أو إيقاف وضع المترجم الفوري الصوتي بالروم. "
                "استدعِ هذه الأداة عندما يطلب المستخدم ترجمة كلامه الفوري إلى لغة أخرى (مثل الإنجليزية، التركية، الفرنسية، العربية) أو إيقاف المترجم."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "enabled": types.Schema(type=types.Type.BOOLEAN, description="true لتشغيل المترجم الفوري، false لإيقافه"),
                    "target_language": types.Schema(type=types.Type.STRING, description="اللغة المطلوب الترجمة إليها (مثل: إنجليزي، تركي، فرنسي، عربي)"),
                },
                required=["enabled"],
            ),
        ),
        types.FunctionDeclaration(
            name="moderate_member",
            description=(
                "إدارة أعضاء الروم الصوتي بالصوت (للمطور والمشرفين فقط): "
                "كتم شخص (mute)، فك الكتم عن شخص (unmute)، أو طرد/فصل شخص من الروم الصوتي (disconnect)."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(type=types.Type.STRING, description="mute للكتم، unmute لفك الكتم، disconnect للطرد من الروم الصوتي"),
                    "member_name": types.Schema(type=types.Type.STRING, description="اسم الشخص المطلوب تطبيق الإجراء عليه بالروم"),
                },
                required=["action", "member_name"],
            ),
        ),
        types.FunctionDeclaration(
            name="generate_image",
            description=(
                "إنشاء ورسم صورة احترافية عالية الدقة بالذكاء الاصطناعي بأفضل نموذج وعرضها مباشرة بالروم. "
                "استدعِ هذه الأداة عندما يطلب المستخدم رسم أو إنشاء أو تصميم صورة أو لوجو أو خلفية."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "prompt": types.Schema(type=types.Type.STRING, description="وصف تفصيلي للصورة المطلوب إنشاؤها"),
                    "aspect_ratio": types.Schema(type=types.Type.STRING, description="أبعاد الصورة اختياري: 1:1 أو 16:9 أو 9:16"),
                },
                required=["prompt"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_server_overview",
            description=(
                "جلب كل تفاصيل السيرفر الحالية بالكامل: اسم السيرفر، عدد الأعضاء، كل الأقسام، كل الرومات الكتابية والصوتية ومنو صاعد بيها، وكل الرتب. "
                "استدعِ هذه الأداة عندما يسأل المستخدم عن السيرفر أو روماته أو رتبه أو قبل التعديل المخصص."
            ),
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
        ),
        types.FunctionDeclaration(
            name="manage_server",
            description=(
                "أمر واحد شامل بالذكاء الاصطناعي لترتيب وتعديل وبناء السيرفر وإعداد كل قنوات اللوق (للمطور والأدمن فقط). "
                "استخدم action='auto' مع وضع طلب المستخدم الكامل في theme لأي طلب يخص السيرفر (إعادة تصميم، حذف قديم، ترتيب، تعديل محدد، أو إنشاء قنوات لوق)، "
                "أو action='give_role' / 'remove_role' لإعطاء أو سحب رتبة من شخص."
            ),
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(
                        type=types.Type.STRING,
                        description="auto (الأفضل لكل طلبات السيرفر واللوقات بالذكاء) أو give_role أو remove_role",
                    ),
                    "theme": types.Schema(type=types.Type.STRING, description="الطلب الكامل بالعربي أو العراقي (مثال: رتب السيرفر كامل وامسح القديم وسوي لوقات لكل شي)"),
                    "name": types.Schema(type=types.Type.STRING, description="اسم العضو عند give_role أو remove_role"),
                    "role_name": types.Schema(type=types.Type.STRING, description="اسم الرتبة عند give_role أو remove_role"),
                },
                required=["action"],
            ),
        ),
    ],
)


def build_live_config(
    room_context: str = "",
    voice_name: str = VOICE,
    style_key: str = "عراقي",
    use_search: bool = True,
    wake_mode: bool = True,
    wake_word: str = "علشكا",
    translator_lang: str = "",
) -> types.LiveConnectConfig:
    sys_text = build_system_prompt(
        style_key,
        wake_mode=wake_mode,
        wake_word=wake_word,
        translator_lang=translator_lang,
    ) + ("\n" + room_context if room_context else "")
    tools = [BOT_TOOLS]
    if use_search:
        tools.append(types.Tool(google_search=types.GoogleSearch()))
    cfg_kwargs = dict(
        response_modalities=["AUDIO"],
        system_instruction=sys_text,
        tools=tools,
        speech_config=types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
            )
        ),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
        context_window_compression=types.ContextWindowCompressionConfig(
            sliding_window=types.SlidingWindow()
        ),
    )
    # توازن مثالي بين سرعة الاستجابة وعدم قطع جملة المستخدم أثناء التفكير
    try:
        cfg_kwargs["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                end_of_speech_sensitivity=types.EndSensitivity.END_SENSITIVITY_HIGH,
                silence_duration_ms=550,
            )
        )
    except Exception:
        pass
    return types.LiveConnectConfig(**cfg_kwargs)

FRAME_BYTES = 3840  # 20ms من 48kHz ستيريو 16-bit


class PlaybackSource(discord.AudioSource):
    """يمزج صوت Gemini (24kHz مونو) مع صوت يوتيوب (48kHz ستيريو) بشكل غير حاجز (non-blocking)."""

    def __init__(self):
        self.buf = bytearray()
        self.music_buf = bytearray()
        self.lock = threading.Lock()
        self.empty_reads = 0
        self.yt_proc = None
        self.yt_dl_proc = None
        self.yt_temp_file: str | None = None
        self.yt_title: str = ""
        self.music_volume: float = 0.60
        self.paused: bool = False
        self.duck_until: float = 0.0
        self._music_gen: int = 0
        self._natural_end: bool = False

    def consume_natural_end(self) -> bool:
        with self.lock:
            if self._natural_end and self.yt_proc is None and not self.music_buf:
                self._natural_end = False
                return True
            return False

    def duck_for_human(self, seconds: float = 1.4):
        self.duck_until = max(self.duck_until, time.monotonic() + seconds)

    def push(self, pcm24k: bytes):
        pcm24k = pcm24k[: len(pcm24k) // 2 * 2]
        s = np.frombuffer(pcm24k, dtype=np.int16)
        s = np.repeat(s, 2)  # 24k -> 48k
        stereo = np.column_stack((s, s)).ravel()
        with self.lock:
            self.empty_reads = 0
            self.buf.extend(stereo.tobytes())

    def clear(self):
        with self.lock:
            self.buf.clear()

    def is_playing_music(self) -> bool:
        with self.lock:
            proc_alive = self.yt_proc is not None and self.yt_proc.poll() is None
            return proc_alive or bool(self.music_buf)

    def start_music(self, stream_url: str, title: str = "", http_headers: dict | None = None):
        import subprocess
        import sys
        self.stop_music()
        hdrs = dict(http_headers or {})
        pipe_url = hdrs.pop("_pipe_url", None)
        local_file = hdrs.pop("_local_file", None)
        dl_proc = None

        if local_file:
            # تشغيل من ملف محلي تم تحميله (بدون أي 403 أو تقطيع شبكة)
            ffmpeg_cmd = [
                "ffmpeg", "-nostdin",
                "-i", local_file,
                "-vn",
                "-f", "s16le",
                "-acodec", "pcm_s16le",
                "-ar", "48000",
                "-ac", "2",
                "-loglevel", "warning",
                "pipe:1",
            ]
            proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        elif pipe_url:
            # بث مباشر عبر أنبوب yt-dlp -> ffmpeg لتفادي خطأ 403 Forbidden نهائياً
            yt_cmd = [
                sys.executable, "-m", "yt_dlp",
                "--no-playlist",
                "-q", "--no-warnings",
                "-f", "bestaudio/best",
                "--js-runtimes", "deno",
                "--remote-components", "ejs:github",
                "-o", "-",
            ]
            proxy = os.getenv("YT_PROXY", "").strip()
            if proxy:
                yt_cmd += ["--proxy", proxy]
            yt_cmd.append(pipe_url)
            dl_proc = subprocess.Popen(yt_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            ffmpeg_cmd = [
                "ffmpeg", "-nostdin",
                "-i", "pipe:0",
                "-vn",
                "-f", "s16le",
                "-acodec", "pcm_s16le",
                "-ar", "48000",
                "-ac", "2",
                "-loglevel", "warning",
                "pipe:1",
            ]
            proc = subprocess.Popen(ffmpeg_cmd, stdin=dl_proc.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if dl_proc.stdout:
                dl_proc.stdout.close()
        else:
            ffmpeg_cmd = ["ffmpeg", "-nostdin"]
            if ".m3u8" not in stream_url:
                ffmpeg_cmd += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
            if hdrs:
                ua = hdrs.get("User-Agent")
                if ua:
                    ffmpeg_cmd += ["-user_agent", str(ua)]
                hdr_lines = "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if k.lower() != "user-agent")
                if hdr_lines:
                    ffmpeg_cmd += ["-headers", hdr_lines]
            ffmpeg_cmd += [
                "-i", stream_url,
                "-vn",
                "-f", "s16le",
                "-acodec", "pcm_s16le",
                "-ar", "48000",
                "-ac", "2",
                "-loglevel", "warning",
                "pipe:1",
            ]
            proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        with self.lock:
            self._music_gen += 1
            gen = self._music_gen
            self.yt_dl_proc = dl_proc
            self.yt_proc = proc
            self.yt_temp_file = local_file
            self.yt_title = title
            self.paused = False
            self._natural_end = False
            self.music_buf.clear()
            self.empty_reads = 0

        def _pump():
            total_bytes = 0
            try:
                while True:
                    # منع تضخم البافر في الذاكرة (حد أقصى ~2 ثانية)
                    while True:
                        with self.lock:
                            if gen != self._music_gen or self.yt_proc is not proc:
                                return
                            buf_len = len(self.music_buf)
                        if buf_len < FRAME_BYTES * 100:
                            break
                        time.sleep(0.05)
                    data = proc.stdout.read(FRAME_BYTES * 4)
                    if not data:
                        break
                    total_bytes += len(data)
                    with self.lock:
                        if gen != self._music_gen or self.yt_proc is not proc:
                            return
                        self.music_buf.extend(data)
            except Exception as e:
                print(f"[موسيقى] خطأ قراءة ffmpeg: {e!r}")
            finally:
                if total_bytes == 0 and proc.stderr:
                    try:
                        err_txt = proc.stderr.read().decode("utf-8", errors="ignore").strip()
                        if err_txt:
                            print(f"[ffmpeg-err] {err_txt[:300]}")
                    except Exception:
                        pass
                with self.lock:
                    if gen == self._music_gen and self.yt_proc is proc:
                        self.yt_proc = None
                        self.yt_dl_proc = None
                        self.yt_title = ""
                        if total_bytes > 0:
                            self._natural_end = True

        threading.Thread(target=_pump, daemon=True).start()

    def stop_music(self):
        with self.lock:
            self._music_gen += 1
            self._natural_end = False
            proc = self.yt_proc
            dl_proc = self.yt_dl_proc
            self.yt_proc = None
            self.yt_dl_proc = None
            self.yt_temp_file = None
            self.yt_title = ""
            self.paused = False
            self._natural_end = False
            self.music_buf.clear()
        for p in (proc, dl_proc):
            if p is not None:
                try:
                    p.terminate()
                    p.kill()
                except Exception:
                    pass
                try:
                    if p.stdout:
                        p.stdout.close()
                except Exception:
                    pass

    def toggle_pause(self) -> bool:
        with self.lock:
            self.paused = not self.paused
            return self.paused

    def set_paused(self, val: bool):
        with self.lock:
            self.paused = val

    def _read_music_frame(self) -> bytes | None:
        with self.lock:
            if self.paused:
                return b"\x00" * FRAME_BYTES if (self.yt_proc is not None or self.music_buf) else None
            if len(self.music_buf) >= FRAME_BYTES:
                chunk = bytes(self.music_buf[:FRAME_BYTES])
                del self.music_buf[:FRAME_BYTES]
                return chunk
            if self.music_buf and self.yt_proc is None:
                chunk = bytes(self.music_buf) + b"\x00" * (FRAME_BYTES - len(self.music_buf))
                self.music_buf.clear()
                return chunk
            if self.yt_proc is not None and self.yt_proc.poll() is None:
                # ffmpeg بعده يبافر، نرجع سكوت 20ms بدون ما نوقف صوت البوت أو نعطل الثريد
                return b"\x00" * FRAME_BYTES
        return None

    def read(self) -> bytes:
        voice_chunk = None
        with self.lock:
            if len(self.buf) >= FRAME_BYTES:
                self.empty_reads = 0
                voice_chunk = bytes(self.buf[:FRAME_BYTES])
                del self.buf[:FRAME_BYTES]
            elif self.buf:
                self.empty_reads = 0
                voice_chunk = bytes(self.buf) + b"\x00" * (FRAME_BYTES - len(self.buf))
                self.buf.clear()

        music_chunk = self._read_music_frame()

        if voice_chunk is not None and music_chunk is not None:
            # خفض صوت اليوتيوب تلقائياً أثناء كلام البوت حتى يكون كلامه واضحاً
            v = np.frombuffer(voice_chunk, dtype=np.int16).astype(np.float32)
            m = np.frombuffer(music_chunk, dtype=np.int16).astype(np.float32) * (self.music_volume * 0.25)
            mixed = np.clip(v + m, -32768, 32767).astype(np.int16)
            return mixed.tobytes()

        if voice_chunk is not None:
            return voice_chunk

        if music_chunk is not None:
            eff_vol = self.music_volume * (0.28 if time.monotonic() < self.duck_until else 1.0)
            m = np.frombuffer(music_chunk, dtype=np.int16).astype(np.float32) * eff_vol
            return np.clip(m, -32768, 32767).astype(np.int16).tobytes()

        with self.lock:
            self.empty_reads += 1
            if self.empty_reads <= 25:  # نصف ثانية سكوت قبل ما نوقف (يمنع التقطيع)
                return b"\x00" * FRAME_BYTES
        return b""  # يوقف التشغيل، فيختفي المربع الأخضر

    def is_opus(self) -> bool:
        return False


def _oembed_youtube_title(url: str) -> str | None:
    """جلب عنوان فيديو يوتيوب عبر oEmbed بدون كوكيز."""
    import urllib.request
    import urllib.parse
    try:
        api = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(api, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return data.get("title")
    except Exception:
        return None


def _pick_stream_url(info: dict | None) -> tuple[str | None, str | None, dict]:
    if not info:
        return None, None, {}
    if "entries" in info and info["entries"]:
        info = info["entries"][0]
    if not info:
        return None, None, {}
    stream_url = info.get("url")
    headers = dict(info.get("http_headers") or {})
    webpage_url = info.get("webpage_url") or info.get("original_url")
    if webpage_url:
        headers["_pipe_url"] = webpage_url
    if not stream_url and info.get("formats"):
        audio_fmts = [f for f in info["formats"] if f.get("acodec") != "none" and f.get("url")]
        if audio_fmts:
            best = audio_fmts[-1]
            stream_url = best["url"]
            if best.get("http_headers"):
                headers.update(best["http_headers"])
    return stream_url, info.get("title"), headers


def _clean_music_query(text: str) -> str:
    """تنظيف اسم الأغنية من الرموز والإيموجي والأرقام العشوائية لتحسين البحث."""
    import re
    s = re.sub(r"[^\w\s\u0600-\u06FF]", " ", text)
    s = re.sub(r"\b20\d{2}\b", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s or text


def _title_similarity(a: str, b: str) -> float:
    """حساب نسبة تطابق الكلمات بين عنوانين لتفادي تشغيل أغنية مختلفة عن الرابط."""
    sa = {w for w in _norm_ar(_clean_music_query(a)).split() if len(w) >= 2}
    sb = {w for w in _norm_ar(_clean_music_query(b)).split() if len(w) >= 2}
    if not sa or not sb:
        return 0.0
    common = sa & sb
    return len(common) / min(len(sa), len(sb))


def _is_youtube_url(url: str) -> bool:
    u = url.lower()
    return any(d in u for d in ("youtube.com/", "youtu.be/", "music.youtube.com/"))


def _extract_via_pytubefix(query: str) -> tuple[str | None, str | None, dict, str | None]:
    """استخراج وتحميل صوت يوتيوب عبر pytubefix إلى ملف مؤقت لتفادي 403 في ffmpeg نهائياً."""
    try:
        from pytubefix import YouTube, Search
    except ImportError:
        return None, None, {}, "pytubefix غير مثبتة"

    try:
        is_url = query.startswith(("http://", "https://"))
        if is_url and not _is_youtube_url(query):
            return None, None, {}, None
        url = query
        if not is_url:
            sr = Search(query)
            if not sr.videos:
                return None, None, {}, "لم يتم العثور على نتائج في يوتيوب"
            url = sr.videos[0].watch_url
        last = "فشل استخراج الصوت من يوتيوب"
        MUSIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
        out_dir = str(MUSIC_CACHE_DIR)
        for client in ("WEB", "ANDROID_VR", "MWEB", "TV"):
            try:
                yt = YouTube(url, client)
                stream = yt.streams.get_audio_only()
                if stream:
                    fname = f"bot_yt_{int(time.time() * 1000)}.audio"
                    fpath = stream.download(output_path=out_dir, filename=fname)
                    if fpath and os.path.exists(fpath) and os.path.getsize(fpath) > 1000:
                        return fpath, (yt.title or query), {"_local_file": fpath}, None
            except Exception as e:
                last = str(e)
        return None, None, {}, last
    except Exception as e:
        return None, None, {}, str(e)


def _ytdlp_fast_stream(ydl_opts: dict, target: str) -> tuple[str | None, str | None, dict]:
    """جلب رابط بث مباشر سريع بدون انتظار تحميل كامل الملف (ممتاز لـ SoundCloud والروابط المباشرة)."""
    import yt_dlp
    opts = dict(ydl_opts)
    opts["noplaylist"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
        stream_url, title, hdrs = _pick_stream_url(info)
        hdrs.pop("_pipe_url", None)
        if stream_url:
            return stream_url, title, hdrs
    return None, None, {}


def _ytdlp_download_local(ydl_opts: dict, target: str) -> tuple[str | None, str | None]:
    """تحميل الصوت عبر yt-dlp لملف مؤقت محلي (يتفادى 403 ومشاكل pipe:0 مع m4a نهائياً)."""
    import yt_dlp
    MUSIC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_dir = str(MUSIC_CACHE_DIR)
    prefix = f"bot_dlp_{int(time.time() * 1000)}"
    opts = dict(ydl_opts)
    opts["outtmpl"] = os.path.join(out_dir, prefix + ".%(ext)s")
    opts["noplaylist"] = True
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=True)
        if not info:
            return None, None
        if "entries" in info and info["entries"]:
            info = info["entries"][0]
        if not info:
            return None, None
        title = info.get("title")
        fpath = ydl.prepare_filename(info)
        if not os.path.exists(fpath):
            matches = glob.glob(os.path.join(out_dir, prefix + ".*"))
            fpath = matches[0] if matches else ""
        if fpath and os.path.exists(fpath) and os.path.getsize(fpath) > 1000:
            return fpath, title
    return None, None


_MUSIC_CACHE: dict[str, tuple[str, str]] = {}
_MUSIC_CACHE_ORDER: list[str] = []


def _cache_get_music(key: str) -> tuple[str, str] | None:
    item = _MUSIC_CACHE.get(key)
    if item and os.path.exists(item[0]) and os.path.getsize(item[0]) > 1000:
        return item
    _MUSIC_CACHE.pop(key, None)
    return None


def _cache_put_music(key: str, fpath: str, title: str):
    _MUSIC_CACHE[key] = (fpath, title)
    if key in _MUSIC_CACHE_ORDER:
        _MUSIC_CACHE_ORDER.remove(key)
    _MUSIC_CACHE_ORDER.append(key)
    while len(_MUSIC_CACHE_ORDER) > 10:
        old_key = _MUSIC_CACHE_ORDER.pop(0)
        old = _MUSIC_CACHE.pop(old_key, None)
        if old and os.path.exists(old[0]):
            try:
                os.remove(old[0])
            except Exception:
                pass


def _extract_youtube_audio(query: str) -> tuple[str | None, str | None, dict, str | None]:
    """استخراج وتحميل الصوت بسرعة لملف محلي مؤقت مع كاش فوري للأغاني السابقة."""
    cache_key = _norm_ar(query.strip())
    cached = _cache_get_music(cache_key)
    if cached:
        print(f"[موسيقى] تشغيل فوري من الكاش: {cached[1]}")
        return cached[0], cached[1], {"_local_file": cached[0]}, None

    is_url = query.startswith(("http://", "https://"))
    is_yt_url = is_url and _is_youtube_url(query)
    last_err = None

    try:
        import yt_dlp
    except ImportError:
        yt_dlp = None

    base_opts = {
        "format": "bestaudio[ext=webm]/bestaudio[ext=opus]/bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": False,
        "concurrent_fragment_downloads": 4,
        "socket_timeout": 8,
        "js_runtimes": {"deno": {}, "node": {}},
        "remote_components": ["ejs:github"],
    }
    proxy = os.getenv("YT_PROXY", "").strip()
    if proxy:
        base_opts["proxy"] = proxy

    # 1) إذا كان رابطاً من غير يوتيوب (مثل SoundCloud أو رابط صوتي مباشر): بث فوري سريع
    if is_url and not is_yt_url:
        if yt_dlp is None:
            return None, None, {}, "مكتبة yt-dlp غير مثبتة"
        try:
            s_url, title, hdrs = _ytdlp_fast_stream(base_opts, query)
            if s_url:
                print(f"[موسيقى] بث فوري من الرابط المباشر: {title}")
                return s_url, title or query, hdrs, None
        except Exception as e:
            return None, None, {}, f"تعذّر تشغيل الرابط: {e}"
        return None, None, {}, "تعذّر استخراج الصوت من هذا الرابط"

    # 2) للبحث بالاسم: بث فوري من SoundCloud أولاً (استجابة سريعة بدون انتظار تحميل)
    if not is_url and yt_dlp is not None:
        cleaned = _clean_music_query(query)
        try:
            s_url, title, hdrs = _ytdlp_fast_stream(base_opts, f"scsearch1:{cleaned}")
            if s_url:
                print(f"[موسيقى] بث فوري عبر SoundCloud ({cleaned}): {title}")
                return s_url, title or cleaned, hdrs, None
        except Exception as e:
            print(f"[موسيقى] SoundCloud لم يجد نتيجة لـ ({cleaned}): {str(e)[:80]}")

    # 3) محاولة يوتيوب عبر pytubefix (بدون كوكيز)
    stream_url, title, pt_hdrs, err = _extract_via_pytubefix(query)
    if stream_url:
        print(f"[موسيقى] تم الجلب والتحميل عبر pytubefix: {title}")
        return stream_url, title or query, pt_hdrs, None
    if err:
        last_err = err
        print(f"[موسيقى] pytubefix فشل: {err[:120]}")

    # 4) محاولة يوتيوب عبر yt-dlp (بدون كوكيز)
    if yt_dlp is not None:
        yt_target = query if is_yt_url else f"ytsearch1:{query}"
        yt_opts = dict(base_opts)
        yt_opts["extractor_args"] = {"youtube": {"player_client": ["android_vr", "mweb", "tv_embedded"]}}
        try:
            fpath, title = _ytdlp_download_local(yt_opts, yt_target)
            if fpath:
                print(f"[موسيقى] تم التحميل عبر yt-dlp: {title}")
                return fpath, title or query, {"_local_file": fpath}, None
        except Exception as e:
            last_err = str(e)
            print(f"[موسيقى] yt-dlp يوتيوب فشل: {last_err[:120]}")

    # 5) إذا كان رابط يوتيوب وانحظر على السيرفر: نبحث عن نفس العنوان بالضبط في SoundCloud فقط
    if is_yt_url and yt_dlp is not None:
        yt_title = _oembed_youtube_title(query)
        if yt_title:
            cleaned = _clean_music_query(yt_title)
            try:
                with yt_dlp.YoutubeDL(dict(base_opts)) as ydl:
                    info = ydl.extract_info(f"scsearch3:{cleaned}", download=False)
                    entries = (info or {}).get("entries") or []
                    best_entry = None
                    best_score = 0.0
                    for ent in entries:
                        if not ent:
                            continue
                        sc = _title_similarity(yt_title, ent.get("title") or "")
                        if sc > best_score:
                            best_score = sc
                            best_entry = ent
                    if best_entry and best_score >= 0.55:
                        w_url = best_entry.get("webpage_url") or best_entry.get("url")
                        if w_url:
                            fpath, s_title = _ytdlp_download_local(base_opts, w_url)
                            if fpath:
                                print(f"[موسيقى] تطابق SoundCloud ({best_score:.0%}): {s_title}")
                                return fpath, s_title or yt_title, {"_local_file": fpath}, None
            except Exception as e:
                last_err = str(e)

    return None, None, {}, "ما گدرت أشغّل هالأغنية حالياً — جرّب تكتب اسم الأغنية أو استخدم رابط SoundCloud."


class GeminiSink(voice_recv.AudioSink):
    """يستقبل صوت الدسكورد (48kHz ستيريو) ويحوله 16kHz مونو ويحطه بالطابور."""

    def __init__(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue, owner_id: int, voice_session: "VoiceSession"):
        super().__init__()
        self.loop = loop
        self.queue = queue
        self.owner_id = owner_id
        self.voice_session = voice_session

    def wants_opus(self) -> bool:
        return False

    def write(self, user, data):
        if user is None or getattr(user, "bot", False):
            return
        if self.voice_session.only_owner and user.id not in (self.owner_id, OWNER_ID):
            return
        if not LISTEN_ALL and user.id not in (self.owner_id, OWNER_ID):
            return
        STATS["mic_packets"] += 1
        a = np.frombuffer(data.pcm, dtype=np.int16)
        if a.size < 12:
            return
        mono = a[: a.size // 2 * 2].reshape(-1, 2).astype(np.float32).mean(axis=1)
        mono = mono[: mono.size // 3 * 3].reshape(-1, 3).mean(axis=1)  # 48k -> 16k
        energy = float(np.abs(mono).mean())
        zcr = float(np.mean(np.abs(np.diff(np.signbit(mono))))) if mono.size > 2 else 0.0
        music_active = self.voice_session.player.is_playing_music() and not self.voice_session.player.paused
        if music_active:
            # بوابة ذكية للتمييز بين صوت الشخص الحقيقي وتسريب/صدى الأغنية من المايك
            if energy < 420.0:
                return
            self.voice_session.player.duck_for_human(1.4)
            self.voice_session.note_speaker(user, energy, zcr)
        elif energy > 150.0:
            self.voice_session.note_speaker(user, energy, zcr)
            if self.voice_session.convo_open and (
                not self.voice_session.active_users or user.id in self.voice_session.active_users
            ):
                self.voice_session.touch_activity()
        out = mono.astype(np.int16).tobytes()
        self.loop.call_soon_threadsafe(self.queue.put_nowait, out)

    def cleanup(self):
        pass


class VoiceSession:
    def __init__(self, vc: voice_recv.VoiceRecvClient, owner_id: int, text_channel=None):
        self.vc = vc
        self.guild_id: int | None = vc.guild.id if getattr(vc, "guild", None) else None
        self.owner_id = owner_id
        self.text_channel = text_channel
        self.queue: asyncio.Queue = asyncio.Queue()
        self.announcements: asyncio.Queue[str] = asyncio.Queue()
        self.player = PlaybackSource()
        self.model_idx = 0
        self.connected_ok = False
        self.greeted = False
        cfg = load_bot_settings(guild_id=self.guild_id)
        self.use_search = cfg.get("use_search", True)
        self.voice_name: str = str(cfg.get("voice", VOICE))
        self.style_key: str = str(cfg.get("style", "عراقي"))
        self.convo_timeout: float = float(cfg.get("convo_timeout", CONVO_TIMEOUT))
        self.admin_only_leave: bool = bool(cfg.get("admin_only_leave", ADMIN_ONLY_LEAVE))
        self.beeps_enabled: bool = bool(cfg.get("beeps_enabled", True))
        self.only_owner: bool = bool(cfg.get("only_owner", True))
        self.welcome_enabled: bool = bool(cfg.get("welcome_enabled", True))
        default_ww = "اليكسا" if self.voice_name in FEMALE_VOICES else WAKE_WORD
        self.wake_word: str = str(cfg.get("wake_word") or default_ww)
        self.wake_mode: bool = bool(cfg.get("wake_mode", bool(WAKE_WORD)))
        self.translator_lang: str = ""
        self.music_queue: list[str] = []
        self.current_music_query: str = ""
        self.last_played_title: str = ""
        self.played_history: list[str] = []
        self.loop_song: bool = False
        self.autoplay: bool = bool(cfg.get("autoplay", False))
        self._empty_since: float | None = None
        self._live_session = None
        self._sink: GeminiSink | None = None
        self._move_lock = asyncio.Lock()
        self._last_moved_ch_id: int | None = getattr(getattr(vc, "channel", None), "id", None)
        self.active_timers: list[asyncio.Task] = []
        self.convo_open: bool = False
        self.active_users: dict[int, str] = {}
        self.turn_woke: bool = False
        self.allow_greeting_audio: bool = False
        self.allow_music_reply: bool = False
        self.is_fetching_music: bool = False
        self.is_generating_image: bool = False
        self._last_music_stopped_at: float = 0.0
        self.panel_message: discord.Message | None = None
        self.panel_view: "ControlPanelView | None" = None
        self.last_status_msg: str = "🟢 جاهز للاستماع..."
        self.last_image_url: str | None = None
        self._panel_lock = asyncio.Lock()
        self._last_ai_speaker_uid: int | None = None
        self._last_ai_speaker_at: float = 0.0
        self.voice_profiles: dict[int, dict] = {}
        self.pending_audio: list[bytes] = []
        self.recent_input_text: str = ""
        self._turn_output_text: str = ""
        self._tool_updated_status: bool = False
        self._memory_saved_this_turn: bool = False
        self.recent_speakers: list[tuple[float, int, str, float]] = []
        self.speaker_lock = threading.Lock()
        self.last_speaker_id: int | None = None
        self.last_speaker_name: str = ""
        self.last_activity: float = 0.0
        self.leave_requested: bool = False
        self.leave_requested_at: float = 0.0
        self.close_requested: bool = False
        self.reconnect_requested: bool = False

    def _play_audio(self, pcm24k: bytes):
        self.player.push(pcm24k)
        if not self.vc.is_playing() and self._ensure_dave_ready():
            try:
                self.vc.play(self.player)
            except Exception as e:
                print("play error:", repr(e))

    def _is_controller(self, uid: int | None) -> bool:
        return uid is not None and uid in (self.owner_id, OWNER_ID)

    def _is_authorized_to_leave(self, uid: int | None) -> bool:
        if not self.admin_only_leave:
            return True
        if uid is None:
            return False
        if self._is_controller(uid):
            return True
        guild = getattr(self.vc, "guild", None)
        member = guild.get_member(uid) if guild else None
        if member is None:
            ch = getattr(self.vc, "channel", None)
            if ch is not None:
                member = next((m for m in getattr(ch, "members", []) if m.id == uid), None)
        if member is not None:
            perms = member.guild_permissions
            if perms.administrator or perms.move_members or perms.manage_channels:
                return True
        return False

    def request_leave(self, reason: str, caller_uid: int | None = None) -> bool:
        if caller_uid is None:
            caller_uid, _ = self._pick_caller()
        if not self._is_authorized_to_leave(caller_uid):
            print(f"[حماية] تم رفض طلب مغادرة من غير مشرف (uid={caller_uid})")
            return False
        if not self.leave_requested:
            self.leave_requested = True
            self.leave_requested_at = time.monotonic()
            print(f"[مغادرة] سيتم الخروج من الروم [{reason}]")
        return True

    def _wake_active(self) -> bool:
        return bool(self.wake_word) and self.wake_mode

    def request_close_convo(self, reason: str):
        print(f"[محادثة] إغلاق فوري [{reason}]")
        self.player.clear()
        self.pending_audio.clear()
        if self.beeps_enabled:
            self._play_audio(CLOSE_BEEP)
        self.convo_open = False
        self.active_users.clear()
        self.turn_woke = False
        self.close_requested = True

    def apply_settings_update(self, args: dict, caller_uid: int | None = None, bypass_auth: bool = False) -> dict:
        updates: dict = {}
        need_reconnect = False
        denied: list[str] = []

        if args.get("voice"):
            v, n = resolve_voice_name(args.get("voice"))
            if v:
                updates["voice"] = v
                need_reconnect = True
                if n:
                    updates["wake_word"] = n
        
        if args.get("wake_word"):
            updates["wake_word"] = str(args["wake_word"]).strip()

        if args.get("style"):
            st = resolve_style_key(args.get("style"))
            if st:
                updates["style"] = st
                need_reconnect = True

        if args.get("convo_timeout") is not None:
            try:
                t = max(5.0, min(float(args["convo_timeout"]), 120.0))
                updates["convo_timeout"] = t
            except Exception:
                pass

        if args.get("beeps_enabled") is not None:
            updates["beeps_enabled"] = bool(args["beeps_enabled"])

        if args.get("welcome_enabled") is not None:
            updates["welcome_enabled"] = bool(args["welcome_enabled"])

        if args.get("autoplay") is not None:
            updates["autoplay"] = bool(args["autoplay"])

        if args.get("wake_mode") is not None:
            updates["wake_mode"] = bool(args["wake_mode"])
            need_reconnect = True

        if args.get("admin_only_leave") is not None:
            if bypass_auth or self._is_authorized_to_leave(caller_uid):
                updates["admin_only_leave"] = bool(args["admin_only_leave"])
            else:
                denied.append("admin_only_leave")

        if args.get("only_owner") is not None:
            if bypass_auth:
                updates["only_owner"] = bool(args["only_owner"])
            else:
                denied.append("only_owner")

        saved = save_bot_settings(updates, guild_id=self.guild_id) if updates else load_bot_settings(guild_id=self.guild_id)
        # تطبيق التغييرات على جلسة هذا السيرفر فقط حتى يشتغل البوت بعدة سيرفرات باستقلالية تامة
        self.voice_name = str(saved.get("voice", VOICE))
        self.wake_word = str(saved.get("wake_word", WAKE_WORD))
        self.style_key = str(saved.get("style", "عراقي"))
        self.convo_timeout = float(saved.get("convo_timeout", CONVO_TIMEOUT))
        self.admin_only_leave = bool(saved.get("admin_only_leave", ADMIN_ONLY_LEAVE))
        self.beeps_enabled = bool(saved.get("beeps_enabled", True))
        self.only_owner = bool(saved.get("only_owner", True))
        self.welcome_enabled = bool(saved.get("welcome_enabled", True))
        self.autoplay = bool(saved.get("autoplay", False))
        self.wake_mode = bool(saved.get("wake_mode", bool(WAKE_WORD)))
        if need_reconnect:
            self.reconnect_requested = True
        self.schedule_panel_refresh()
        if updates:
            print(f"[إعدادات السيرفر {self.guild_id}] تم الحفظ والتطبيق: {updates}")
        return {"updated": updates, "denied": denied, "current_settings": saved}

    async def show_generated_image(self, img_bytes: bytes, prompt: str, model_used: str) -> bool:
        """عرض الصورة المولّدة داخل نفس رسالة اللوحة الواحدة بالروم (بدون إرسال رسائل إضافية)."""
        fname = "alshka_ai_image.png"
        if self.panel_message and self.panel_view:
            async with self._panel_lock:
                try:
                    self.last_status_msg = f"🎨 **صورة AI** (`{model_used}`): {prompt[:120]}"
                    self.panel_view._sync_labels()
                    emb = self.panel_view.build_embed()
                    emb.set_image(url=f"attachment://{fname}")
                    f = discord.File(io.BytesIO(img_bytes), filename=fname)
                    edited = await self.panel_message.edit(embed=emb, view=self.panel_view, attachments=[f])
                    if edited and edited.attachments:
                        self.last_image_url = edited.attachments[0].url
                    return True
                except Exception as e:
                    print("[صور-AI] panel attach err:", repr(e))
        targets = [getattr(self.vc, "channel", None), self.text_channel]
        for ch in targets:
            if ch is not None and hasattr(ch, "send"):
                try:
                    emb = discord.Embed(
                        title="🎨 صورة بالذكاء الاصطناعي",
                        description=f"> {prompt[:300]}",
                        color=discord.Color.from_rgb(88, 101, 242),
                    )
                    emb.set_image(url=f"attachment://{fname}")
                    emb.set_footer(text=f"ALSHKA AI • {model_used}")
                    await ch.send(embed=emb, file=discord.File(io.BytesIO(img_bytes), filename=fname))
                    return True
                except Exception:
                    continue
        return False

    async def _send_text_chat(self, text: str) -> bool:
        # تعديل نفس الرسالة الواحدة بالروم بدل إرسال رسائل متكررة
        if self.panel_message and self.panel_view:
            self.last_status_msg = text[:500]
            await self.refresh_panel()
            return True
        targets = [getattr(self.vc, "channel", None), self.text_channel]
        for ch in targets:
            if ch is not None and hasattr(ch, "send"):
                try:
                    await ch.send(text[:1950])
                    return True
                except Exception:
                    continue
        return False

    def _start_timer(self, seconds: int, label: str = ""):
        seconds = max(3, min(int(seconds), 7200))
        lbl = (label or "المؤقت").strip()

        async def _timer_job():
            try:
                await asyncio.sleep(seconds)
                if not self.vc.is_connected():
                    return
                print(f"[مؤقت] انتهى المؤقت: {lbl} ({seconds}ث)")
                self._play_audio(TIMER_BEEP)
                await self.announcements.put(f"انتهى المؤقت ({lbl}) الآن! بلّغ الموجودين بالروم بجملة عراقية قصيرة وواضحة.")
                await self._send_text_chat(f"⏰ انتهى المؤقت: **{lbl}**")
            except asyncio.CancelledError:
                pass

        task = asyncio.create_task(_timer_job())
        self.active_timers.append(task)
        return seconds, lbl

    def _cancel_timers(self):
        for t in self.active_timers:
            if not t.done():
                t.cancel()
        self.active_timers.clear()

    def note_speaker(self, user, energy: float = 200.0, zcr: float = 0.0):
        if self.only_owner and not self._is_controller(user.id):
            return
        now = time.monotonic()
        name = getattr(user, "display_name", str(user.id))
        self.last_speaker_id = user.id
        self.last_speaker_name = name
        with self.speaker_lock:
            self.recent_speakers.append((now, user.id, name, energy))
            cutoff = now - 2.5
            if len(self.recent_speakers) > 200:
                self.recent_speakers = [x for x in self.recent_speakers if x[0] >= cutoff]
            prof = self.voice_profiles.get(user.id)
            if prof is None:
                self.voice_profiles[user.id] = {"name": name, "energy": energy, "zcr": zcr, "samples": 1}
            else:
                prof["name"] = name
                prof["energy"] = prof["energy"] * 0.85 + energy * 0.15
                prof["zcr"] = prof["zcr"] * 0.85 + zcr * 0.15
                prof["samples"] += 1

    def _pick_caller(self) -> tuple[int | None, str]:
        now = time.monotonic()
        cutoff = now - 2.5
        totals: dict[int, float] = {}
        names: dict[int, str] = {}
        with self.speaker_lock:
            self.recent_speakers = [x for x in self.recent_speakers if x[0] >= cutoff]
            for _, uid, name, energy in self.recent_speakers:
                totals[uid] = totals.get(uid, 0.0) + energy
                names[uid] = name
        if totals:
            best_uid = max(totals, key=totals.get)
            return best_uid, names[best_uid]
        if self.last_speaker_id is not None:
            return self.last_speaker_id, self.last_speaker_name
        if self.only_owner:
            return self.owner_id, self.last_speaker_name
        return None, ""

    def touch_activity(self):
        self.last_activity = time.monotonic()

    def _build_speaker_hint(self, uid: int | None, name: str) -> str | None:
        if not name:
            return None
        role = "عضو بالروم"
        if uid == OWNER_ID:
            role = "المطور وصاحب البوت (اسمه بالعراقي: حجي علشكا — ناديه حجي علشكا)"
        elif uid == self.owner_id:
            role = "الشخص اللي صعّدك للروم"
        tone_txt = ""
        if uid is not None and uid in self.voice_profiles:
            e = self.voice_profiles[uid].get("energy", 0.0)
            if e >= 900.0:
                tone_txt = " | نبرة الصوت: عالي ومتحمس"
            elif e >= 350.0:
                tone_txt = " | نبرة الصوت: طبيعي وواضح"
            else:
                tone_txt = " | نبرة الصوت: هادئ"
        mem_txt = ""
        combined_notes: list[str] = []
        if uid is not None:
            for n in get_user_memories(uid):
                if n not in combined_notes:
                    combined_notes.append(n)
        guild = getattr(self.vc, "guild", None)
        if guild:
            cat_names = [c.name for c in guild.categories[:10]]
            role_names = [r.name for r in reversed(guild.roles) if not r.is_default()][:12]
            ctx += (
                f"\nبنية السيرفر: {guild.member_count} عضو، "
                f"{len(guild.text_channels)} روم كتابي، {len(guild.voice_channels)} روم صوتي."
            )
            if cat_names:
                ctx += f" الأقسام: {'، '.join(cat_names)}."
            if role_names:
                ctx += f" الرتب: {'، '.join(role_names)}."
            mem = get_guild_memories(guild.id)
            notes = mem.get(name)
            if not notes:
                n_norm = _norm_ar(name)
                for k, v in mem.items():
                    if _norm_ar(k) == n_norm or n_norm in _norm_ar(k):
                        notes = v
                        break
            if notes:
                for n in notes:
                    if n not in combined_notes:
                        combined_notes.append(n)
        if combined_notes:
            mem_txt = " | الذاكرة: " + "، ".join(combined_notes[:8])
        return f"[المتحدث الآن: {name} | الصفة: {role}{tone_txt}{mem_txt}]"

    async def _notify_speaker_to_ai(self, session, force: bool = False):
        uid, name = self._pick_caller()
        if not name:
            return
        now = time.monotonic()
        # منع التكرار السريع (حد أدنى 1.5 ثانية بين أي إشعارين، و 10 ثواني لنفس المتحدث)
        if uid == self._last_ai_speaker_uid and (now - self._last_ai_speaker_at) < 10.0:
            return
        if (now - self._last_ai_speaker_at) < 1.5:
            return
        hint = self._build_speaker_hint(uid, name)
        if not hint:
            return
        self._last_ai_speaker_uid = uid
        self._last_ai_speaker_at = now
        try:
            await session.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=hint)]),
                turn_complete=False,
            )
            print(f"[تمييز المتحدث] {hint}")
        except Exception as e:
            print("speaker hint err:", repr(e))

    def _turn_allowed(self) -> bool:
        # أثناء تشغيل الأغنية: نمنع الرد على أي كلام عادي، ونسمح فقط بردود تخص الأغاني
        if self.player.is_playing_music():
            return self.allow_music_reply
        if self.allow_greeting_audio or self.allow_music_reply:
            return True
        uid, _ = self._pick_caller()
        if self.only_owner:
            if uid is not None and not self._is_controller(uid):
                return False
        # في وضع المترجم الفوري: نترجم كل جملة مباشرة بدون اشتراط تكرار الاسم
        if self.translator_lang:
            return True
        # نظام النداء الذكي: يرد إذا ناداه بالاسم، أو إذا المحادثة مفتوحة أصلاً مع نفس الشخص
        if self._wake_active():
            if self.turn_woke:
                return True
            if self.convo_open:
                if not self.active_users or uid is None or uid in self.active_users or self.only_owner:
                    return True
            return False
        return True

    def set_status(self, text: str):
        self.last_status_msg = text[:500]
        self.schedule_panel_refresh()

    def schedule_panel_refresh(self):
        if not self.panel_message or not self.panel_view:
            return
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.refresh_panel())
        except Exception:
            pass

    async def refresh_panel(self, closed: bool = False):
        if not self.panel_message or not self.panel_view:
            return
        async with self._panel_lock:
            try:
                if closed:
                    emb = discord.Embed(
                        title=f"🔴 {self.wake_word} — تم الخروج من الروم",
                        description="انتهت الجلسة الصوتية. استخدم `/join` لفتح لوحة تحكم جديدة.",
                        color=discord.Color.red(),
                    )
                    await self.panel_message.edit(embed=emb, view=None)
                    self.panel_message = None
                    self.panel_view = None
                else:
                    self.panel_view._sync_labels()
                    await self.panel_message.edit(embed=self.panel_view.build_embed(), view=self.panel_view)
            except Exception as e:
                print("panel refresh err:", repr(e))

    async def play_youtube_query(self, query: str) -> tuple[bool, str]:
        # نغمة تنفيذ الأمر فوراً قبل جلب الأغنية حتى يعرف المستخدم إنه استجاب
        if self.beeps_enabled:
            self._play_audio(CMD_BEEP)
        self.set_status(f"🔍 جاري جلب الأغنية: {query[:60]}...")
        self.is_fetching_music = True
        try:
            stream_url, title, hdrs, err = await asyncio.to_thread(_extract_youtube_audio, query)
        finally:
            self.is_fetching_music = False
        if err or not stream_url:
            print(f"[يوتيوب] خطأ: {err}")
            self.set_status(f"❌ تعذّر تشغيل الأغنية: {err[:120]}")
            return False, err or "فشل البحث في يوتيوب"
        if hdrs.get("_local_file"):
            _cache_put_music(_norm_ar(query.strip()), hdrs["_local_file"], title or query)
        try:
            # إغلاق المحادثة العادية والدخول بوضع الأغاني فقط
            self.convo_open = False
            self.active_users.clear()
            self.turn_woke = False
            self.pending_audio.clear()
            self.allow_music_reply = True
            self.player.start_music(stream_url, title or query, http_headers=hdrs)
            self.current_music_query = query
            self.last_played_title = title or query
            if self.last_played_title not in self.played_history:
                self.played_history.append(self.last_played_title)
                if len(self.played_history) > 12:
                    self.played_history[:] = self.played_history[-12:]
            if not self.vc.is_playing() and self._ensure_dave_ready():
                self.vc.play(self.player)
            print(f"[يوتيوب] جاري تشغيل: {title}")
            self.set_status(f"🎵 جاري تشغيل: {(title or query)[:80]}")
            return True, title or query
        except Exception as e:
            print(f"[يوتيوب] خطأ تشغيل: {e!r}")
            self.player.stop_music()
            return False, str(e)

    def stop_youtube_music(self, clear_queue: bool = True) -> bool:
        was_playing = self.player.is_playing_music()
        self.player.stop_music()
        self.current_music_query = ""
        if clear_queue:
            self.music_queue.clear()
            self.loop_song = False
        if was_playing:
            self._last_music_stopped_at = time.monotonic()
            self.allow_music_reply = True
            if self.beeps_enabled:
                self._play_audio(CLOSE_BEEP)
            print("[يوتيوب] تم إيقاف الأغنية")
            self.set_status("⏹️ تم إيقاف الأغنية")
        return was_playing

    async def enqueue_or_play(self, query: str, force_queue: bool = False) -> tuple[bool, str, bool]:
        """تشغيل الأغنية فوراً أو إضافتها لقائمة الانتظار. يرجع (ok, info, was_queued)."""
        if force_queue and (self.player.is_playing_music() or self.is_fetching_music):
            self.music_queue.append(query)
            pos = len(self.music_queue)
            if self.beeps_enabled:
                self._play_audio(CMD_BEEP)
            self.set_status(f"➕ تمت الإضافة للقائمة (#{pos}): {query[:65]}")
            print(f"[قائمة الأغاني] أضيفت (#{pos}): {query}")
            return True, f"تمت الإضافة لقائمة الانتظار رقم {pos}: {query}", True
        ok, info = await self.play_youtube_query(query)
        return ok, info, False

    async def skip_music(self) -> tuple[bool, str]:
        """تخطي الأغنية الحالية وتشغيل التالية من القائمة."""
        if self.music_queue:
            next_q = self.music_queue.pop(0)
            ok, info = await self.play_youtube_query(next_q)
            if ok:
                return True, info
            return False, info
        was = self.stop_youtube_music(clear_queue=False)
        if was:
            self.set_status("⏭️ تم التخطي — قائمة الانتظار فارغة")
            return True, "تم التخطي وماكو أغاني ثانية بالقائمة."
        return False, "ماكو أغنية تشتغل حالياً."

    async def _suggest_next_song_ai(self, seed_title: str) -> str | None:
        """اقتراح أغنية مشابهة بالذكاء الاصطناعي للراديو التلقائي بدون تكرار الأغاني السابقة."""
        avoid = " | ".join(self.played_history[-10:])
        prompt = (
            f"اقترح اسم أغنية واحدة فقط مشابهة بالجو والفنان لأغنية: ({seed_title}). "
            f"لا تكرر أياً من هذه الأغاني: ({avoid}). "
            "اكتب اسم الفنان واسم الأغنية فقط في سطر واحد بدون أي شرح أو علامات ترقيم أو أرقام."
        )
        txt = await _generate_text_fast(prompt)
        if txt:
            line = txt.splitlines()[0].strip(" -*\"'•")
            if line and len(line) >= 3:
                return line[:100]
        return None

    async def _on_song_finished(self):
        if self.is_fetching_music or not self.vc.is_connected():
            return
        if self.loop_song and self.current_music_query:
            print(f"[تكرار] إعادة تشغيل: {self.current_music_query}")
            await self.play_youtube_query(self.current_music_query)
            return
        if self.music_queue:
            next_q = self.music_queue.pop(0)
            print(f"[قائمة الأغاني] تشغيل التالية تلقائياً: {next_q}")
            await self.play_youtube_query(next_q)
            return
        if self.autoplay and (self.last_played_title or self.current_music_query):
            seed = self.last_played_title or self.current_music_query
            self.set_status("📻 راديو ذكي — جاري اختيار أغنية مشابهة...")
            suggestion = await self._suggest_next_song_ai(seed)
            if suggestion:
                print(f"[راديو-AI] تشغيل تلقائي مقترح: {suggestion}")
                ok, _ = await self.play_youtube_query(suggestion)
                if ok:
                    return
        self.current_music_query = ""
        self.set_status("⏹️ انتهت الأغنية — جاهز للاستماع")

    async def set_translator_mode(self, enabled: bool, target_language: str = "إنجليزي") -> str:
        lang = (target_language or "إنجليزي").strip() if enabled else ""
        self.translator_lang = lang
        if self.beeps_enabled:
            self._play_audio(WAKE_BEEP if lang else CLOSE_BEEP)
        if lang:
            self.set_status(f"🌍 وضع المترجم الفوري شغّال -> {lang}")
            print(f"[مترجم] تم التفعيل إلى: {lang}")
            if self._live_session is not None:
                try:
                    await self._live_session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part(text=f"[تحديث نظام: تم تفعيل وضع المترجم الفوري الآن إلى ({lang}). من هذه اللحظة ترجم كل جملة تسمعها فوراً وانطق الترجمة فقط بلغة ({lang}) بدون مقدمات.]")],
                        ),
                        turn_complete=False,
                    )
                except Exception:
                    pass
            return lang
        else:
            self.set_status("🌍 تم إيقاف وضع المترجم الفوري")
            print("[مترجم] تم الإيقاف")
            if self._live_session is not None:
                try:
                    await self._live_session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part(text="[تحديث نظام: تم إيقاف وضع المترجم الفوري. ارجع لوضع المحادثة الطبيعي.]")],
                        ),
                        turn_complete=False,
                    )
                except Exception:
                    pass
            return ""

    def _flush_pending(self):
        if self.pending_audio:
            for chunk in self.pending_audio:
                self._play_audio(chunk)
            self.pending_audio.clear()

    def open_convo(self, reason: str):
        if not self._wake_active():
            return
        uid, name = self._pick_caller()
        self.turn_woke = True
        self.last_activity = time.monotonic()
        if uid is not None:
            is_new = uid not in self.active_users
            self.active_users[uid] = name
            if self.convo_open and is_new:
                print(f"[محادثة] انضم {name} ({uid}) للمحادثة -> المشاركون: {list(self.active_users.values())}")
        if not self.convo_open:
            self.convo_open = True
            print(f"[محادثة] فتحت محادثة مع {name or '?'} ({uid}) [{reason}]")
            if self.beeps_enabled:
                self._play_audio(WAKE_BEEP)
        self._flush_pending()

    async def run(self):
        try:
            await self._run()
        except asyncio.CancelledError:
            raise
        except BaseException:
            print("!!! VoiceSession crashed:")
            traceback.print_exc()

    def _ensure_dave_ready(self) -> bool:
        conn = getattr(self.vc, "_connection", None)
        ds = getattr(conn, "dave_session", None)
        if ds is None:
            return True
        if getattr(ds, "ready", False):
            return True
        epoch = getattr(ds, "epoch", None) or 0
        if epoch >= 1 and hasattr(ds, "prepare_transition") and hasattr(ds, "execute_transition"):
            proto = getattr(conn, "dave_protocol_version", None) or 1
            try:
                ds.prepare_transition(0, proto)
                ds.execute_transition(0)
                print(f"[dave-patch] forced initial transition -> ready={ds.ready}")
            except Exception as e:
                print(f"[dave-patch] forced transition err: {e!r}")
        return bool(getattr(ds, "ready", False))

    async def _wait_dave_ready(self, timeout: float = 3.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.vc.is_connected():
            if self._ensure_dave_ready():
                return
            await asyncio.sleep(0.1)

    async def on_channel_moved(self, new_channel):
        """إعادة تهيئة الاستماع و DAVE واللوحة وسياق الروم تلقائياً عند انتقال البوت لروم صوتي آخر."""
        if new_channel is None:
            return
        async with self._move_lock:
            if self._last_moved_ch_id == new_channel.id:
                return
            self._last_moved_ch_id = new_channel.id
            print(f"[انتقال روم] البوت انتقل إلى روم جديد: {new_channel.name} ({new_channel.id}) -> إعادة تهيئة الصوت والاستماع...")
            await asyncio.sleep(0.6)
            if not self.vc.is_connected():
                return
            await self._wait_dave_ready(3.0)
            # إعادة ربط مستمع الصوت (DAVE + voice_recv) بالروم الجديد
            try:
                if hasattr(self.vc, "is_listening") and self.vc.is_listening():
                    self.vc.stop_listening()
            except Exception as e:
                print("[انتقال روم] stop_listening err:", repr(e))
            try:
                loop = asyncio.get_running_loop()
                self._sink = GeminiSink(loop, self.queue, self.owner_id, self)
                if voice_recv_dave and hasattr(voice_recv_dave, "listen"):
                    await voice_recv_dave.listen(self.vc, self._sink)
                else:
                    self.vc.listen(self._sink)
                print(f"[انتقال روم] تم تفعيل الاستماع بالروم الجديد: {new_channel.name}")
            except Exception as e:
                print("[انتقال روم] re-listen err:", repr(e))
            # استئناف مشغل الصوت إذا كانت هناك أغنية شغّالة
            if self.player.is_playing_music() and not self.vc.is_playing() and self._ensure_dave_ready():
                try:
                    self.vc.play(self.player)
                except Exception as e:
                    print("[انتقال روم] replay err:", repr(e))
            # تصفير حالة المتحدثين القديمة وتحديث السياق
            with self.speaker_lock:
                self.recent_speakers.clear()
            self.active_users.clear()
            self._last_ai_speaker_uid = None
            self._empty_since = None
            self.last_status_msg = f"🔀 تم الانتقال إلى روم **{new_channel.name}** — جاهز للاستماع"
            # نقل رسالة اللوحة الواحدة للروم الجديد
            if hasattr(new_channel, "send") and self.guild_id is not None:
                old_msg = self.panel_message
                try:
                    new_view = ControlPanelView(self.guild_id)
                    new_emb = new_view.build_embed()
                    new_msg = await new_channel.send(embed=new_emb, view=new_view)
                    self.panel_message = new_msg
                    self.panel_view = new_view
                    if old_msg is not None:
                        try:
                            moved_emb = discord.Embed(
                                title=f"🔀 {self.wake_word} — تم الانتقال",
                                description=f"انتقل البوت ولوحة التحكم إلى روم **{new_channel.name}**.",
                                color=discord.Color.blurple(),
                            )
                            await old_msg.edit(embed=moved_emb, view=None)
                        except Exception:
                            pass
                except Exception as e:
                    print("[انتقال روم] panel move err:", repr(e))
                    self.schedule_panel_refresh()
            else:
                self.schedule_panel_refresh()
            # إعادة اتصال سريعة بـ Gemini Live لتحديث اسم الروم وأعضائه الجدد
            self.reconnect_requested = True

    def get_room_info_dict(self) -> dict:
        ch = getattr(self.vc, "channel", None)
        guild = getattr(self.vc, "guild", None)
        members = []
        if ch is not None:
            members = [m.display_name for m in getattr(ch, "members", []) if not getattr(m, "bot", False)]
        return {
            "server_name": guild.name if guild else "غير معروف",
            "channel_name": ch.name if ch else "غير معروف",
            "members_count": len(members),
            "members": members,
            "conversation_participants": list(self.active_users.values()),
            "current_speaker": self.last_speaker_name or "غير معروف",
        }

    def _room_context_text(self) -> str:
        info = self.get_room_info_dict()
        names = "، ".join(info["members"]) if info["members"] else "لا يوجد أحد حالياً"
        ctx = (
            f"معلومات الروم الصوتي الحالي: السيرفر ({info['server_name']})، "
            f"الروم الصوتي ({info['channel_name']})، "
            f"الأشخاص الصاعدين بالروم ({info['members_count']}): {names}."
        )
        guild = getattr(self.vc, "guild", None)
        if guild:
            cat_names = [c.name for c in guild.categories[:10]]
            role_names = [r.name for r in reversed(guild.roles) if not r.is_default()][:12]
            ctx += (
                f"\nبنية السيرفر: {guild.member_count} عضو، "
                f"{len(guild.text_channels)} روم كتابي، {len(guild.voice_channels)} روم صوتي."
            )
            if cat_names:
                ctx += f" الأقسام: {'، '.join(cat_names)}."
            if role_names:
                ctx += f" الرتب: {'، '.join(role_names)}."
            mem = get_guild_memories(guild.id)
            if mem:
                mem_lines = "; ".join(f"{k}: {', '.join(v)}" for k, v in list(mem.items())[:15])
                ctx += f"\nذاكرة السيرفر عن الأشخاص: {mem_lines}."
            hist = get_convo_history(guild.id)
            if hist:
                ctx += "\nآخر محادثات محفوظة بهذا السيرفر (للاستمرارية):\n- " + "\n- ".join(hist)
        return ctx

    async def _run(self):
        loop = asyncio.get_running_loop()
        await self._wait_dave_ready(3.0)
        print("[1] starting session, connected =", self.vc.is_connected())
        print("[room]", self._room_context_text())
        print("[2] playback will start when Gemini speaks")
        sink = GeminiSink(loop, self.queue, self.owner_id, self)
        self._sink = sink
        if voice_recv_dave and hasattr(voice_recv_dave, "listen"):
            await voice_recv_dave.listen(self.vc, sink)
        else:
            self.vc.listen(sink)
        print("[3] listening started")
        while self.vc.is_connected():
            should_leave = False
            try:
                version, model = COMBOS[self.model_idx % len(COMBOS)]
                print(
                    f"[4] connecting to Gemini Live, model={model}, api={version}, "
                    f"voice={self.voice_name}, style={self.style_key}, search={self.use_search}"
                )
                live_cfg = build_live_config(
                    self._room_context_text(),
                    voice_name=self.voice_name,
                    style_key=self.style_key,
                    use_search=self.use_search,
                    wake_mode=self.wake_mode,
                    wake_word=self.wake_word,
                    translator_lang=self.translator_lang,
                )
                async with CLIENTS[version].aio.live.connect(model=model, config=live_cfg) as session:
                    self._live_session = session
                    self.connected_ok = True
                    print(f"[5] Gemini Live session started with {model} ({version})")
                    if not self.greeted:
                        self.greeted = True
                        self.allow_greeting_audio = True
                        greeting = (
                            f"رحب بالروم بجملة قصيرة جداً بلهجة عراقية وكول انك {self.wake_word} وأي واحد يحتاج شي بس يناديك."
                            if self.wake_word
                            else "رحب بالمستخدم بجملة قصيرة بلهجة عراقية وكله انك جاهز."
                        )
                        await session.send_realtime_input(text=greeting)
                    async with asyncio.TaskGroup() as tg:
                        tg.create_task(self.stats_loop())
                        tg.create_task(self.convo_watchdog())
                        tg.create_task(self.announcement_loop(session))
                        tg.create_task(self.send_loop(session))
                        tg.create_task(self.recv_loop(session))
            except* asyncio.CancelledError:
                self._cancel_timers()
                raise
            except* _LeaveRoom:
                print("[مغادرة] جاري الخروج من الروم الصوتي...")
                self._cancel_timers()
                self.player.stop_music()
                self.player.clear()
                await self.refresh_panel(closed=True)
                try:
                    if self.vc.is_connected():
                        await self.vc.disconnect()
                except Exception as e:
                    print("disconnect error:", repr(e))
                guild = getattr(self.vc, "guild", None)
                if guild:
                    bot.sessions.pop(guild.id, None)
                    bot.session_objs.pop(guild.id, None)
                should_leave = True
            except* _ReconnectConfig:
                self.reconnect_requested = False
                self.pending_audio.clear()
                self.player.clear()
            except* _ConvoClosed:
                self.close_requested = False
                self.turn_woke = False
                self.pending_audio.clear()
                self.recent_input_text = ""
                with self.speaker_lock:
                    self.recent_speakers.clear()
                self.player.clear()
            except* Exception as eg:  # الجلسة تنتهي كل كم دقيقة، نعيد الاتصال
                print("Live session ended:", repr(eg)[:300])
                if not self.connected_ok:
                    if self.use_search:
                        self.use_search = False
                        print("-> retrying without google_search tool")
                    else:
                        self.model_idx += 1  # جرب الموديل التالي
                        print("-> trying next model/api version")
                self.player.clear()
                self._live_session = None
                await asyncio.sleep(1)
            if should_leave:
                return
        self._cancel_timers()
        print("[6] voice client disconnected, session loop ended")

    async def announcement_loop(self, session):
        while True:
            msg = await self.announcements.get()
            self.allow_greeting_audio = True
            try:
                await session.send_realtime_input(text=msg)
            except Exception as e:
                print("announcement err:", repr(e))

    async def convo_watchdog(self):
        while True:
            await asyncio.sleep(0.5)
            # تشغيل الأغنية التالية من القائمة أو تكرار الحالية عند انتهاء الأغنية طبيعياً
            if self.player.consume_natural_end():
                asyncio.create_task(self._on_song_finished())
            # مغادرة تلقائية إذا فرغ الروم الصوتي لمدة 60 ثانية لتوفير رصيد Gemini
            ch = getattr(self.vc, "channel", None)
            if ch is not None and not self.leave_requested:
                humans = [m for m in getattr(ch, "members", []) if not getattr(m, "bot", False)]
                if not humans:
                    if self._empty_since is None:
                        self._empty_since = time.monotonic()
                    elif time.monotonic() - self._empty_since >= 60.0:
                        print("[مغادرة تلقائية] الروم الصوتي فارغ منذ 60 ثانية -> خروج تلقائي")
                        raise _LeaveRoom()
                else:
                    self._empty_since = None
            if self.leave_requested:
                elapsed = time.monotonic() - self.leave_requested_at
                # نعطي البوت فرصة يخلص جملة الوداع (بحد أقصى 4 ثواني) ثم نغادر
                if elapsed >= 4.0 or (elapsed >= 1.2 and not self.vc.is_playing()):
                    raise _LeaveRoom()
                continue
            if self.reconnect_requested and not self.vc.is_playing():
                raise _ReconnectConfig()
            if self.close_requested:
                raise _ConvoClosed()
            if not self._wake_active() or not self.convo_open:
                continue
            if self.vc.is_playing() or self.is_fetching_music or self.is_generating_image:
                self.touch_activity()
                continue
            if time.monotonic() - self.last_activity >= self.convo_timeout:
                print(
                    f"[محادثة] أغلقت المحادثة ({list(self.active_users.values())}) "
                    f"بسبب السكوت ({self.convo_timeout:.0f}ث) -> رجعت لوضع الانتظار"
                )
                if self.beeps_enabled:
                    self._play_audio(CLOSE_BEEP)
                self.convo_open = False
                self.active_users.clear()
                self.last_speaker_id = None
                self.last_speaker_name = ""
                raise _ConvoClosed()

    async def stats_loop(self):
        while True:
            await asyncio.sleep(5)
            self._ensure_dave_ready()
            parts = [f"mic_packets={STATS['mic_packets']}", f"gemini_audio_chunks={STATS['gemini_audio']}"]
            try:
                conn = getattr(self.vc, "_connection", None)
                ds = getattr(conn, "dave_session", None)
                parts.append(
                    "dave_state(session=%s, proto=%s, ready=%s, status=%s, epoch=%s, users=%s)"
                    % (
                        "yes" if ds else "NO",
                        getattr(conn, "dave_protocol_version", None),
                        getattr(ds, "ready", None),
                        getattr(ds, "status", None),
                        getattr(ds, "epoch", None),
                        ds.get_user_ids() if ds else None,
                    )
                )
            except Exception as e:
                parts.append(f"dave_state_error={e!r}")
            if voice_recv_dave:
                try:
                    parts.append(f"dave_counters={voice_recv_dave.summary()}")
                except Exception:
                    pass
            print("[stats] " + " ".join(parts))

    async def send_loop(self, session):
        last_audio = 0.0
        ended = True
        silence = b"\x00" * 640  # 20ms سكوت 16kHz
        while True:
            try:
                chunk = await asyncio.wait_for(self.queue.get(), timeout=0.02)
                # إرسال هوية المتحدث وبصمة صوته بشكل غير حاجز مع حماية من التكرار عند وجود أكثر من شخص
                now_ts = time.monotonic()
                if (now_ts - self._last_ai_speaker_at) >= 1.5 and (
                    ended or (self.last_speaker_id is not None and self.last_speaker_id != self._last_ai_speaker_uid)
                ):
                    asyncio.create_task(self._notify_speaker_to_ai(session))
                last_audio = time.monotonic()
                ended = False
                await session.send_realtime_input(
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )
            except asyncio.TimeoutError:
                if ended:
                    continue
                gap = time.monotonic() - last_audio
                if gap < 0.70:
                    # 700ms سكوت حتى لا تُقطع جملة الشخص أثناء التفكير وتبقى الاستجابة سريعة
                    await session.send_realtime_input(
                        audio=types.Blob(data=silence, mime_type="audio/pcm;rate=16000")
                    )
                else:
                    await session.send_realtime_input(audio_stream_end=True)
                    ended = True

    async def _handle_tool_call(self, fc) -> dict:
        args = dict(getattr(fc, "args", None) or {})
        name = fc.name
        guild = getattr(self.vc, "guild", None)
        caller_uid, caller_name = self._pick_caller()

        # أثناء تشغيل الأغنية: نسمح بأدوات الأغاني + إنشاء الصور الصريحة (بدون إيقاف الأغنية) + المغادرة
        if self.player.is_playing_music() and name not in ("play_youtube", "stop_youtube", "control_music", "generate_image", "leave_voice_channel"):
            return {"status": "ignored", "instruction": "لا تتكلم لأن هناك أغنية مشغّلة حالياً."}

        if name == "leave_voice_channel":
            if self.leave_requested:
                self.allow_greeting_audio = True
                return {"status": "leaving", "instruction": "ودّع المستخدم بجملة عراقية قصيرة جداً مثل مع السلامة."}
            if not self._wake_active() or self.turn_woke or self.convo_open or _matches_wake(self.recent_input_text, self.wake_word):
                if self.request_leave(f"tool:{fc.id}", caller_uid):
                    self.allow_greeting_audio = True
                    return {"status": "leaving", "instruction": "ودّع المستخدم بجملة عراقية قصيرة جداً مثل مع السلامة."}
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن بس المشرف أو اللي دخّلك يگدر يطلعك من الروم."}
            return {"status": "ignored", "instruction": "لا تغادر ولا تتكلم لأن المستخدم لم ينادك."}

        if name == "get_room_info":
            info = self.get_room_info_dict()
            print("[أداة get_room_info]", info)
            return info

        if name == "close_conversation":
            self.request_close_convo("tool")
            return {"status": "closed", "instruction": "تم إغلاق المحادثة، ابقى ساكت."}

        if name == "move_to_channel":
            target_q = _norm_ar(str(args.get("channel_name", "")).strip())
            who = str(args.get("target", "caller")).lower().strip()
            if who not in ("caller", "bot", "both", "member"):
                who = "caller"
            if not guild or not target_q:
                return {"status": "error", "reason": "اسم الروم غير واضح"}
            if not self._is_authorized_to_leave(caller_uid):
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن النقل فقط للمطور أو المشرفين أو اللي صعّدك للروم."}
            vchs = list(guild.voice_channels)
            match = next((c for c in vchs if target_q in _norm_ar(c.name) or _norm_ar(c.name) in target_q), None)
            if not match:
                return {"status": "not_found", "available": [c.name for c in vchs[:15]]}

            def _find_member_by_uid(uid_val: int | None):
                if uid_val is None:
                    return None
                m = guild.get_member(uid_val)
                if m is not None:
                    return m
                ch_cur = getattr(self.vc, "channel", None)
                if ch_cur is not None:
                    return next((x for x in getattr(ch_cur, "members", []) if x.id == uid_val), None)
                return None

            try:
                self._tool_updated_status = True
                if who == "bot":
                    await self.vc.move_to(match)
                    self.set_status(f"🔀 انتقل البوت إلى روم **{match.name}**")
                    print(f"[نقل] تم نقل البوت إلى روم: {match.name}")
                    return {"status": "moved", "target": "bot", "channel": match.name}
                if who == "caller":
                    caller_m = _find_member_by_uid(caller_uid)
                    if caller_m is None or not caller_m.voice:
                        return {"status": "error", "reason": "ما لگيتك داخل روم صوتي حالياً"}
                    await caller_m.move_to(match, reason="طلب نقل صوتي")
                    self.set_status(f"🔀 تم نقل **{caller_m.display_name}** إلى روم **{match.name}**")
                    print(f"[نقل] تم نقل المتحدث {caller_m.display_name} إلى روم: {match.name}")
                    return {"status": "moved", "target": caller_m.display_name, "channel": match.name}
                if who == "both":
                    caller_m = _find_member_by_uid(caller_uid)
                    if caller_m is not None and caller_m.voice:
                        await caller_m.move_to(match, reason="طلب نقل صوتي مع البوت")
                    await self.vc.move_to(match)
                    self.set_status(f"🔀 تم الانتقال سويةً إلى روم **{match.name}**")
                    print(f"[نقل] تم نقل المتحدث والبوت إلى روم: {match.name}")
                    return {"status": "moved", "target": "both", "channel": match.name}
                # who == "member" — نبحث بالروم الحالي أولاً ثم بكل الرومات الصوتية بالسيرفر حتى نگدر نسحب شخص من روم ثاني!
                m_q = _norm_ar(str(args.get("member_name", "")).strip())
                ch_cur = getattr(self.vc, "channel", None)
                cand_members = []
                if ch_cur:
                    cand_members.extend([m for m in getattr(ch_cur, "members", []) if not getattr(m, "bot", False)])
                for vc_ch in vchs:
                    if ch_cur and vc_ch.id == ch_cur.id:
                        continue
                    for m in getattr(vc_ch, "members", []):
                        if not getattr(m, "bot", False) and m not in cand_members:
                            cand_members.append(m)
                target_m = next(
                    (m for m in cand_members if m_q and (m_q in _norm_ar(m.display_name) or m_q in _norm_ar(m.name) or _norm_ar(m.display_name) in m_q)),
                    None,
                )
                if target_m is None:
                    return {"status": "not_found", "available_members": [m.display_name for m in cand_members]}
                await target_m.move_to(match, reason="طلب نقل صوتي من المشرف")
                self.set_status(f"🔀 تم نقل **{target_m.display_name}** إلى روم **{match.name}**")
                print(f"[نقل] تم نقل {target_m.display_name} إلى روم: {match.name}")
                return {"status": "moved", "target": target_m.display_name, "channel": match.name}
            except discord.Forbidden:
                self.set_status("❌ البوت ما عنده صلاحية نقل الأعضاء (Move Members)")
                return {"status": "forbidden", "instruction": "گول للأسف رتبة البوت ما بيها صلاحية نقل الأعضاء بالسيرفر."}
            except Exception as e:
                return {"status": "error", "reason": repr(e)}

        if name == "send_chat_message":
            msg = str(args.get("message", "")).strip()
            if not msg:
                return {"status": "error", "reason": "الرسالة فارغة"}
            self._tool_updated_status = True
            ok = await self._send_text_chat(msg)
            print(f"[شات] sent={ok}: {msg[:80]}")
            return {"status": "sent" if ok else "failed"}

        if name == "remember_user":
            if not guild:
                return {"status": "error"}
            raw_uname = str(args.get("user_name", "")).strip()
            note = str(args.get("note", "")).strip()
            if not note:
                return {"status": "error", "reason": "المعلومة فارغة"}
            target_uid = caller_uid
            save_name = caller_name or raw_uname or "مستخدم"
            ch = getattr(self.vc, "channel", None)
            if ch is not None and raw_uname:
                u_norm = _norm_ar(raw_uname)
                for m in getattr(ch, "members", []):
                    if not getattr(m, "bot", False) and (u_norm in _norm_ar(m.display_name) or _norm_ar(m.display_name) in u_norm):
                        target_uid = m.id
                        save_name = m.display_name
                        break
            notes = remember_fact(guild.id, save_name, note, user_id=target_uid)
            self._tool_updated_status = True
            self._memory_saved_this_turn = True
            self.set_status(f"🧠 حفظت بالذاكرة عن **{save_name}**: {note[:80]}")
            print(f"[ذاكرة] حفظت عن {save_name} (uid={target_uid}): {note}")
            return {"status": "saved", "user_name": save_name, "notes": notes}

        if name == "get_memories":
            mem = get_guild_memories(guild.id) if guild else {}
            user_mem = get_user_memories(caller_uid) if caller_uid is not None else []
            return {"server_memories": mem, "caller_cross_server_memories": user_mem}

        if name == "forget_memory":
            if not guild:
                return {"status": "error"}
            uname = str(args.get("user_name", "")).strip() or caller_name or ""
            kw = str(args.get("keyword", "")).strip()
            removed = forget_fact(guild.id, user_name=uname, keyword=kw, user_id=caller_uid)
            self._tool_updated_status = True
            self.set_status(f"🧹 تم حذف {removed} معلومة من الذاكرة")
            print(f"[ذاكرة] حذفت {removed} معلومة عن {uname} (kw={kw!r})")
            return {"status": "deleted" if removed else "not_found", "removed_count": removed}

        if name == "set_timer":
            secs = int(args.get("seconds", 60))
            lbl = str(args.get("label", "المؤقت"))
            secs, lbl = self._start_timer(secs, lbl)
            print(f"[مؤقت] تم ضبط مؤقت: {lbl} لمدة {secs}ث")
            return {"status": "started", "seconds": secs, "label": lbl}

        if name == "change_bot_settings":
            # تغيير وضع الرد (الكل / المطور فقط) محصور بأوامر البوت ولوحة التحكم فقط
            args.pop("only_owner", None)
            if not self._is_controller(caller_uid):
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن تغيير الإعدادات فقط للمطور أو الشخص اللي صعّدك للروم."}
            return self.apply_settings_update(args, caller_uid=caller_uid)

        if name == "play_youtube":
            # تمييز ذكي: إذا الشخص طلب صورة صراحةً وليس أغنية، نوجّه الذكاء لأداة الصور فوراً
            if _matches_image_trigger(self.recent_input_text) and not _matches_play_trigger(self.recent_input_text):
                print(f"[تمييز صور/أغاني] حوّلت طلب صورة خاطئ من play_youtube إلى generate_image | النص: {self.recent_input_text!r}")
                return {"status": "wrong_tool", "instruction": "المستخدم طلب صورة وليس أغنية! استدعِ أداة generate_image فوراً بدل play_youtube."}
            # أثناء تشغيل أغنية: نسمح بالتشغيل إذا ناداه بالاسم أو استخدم صيغة طلب أغنية (للحماية من كلمات الأغنية المسرّبة)
            if self.player.is_playing_music() and not (
                _matches_play_trigger(self.recent_input_text)
                or _matches_wake(self.recent_input_text, self.wake_word)
            ):
                print(f"[تمييز] تجاهلت تشغيل عشوائي أثناء الأغنية | النص: {self.recent_input_text!r}")
                return {"status": "ignored", "instruction": "تجاهل ولا تتكلم لأن الصوت كان من الأغنية."}
            query = str(args.get("query", "")).strip()
            if not query:
                return {"status": "error", "reason": "اسم الأغنية أو الرابط فارغ"}
            add_to_queue = bool(args.get("add_to_queue", False))
            self._tool_updated_status = True
            ok, title_or_err, was_queued = await self.enqueue_or_play(query, force_queue=add_to_queue)
            if not ok:
                return {"status": "error", "reason": title_or_err}
            if was_queued:
                self.allow_music_reply = True
                return {"status": "queued", "position": len(self.music_queue), "query": query, "instruction": f"گول بجملة قصيرة جداً إنك ضفت ({query}) لقائمة الانتظار رقم {len(self.music_queue)}."}
            return {"status": "playing", "title": title_or_err, "instruction": f"گول بجملة قصيرة جداً إنك شغّلت ({title_or_err})."}

        if name == "stop_youtube":
            self._tool_updated_status = True
            stopped = self.stop_youtube_music(clear_queue=True)
            recently_stopped = (time.monotonic() - self._last_music_stopped_at) < 5.0
            if stopped or recently_stopped:
                self.allow_music_reply = True
                return {"status": "stopped", "instruction": "گول بجملة عراقية قصيرة جداً تم إيقاف الأغنية."}
            return {"status": "not_playing", "instruction": "گول ماكو أغنية تشتغل حالياً."}

        if name == "control_music":
            self._tool_updated_status = True
            action = str(args.get("action", "")).lower().strip()
            if action == "skip":
                self.allow_music_reply = True
                ok, info = await self.skip_music()
                return {"status": "skipped" if ok else "empty", "info": info, "instruction": f"تأكيد قصير جداً: {info}"}
            if action in ("loop_on", "loop_off", "toggle_loop"):
                if action == "loop_on":
                    self.loop_song = True
                elif action == "loop_off":
                    self.loop_song = False
                else:
                    self.loop_song = not self.loop_song
                if self.beeps_enabled:
                    self._play_audio(CMD_BEEP)
                self.allow_music_reply = True
                self.set_status("🔁 تم تفعيل تكرار الأغنية" if self.loop_song else "🔁 تم إيقاف التكرار")
                return {"status": "ok", "loop": self.loop_song, "instruction": "تأكيد قصير جداً بحالة التكرار."}
            if action in ("autoplay_on", "autoplay_off", "toggle_autoplay"):
                if action == "autoplay_on":
                    new_ap = True
                elif action == "autoplay_off":
                    new_ap = False
                else:
                    new_ap = not self.autoplay
                self.apply_settings_update({"autoplay": new_ap}, bypass_auth=True)
                if self.beeps_enabled:
                    self._play_audio(CMD_BEEP)
                self.allow_music_reply = True
                self.set_status("📻 تم تفعيل الراديو التلقائي الذكي" if new_ap else "📻 تم إيقاف الراديو التلقائي")
                return {"status": "ok", "autoplay": new_ap, "instruction": "تأكيد قصير جداً بحالة الراديو التلقائي."}
            if action == "show_queue":
                self.allow_music_reply = True
                return {"status": "ok", "current": self.player.yt_title, "queue": self.music_queue[:10], "loop": self.loop_song}
            if action == "clear_queue":
                self.music_queue.clear()
                self.allow_music_reply = True
                self.set_status("🗑️ تم مسح قائمة الانتظار")
                return {"status": "ok", "instruction": "تأكيد قصير جداً تم مسح القائمة."}
            if not self.player.is_playing_music() and action in ("pause", "resume"):
                return {"status": "not_playing", "instruction": "گول ماكو أغنية تشتغل حالياً."}
            if action == "pause":
                self.player.set_paused(True)
            elif action == "resume":
                self.player.set_paused(False)
            elif action == "volume_up":
                self.player.music_volume = min(1.50, round(self.player.music_volume + 0.20, 2))
            elif action == "volume_down":
                self.player.music_volume = max(0.10, round(self.player.music_volume - 0.20, 2))
            elif action == "set_volume":
                pct = max(10, min(150, int(args.get("volume_percent", 60))))
                self.player.music_volume = round(pct / 100.0, 2)
            else:
                return {"status": "error", "reason": "إجراء غير معروف"}
            if self.beeps_enabled:
                self._play_audio(CMD_BEEP)
            self.allow_music_reply = True
            vol_pct = int(self.player.music_volume * 100)
            if action == "pause":
                self.set_status("⏸️ تم إيقاف الأغنية مؤقتاً")
            elif action == "resume":
                self.set_status("▶️ تم استئناف الأغنية")
            else:
                self.set_status(f"🔊 تم تعديل صوت الأغاني إلى {vol_pct}%")
            print(f"[موسيقى-AI] action={action} vol={vol_pct}% paused={self.player.paused}")
            return {"status": "ok", "action": action, "volume_percent": vol_pct, "instruction": "تأكيد قصير جداً من كلمة أو كلمتين."}

        if name == "set_translator":
            self._tool_updated_status = True
            enabled = bool(args.get("enabled", True))
            lang = str(args.get("target_language", "إنجليزي")).strip() or "إنجليزي"
            active_lang = await self.set_translator_mode(enabled, lang)
            if active_lang:
                return {
                    "status": "enabled",
                    "target_language": active_lang,
                    "instruction": f"گول بجملة قصيرة جداً إن المترجم الفوري شغّال إلى ({active_lang})، وبعدها أي كلام تسمعه ترجمه مباشرة.",
                }
            return {"status": "disabled", "instruction": "گول بجملة قصيرة جداً تم إيقاف المترجم الفوري."}

        if name == "moderate_member":
            self._tool_updated_status = True
            if not self._is_authorized_to_leave(caller_uid):
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن إدارة أعضاء الروم فقط للمطور أو المشرفين."}
            action = str(args.get("action", "")).lower().strip()
            target_q = _norm_ar(str(args.get("member_name", "")).strip())
            ch = getattr(self.vc, "channel", None)
            if not ch or not target_q:
                return {"status": "error", "reason": "اسم الشخص غير واضح"}
            members = [m for m in getattr(ch, "members", []) if not getattr(m, "bot", False)]
            target = next(
                (
                    m for m in members
                    if target_q in _norm_ar(m.display_name)
                    or target_q in _norm_ar(m.name)
                    or _norm_ar(m.display_name) in target_q
                ),
                None,
            )
            if not target:
                return {"status": "not_found", "available": [m.display_name for m in members]}
            if target.id == OWNER_ID:
                return {"status": "denied", "instruction": "گول بابتسامة ما أگدر أسوي هالإجراء على المطور."}
            try:
                if action == "mute":
                    await target.edit(mute=True, reason="أمر صوتي من المشرف/المطور")
                    self.set_status(f"🔇 تم كتم **{target.display_name}** بالروم")
                    print(f"[إدارة] تم كتم {target.display_name}")
                    return {"status": "ok", "action": "muted", "member": target.display_name}
                elif action == "unmute":
                    await target.edit(mute=False, reason="أمر صوتي من المشرف/المطور")
                    self.set_status(f"🔊 تم فك الكتم عن **{target.display_name}**")
                    print(f"[إدارة] تم فك الكتم عن {target.display_name}")
                    return {"status": "ok", "action": "unmuted", "member": target.display_name}
                elif action == "disconnect":
                    await target.move_to(None, reason="أمر صوتي من المشرف/المطور")
                    self.set_status(f"👢 تم فصل **{target.display_name}** من الروم الصوتي")
                    print(f"[إدارة] تم فصل {target.display_name}")
                    return {"status": "ok", "action": "disconnected", "member": target.display_name}
                return {"status": "error", "reason": "إجراء غير معروف"}
            except discord.Forbidden:
                self.set_status("❌ البوت ما عنده صلاحية كتم/نقل الأعضاء بالسيرفر")
                return {"status": "forbidden", "instruction": "گول للأسف رتبة البوت بالسيرفر ما بيها صلاحية كتم أو نقل الأعضاء."}
            except Exception as e:
                return {"status": "error", "reason": repr(e)}

        if name == "generate_image":
            # تمييز ذكي: إذا الشخص طلب أغنية صراحةً وليس صورة، نوجّه الذكاء لأداة الأغاني فوراً
            if _matches_play_trigger(self.recent_input_text) and not _matches_image_trigger(self.recent_input_text):
                print(f"[تمييز صور/أغاني] حوّلت طلب أغنية خاطئ من generate_image إلى play_youtube | النص: {self.recent_input_text!r}")
                return {"status": "wrong_tool", "instruction": "المستخدم طلب تشغيل أغنية وليس صورة! استدعِ أداة play_youtube فوراً بدل generate_image."}
            # أثناء تشغيل أغنية: نسمح بالرسم فقط إذا طلب صورة صراحةً أو نادى البوت (حتى ما ترسم كلمات الأغنية)
            if self.player.is_playing_music() and not (
                _matches_image_trigger(self.recent_input_text)
                or _matches_wake(self.recent_input_text, self.wake_word)
            ):
                print(f"[تمييز] تجاهلت رسم عشوائي أثناء الأغنية | النص: {self.recent_input_text!r}")
                return {"status": "ignored", "instruction": "تجاهل ولا تتكلم لأن الصوت كان من الأغنية."}
            prompt = str(args.get("prompt", "")).strip()
            ar = str(args.get("aspect_ratio", "1:1")).strip() or "1:1"
            if not prompt:
                return {"status": "error", "reason": "وصف الصورة فارغ"}
            self._tool_updated_status = True
            if self.beeps_enabled:
                self._play_audio(CMD_BEEP)
            self.set_status(f"🎨 جاري إنشاء الصورة بالذكاء الاصطناعي: {prompt[:70]}...")
            self.is_generating_image = True
            try:
                img_bytes, mdl_used, err = await _generate_ai_image(prompt, aspect_ratio=ar)
            finally:
                self.is_generating_image = False
            if not img_bytes:
                self.set_status(f"❌ تعذّر إنشاء الصورة: {(err or '')[:100]}")
                return {"status": "error", "reason": err or "فشل إنشاء الصورة"}
            await self.show_generated_image(img_bytes, prompt, mdl_used or "FLUX AI")
            if self.player.is_playing_music():
                self.allow_music_reply = True
            return {
                "status": "ok",
                "model": mdl_used,
                "instruction": "گول بجملة عراقية قصيرة جداً إنك صممت الصورة وعرضتها بالروم.",
            }

        if name == "get_server_overview":
            if not guild:
                return {"status": "error", "reason": "السيرفر غير متاح"}
            snap = _build_server_snapshot(guild)
            print(f"[سيرفر-AI] get_server_overview on {guild.name}: cats={len(snap['categories'])} roles={len(snap['roles'])}")
            return snap

        if name == "manage_server":
            self._tool_updated_status = True
            if not guild:
                return {"status": "error", "reason": "السيرفر غير متاح"}
            is_admin = caller_uid == OWNER_ID
            if not is_admin and caller_uid is not None:
                m_caller = guild.get_member(caller_uid)
                if m_caller is None and getattr(self.vc, "channel", None):
                    m_caller = next((m for m in getattr(self.vc.channel, "members", []) if m.id == caller_uid), None)
                if m_caller is not None and m_caller.guild_permissions.administrator:
                    is_admin = True
            if not is_admin:
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن ترتيب وتعديل السيرفر فقط للمطور أو الأدمن."}

            action = str(args.get("action", "auto")).lower().strip()
            theme = str(args.get("theme", "")).strip()
            item_name = str(args.get("name", "")).strip()
            new_name = str(args.get("new_name", "")).strip()
            role_name = str(args.get("role_name", "")).strip()
            cat_name = str(args.get("category_name", "")).strip()
            color_hex = str(args.get("color_hex", "")).strip()

            if self.beeps_enabled:
                self._play_audio(CMD_BEEP)

            if action == "auto":
                req_txt = theme or item_name or self.recent_input_text.strip()
                self.set_status(f"🧠 جاري تنفيذ أمر السيرفر الذكي: {req_txt[:60]}...")
                self.is_generating_image = True
                try:
                    ok, msg = await _ai_unified_server_command(guild, req_txt, active_vc=getattr(self.vc, "channel", None))
                finally:
                    self.is_generating_image = False
                self.set_status(msg[:450])
                return {"status": "ok" if ok else "error", "summary": msg, "instruction": "بلّغ المستخدم بجملة عراقية قصيرة إنك نفّذت طلبه على السيرفر بالكامل."}

            if action == "smart_edit":
                req_txt = theme or item_name or self.recent_input_text.strip()
                self.set_status(f"🧠 جاري تنفيذ التعديل الذكي على السيرفر: {req_txt[:60]}...")
                self.is_generating_image = True
                try:
                    ok, msg = await _ai_smart_edit_server(guild, req_txt, active_vc=getattr(self.vc, "channel", None))
                finally:
                    self.is_generating_image = False
                self.set_status(msg[:450])
                return {"status": "ok" if ok else "error", "summary": msg, "instruction": "بلّغ المستخدم بجملة عراقية قصيرة إنك نفّذت التعديل المطلوب على السيرفر."}

            if action == "organize":
                self.set_status("🏗️ جاري حذف القديم وإعادة تصميم السيرفر بشكل أنيق...")
                self.is_generating_image = True
                try:
                    ok, msg = await _ai_organize_server(guild, theme=theme, active_vc=getattr(self.vc, "channel", None))
                finally:
                    self.is_generating_image = False
                self.set_status(msg[:450])
                return {"status": "ok" if ok else "error", "summary": msg, "instruction": "بلّغ المستخدم بجملة عراقية قصيرة إنك حذفت القديم وأعدت تصميم السيرفر بشكل أنيق."}

            if action == "build_theme":
                self.set_status(f"🏗️ جاري بناء ثيم السيرفر: {theme[:50]}...")
                self.is_generating_image = True
                try:
                    ok, msg = await _ai_build_server_theme(guild, theme=theme or item_name)
                finally:
                    self.is_generating_image = False
                self.set_status(msg[:450])
                return {"status": "ok" if ok else "error", "summary": msg, "instruction": "بلّغ المستخدم بجملة عراقية قصيرة إنك بنيت ورتّبت أقسام ورومات السيرفر."}

            try:
                if action == "rename_server" and (new_name or item_name):
                    target_n = (new_name or item_name)[:100]
                    await guild.edit(name=target_n, reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"✏️ تم تغيير اسم السيرفر إلى **{target_n}**")
                    return {"status": "ok", "new_server_name": target_n}

                if action in ("give_role", "remove_role") and item_name and role_name:
                    mq = _norm_ar(item_name)
                    rq = _norm_ar(role_name)
                    target_r = next((r for r in guild.roles if not r.is_default() and (rq in _norm_ar(r.name) or _norm_ar(r.name) in rq)), None)
                    if not target_r:
                        return {"status": "not_found", "reason": "ما لگيت هاي الرتبة بالسيرفر"}
                    cand_ms = list(guild.members)
                    for vc_ch in guild.voice_channels:
                        for m in vc_ch.members:
                            if m not in cand_ms:
                                cand_ms.append(m)
                    target_m = next((m for m in cand_ms if not m.bot and (mq in _norm_ar(m.display_name) or mq in _norm_ar(m.name) or _norm_ar(m.display_name) in mq)), None)
                    if not target_m:
                        return {"status": "not_found", "reason": "ما لگيت هذا العضو بالسيرفر"}
                    if action == "give_role":
                        await target_m.add_roles(target_r, reason="أمر صوتي من المطور/الأدمن")
                        self.set_status(f"🏷️ تم إعطاء **{target_m.display_name}** رتبة **{target_r.name}**")
                        return {"status": "ok", "action": "given", "member": target_m.display_name, "role": target_r.name}
                    else:
                        await target_m.remove_roles(target_r, reason="أمر صوتي من المطور/الأدمن")
                        self.set_status(f"🏷️ تم سحب رتبة **{target_r.name}** من **{target_m.display_name}**")
                        return {"status": "ok", "action": "removed", "member": target_m.display_name, "role": target_r.name}
                cat_obj = None
                if cat_name:
                    cn = _norm_ar(cat_name)
                    cat_obj = next((c for c in guild.categories if cn in _norm_ar(c.name) or _norm_ar(c.name) in cn), None)

                if action == "create_category" and item_name:
                    c = await guild.create_category(name=item_name[:90], reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"📁 تم إنشاء قسم: **{c.name}**")
                    return {"status": "ok", "created": c.name}
                if action == "create_text" and item_name:
                    c = await guild.create_text_channel(name=item_name[:90], category=cat_obj, reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"💬 تم إنشاء روم كتابي: **{c.name}**")
                    return {"status": "ok", "created": c.name}
                if action == "create_voice" and item_name:
                    c = await guild.create_voice_channel(name=item_name[:90], category=cat_obj, reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"🎙️ تم إنشاء روم صوتي: **{c.name}**")
                    return {"status": "ok", "created": c.name}
                if action == "create_role" and item_name:
                    r = await guild.create_role(name=item_name[:80], color=_parse_hex_color(color_hex), hoist=True, reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"🏷️ تم إنشاء رتبة: **{r.name}**")
                    return {"status": "ok", "created": r.name}
                if action == "rename_channel" and item_name and new_name:
                    q = _norm_ar(item_name)
                    all_chs = list(guild.categories) + list(guild.text_channels) + list(guild.voice_channels)
                    target_ch = next((c for c in all_chs if q in _norm_ar(c.name) or _norm_ar(c.name) in q), None)
                    if not target_ch:
                        return {"status": "not_found", "reason": "ما لگيت هذا الروم"}
                    old_n = target_ch.name
                    await target_ch.edit(name=new_name[:90], reason="أمر صوتي بالذكاء الاصطناعي")
                    self.set_status(f"✏️ تم تغيير اسم **{old_n}** إلى **{new_name}**")
                    return {"status": "ok", "old": old_n, "new": new_name}
                if action == "delete_channel" and item_name:
                    q = _norm_ar(item_name)
                    all_chs = list(guild.text_channels) + list(guild.voice_channels) + list(guild.categories)
                    target_ch = next((c for c in all_chs if q in _norm_ar(c.name) or _norm_ar(c.name) in q), None)
                    if not target_ch:
                        return {"status": "not_found", "reason": "ما لگيت هذا الروم"}
                    if getattr(self.vc, "channel", None) and target_ch.id == self.vc.channel.id:
                        return {"status": "denied", "instruction": "گول ما أگدر أحذف الروم الصوتي اللي إحنا بيه حالياً."}
                    del_n = target_ch.name
                    await target_ch.delete(reason="أمر صوتي من المطور/الأدمن")
                    self.set_status(f"🗑️ تم حذف روم: **{del_n}**")
                    return {"status": "ok", "deleted": del_n}
                return {"status": "error", "reason": "بيانات الأمر ناقصة"}
            except discord.Forbidden:
                self.set_status("❌ البوت يحتاج صلاحية Administrator أو Manage Channels/Roles")
                return {"status": "forbidden", "instruction": "گول للأسف رتبة البوت ما بيها صلاحية تعديل الرومات أو الرتب بالسيرفر."}
            except Exception as e:
                return {"status": "error", "reason": repr(e)[:150]}

        return {"status": "unknown_tool"}

    async def _auto_extract_memory_ai(self, guild_id: int, uid: int | None, speaker_name: str, user_text: str):
        """مستخرج ذاكرة ذكي بالخلفية: يضمن حفظ أي معلومة شخصية أو طلب حفظ حتى لو نسي الموديل الصوتي استدعاء الأداة."""
        txt = (user_text or "").strip()
        if len(txt) < 6:
            return
        prompt = (
            f"المستخدم ({speaker_name}) گال بالروم الصوتي: «{txt}».\n"
            "هل طلب حفظ معلومة أو ذكر معلومة شخصية ثابتة عن نفسه (مثل اسمه الحقيقي، لقبه، عمره، محافظته، عمله، لعبته/أغنيته/فريقه المفضل)؟\n"
            "- إذا نعم: اكتب المعلومة فقط في سطر واحد مختصر وواضح (مثال: اسمه الحقيقي جبار الشمري).\n"
            "- إذا لا توجد معلومة شخصية للحفظ (مجرد سلام أو سؤال عادي أو أمر أغنية): اكتب NONE فقط."
        )
        raw = await _generate_text_fast(prompt)
        if not raw:
            return
        fact = raw.splitlines()[0].strip(" -*\"'•")
        if not fact or fact.upper() == "NONE" or "NONE" in fact.upper() or len(fact) < 3:
            return
        remember_fact(guild_id, speaker_name or "مستخدم", fact[:140], user_id=uid)
        self.set_status(f"🧠 حفظت بالذاكرة عن **{speaker_name or 'المتحدث'}**: {fact[:80]}")
        print(f"[ذاكرة-AI] حفظ تلقائي عن {speaker_name} (uid={uid}): {fact}")
        if self._live_session is not None:
            await self._notify_speaker_to_ai(self._live_session, force=True)

    async def recv_loop(self, session):
        while True:
            async for response in session.receive():
                if response.tool_call and response.tool_call.function_calls:
                    for fc in response.tool_call.function_calls:
                        resp_payload = await self._handle_tool_call(fc)
                        try:
                            await session.send_tool_response(
                                function_responses=[
                                    types.FunctionResponse(
                                        id=fc.id,
                                        name=fc.name,
                                        response=resp_payload,
                                    )
                                ]
                            )
                        except Exception as e:
                            print("tool_response error:", repr(e))
                sc = response.server_content
                if not sc:
                    continue
                if sc.input_transcription and sc.input_transcription.text:
                    txt = sc.input_transcription.text
                    print("[سمعتك]", txt)
                    self.recent_input_text = (self.recent_input_text + " " + txt)[-200:]
                    # كل الأوامر (موسيقى، صوت، مغادرة، إعدادات، سكوت) ينفذها الذكاء الاصطناعي بالكامل عبر أدواته
                    # هنا نتحقق فقط من النداء بالاسم (wake_word) عندما يكون وضع النداء مفعّل
                    if not self.player.is_playing_music():
                        wake_on = self._wake_active()
                        woke = wake_on and _matches_wake(self.recent_input_text, self.wake_word)
                        if woke:
                            self.open_convo("wake_word")
                if sc.output_transcription and sc.output_transcription.text:
                    if self._turn_allowed():
                        out_txt = sc.output_transcription.text
                        print("[البوت]", out_txt)
                        self._turn_output_text = (self._turn_output_text + " " + out_txt).strip()
                if sc.interrupted:
                    self.player.clear()  # قاطعته، يسكت فوراً
                    self.pending_audio.clear()
                    self._turn_output_text = ""
                if sc.model_turn:
                    allowed = self._turn_allowed()
                    if allowed and self.pending_audio:
                        self._flush_pending()
                    for part in sc.model_turn.parts:
                        if part.inline_data and part.inline_data.data:
                            STATS["gemini_audio"] += 1
                            if allowed:
                                if self.convo_open:
                                    self.touch_activity()
                                self._play_audio(part.inline_data.data)
                            else:
                                # نكتم الصوت إلا إذا تبيّن إن المتكلم من المشاركين أو نادى "علشكا"
                                if len(self.pending_audio) < 50:
                                    self.pending_audio.append(part.inline_data.data)
                if sc.turn_complete:
                    if self.pending_audio and not self._turn_allowed():
                        print(f"[تجاهل] كتمت رد عشوائي | النص: {self.recent_input_text!r} | المتحدث: {self.last_speaker_name!r}")
                    elif self._turn_output_text and self._turn_allowed():
                        if not self._tool_updated_status:
                            self.set_status(f"🗣️ {self._turn_output_text[:350]}")
                        u_said = self.recent_input_text.strip()
                        if self.guild_id and u_said and not self.allow_greeting_audio:
                            spk_uid, spk_name = self._pick_caller()
                            spk_label = spk_name or self.last_speaker_name or "مستخدم"
                            append_convo_history(
                                self.guild_id,
                                spk_label,
                                u_said,
                                self._turn_output_text.strip(),
                            )
                            if not self._memory_saved_this_turn:
                                asyncio.create_task(
                                    self._auto_extract_memory_ai(self.guild_id, spk_uid, spk_label, u_said)
                                )
                    self.pending_audio.clear()
                    self.recent_input_text = ""
                    self._turn_output_text = ""
                    self._tool_updated_status = False
                    self._memory_saved_this_turn = False
                    self.turn_woke = False
                    self.allow_greeting_audio = False
                    self.allow_music_reply = False


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        if os.getenv("ENABLE_PRIVILEGED_INTENTS", "0").strip() == "1":
            intents.members = True
            intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)
        self.sessions: dict[int, asyncio.Task] = {}
        self.session_objs: dict[int, VoiceSession] = {}

    async def setup_hook(self):
        pass

    async def on_ready(self):
        print(f"Logged in as {self.user}")
        for guild in self.guilds:
            try:
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                print(f"Synced {len(synced)} commands to guild: {guild.name} ({guild.id})")
            except Exception as e:
                print(f"Guild sync error ({guild.name}):", repr(e))
        # مسح النسخة العالمية حتى ما تظهر الأوامر مكررة مرتين
        try:
            await self.http.bulk_upsert_global_commands(self.user.id, [])
            print("Cleared duplicate global slash commands")
        except Exception as e:
            print("Global clear error:", repr(e))
        print(f"Bot active in {len(self.guilds)} server(s)")

    async def on_guild_join(self, guild: discord.Guild):
        """مزامنة الأوامر تلقائياً وفورياً عند دخول البوت أي سيرفر جديد."""
        try:
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"[سيرفر جديد] Joined {guild.name} ({guild.id}) -> synced {len(synced)} commands")
        except Exception as e:
            print(f"[سيرفر جديد] Guild sync error ({guild.name}):", repr(e))

    async def on_guild_remove(self, guild: discord.Guild):
        """تنظيف الجلسة الصوتية إذا تم طرد البوت من سيرفر بدون التأثير على باقي السيرفرات."""
        sess = self.session_objs.pop(guild.id, None)
        if sess:
            sess.player.stop_music()
        task = self.sessions.pop(guild.id, None)
        if task and not task.done():
            task.cancel()
        print(f"[سيرفر] Removed from {guild.name} ({guild.id})")

    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        # إذا تم فصل البوت نفسه أو نقله لروم صوتي آخر
        if self.user and member.id == self.user.id:
            if before.channel is not None and after.channel is None:
                sess = self.session_objs.pop(member.guild.id, None)
                if sess:
                    sess.player.stop_music()
                    asyncio.create_task(sess.refresh_panel(closed=True))
                task = self.sessions.pop(member.guild.id, None)
                if task and not task.done():
                    task.cancel()
                print(f"[فصل] تم فصل البوت من روم {before.channel.name} في سيرفر {member.guild.name}")
            elif after.channel is not None and before.channel != after.channel:
                sess = self.session_objs.get(member.guild.id)
                if sess:
                    asyncio.create_task(sess.on_channel_moved(after.channel))
            return
        if member.bot:
            return
        # تسجيل أحداث الصوت في قناة لوق الصوت (دخول / خروج / انتقال / كتم سيرفر)
        try:
            if before.channel is None and after.channel is not None:
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", "🟢 دخول روم صوتي",
                    f"العضو {member.mention} دخل روم **{after.channel.name}**",
                    discord.Color.green(),
                ))
            elif before.channel is not None and after.channel is None:
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", "🔴 خروج من روم صوتي",
                    f"العضو {member.mention} طلع من روم **{before.channel.name}**",
                    discord.Color.red(),
                ))
            elif before.channel is not None and after.channel is not None and before.channel.id != after.channel.id:
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", "🔀 انتقال بين رومات صوتية",
                    f"العضو {member.mention} انتقل من **{before.channel.name}** إلى **{after.channel.name}**",
                    discord.Color.gold(),
                ))
            elif before.mute != after.mute:
                st = "🔇 تم كتمه بالسيرفر (Server Mute)" if after.mute else "🔊 تم فك الكتم عنه"
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", st,
                    f"العضو {member.mention} في روم **{after.channel.name if after.channel else '?'}**",
                    discord.Color.orange(),
                ))
            elif before.deaf != after.deaf:
                st = "🔇 تم إغلاق السماعة عنه (Server Deafen)" if after.deaf else "🎧 تم فك إغلاق السماعة"
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", st,
                    f"العضو {member.mention} في روم **{after.channel.name if after.channel else '?'}**",
                    discord.Color.orange(),
                ))
            elif before.self_stream != after.self_stream:
                st = "📺 بدأ بث شاشة (Stream)" if after.self_stream else "📺 أنهى بث الشاشة"
                asyncio.create_task(_send_server_log(
                    member.guild, "voice", st,
                    f"العضو {member.mention} في روم **{after.channel.name if after.channel else '?'}**",
                    discord.Color.blurple(),
                ))
        except Exception:
            pass
        sess = self.session_objs.get(member.guild.id)
        if not sess or not sess.vc.is_connected():
            return
        bot_ch = getattr(sess.vc, "channel", None)
        if bot_ch is None:
            return
        # ترحيب تلقائي بأي شخص يصعد للروم الصوتي
        if after.channel == bot_ch and before.channel != bot_ch:
            if sess.welcome_enabled and not sess.player.is_playing_music():
                print(f"[ترحيب] صعد {member.display_name} للروم")
                sess.set_status(f"👋 نورت الروم يا **{member.display_name}**!")
                await sess.announcements.put(
                    f"صعد الآن شخص جديد للروم الصوتي اسمه ({member.display_name}). رحّب بيه بجملة عراقية قصيرة ولطيفة جداً."
                )

    async def on_message_delete(self, message: discord.Message):
        if not message.guild or getattr(message.author, "bot", False):
            return
        content = message.content or "*[محتوى غير متاح أو مرفق فقط]*"
        await _send_server_log(
            message.guild, "messages", "🗑️ رسالة محذوفة",
            f"في {message.channel.mention} بواسطة {message.author.mention}",
            discord.Color.red(),
            fields=[("المحتوى", content[:900], False)],
        )

    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if not after.guild or getattr(after.author, "bot", False):
            return
        if before.content == after.content:
            return
        await _send_server_log(
            after.guild, "messages", "✏️ رسالة معدّلة",
            f"في {after.channel.mention} بواسطة {after.author.mention}",
            discord.Color.gold(),
            fields=[
                ("قبل التعديل", (before.content or "—")[:450], False),
                ("بعد التعديل", (after.content or "—")[:450], False),
            ],
        )

    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        actor = await _get_audit_actor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
        await _send_server_log(
            channel.guild, "channels", "🟢 إنشاء روم/قسم جديد",
            f"الاسم: **{channel.name}** (`{channel.type.name}`)",
            discord.Color.green(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        actor = await _get_audit_actor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
        await _send_server_log(
            channel.guild, "channels", "🗑️ حذف روم/قسم",
            f"الاسم: **{channel.name}** (`{channel.type.name}`)",
            discord.Color.red(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        if before.name == after.name:
            return
        actor = await _get_audit_actor(after.guild, discord.AuditLogAction.channel_update, after.id)
        await _send_server_log(
            after.guild, "channels", "✏️ تعديل اسم روم/قسم",
            f"من **{before.name}** إلى **{after.name}**",
            discord.Color.gold(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_guild_role_create(self, role: discord.Role):
        actor = await _get_audit_actor(role.guild, discord.AuditLogAction.role_create, role.id)
        await _send_server_log(
            role.guild, "roles", "🟢 إنشاء رتبة جديدة",
            f"الرتبة: {role.mention} (`{role.name}`)",
            discord.Color.green(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_guild_role_delete(self, role: discord.Role):
        actor = await _get_audit_actor(role.guild, discord.AuditLogAction.role_delete, role.id)
        await _send_server_log(
            role.guild, "roles", "🗑️ حذف رتبة",
            f"الرتبة: **{role.name}**",
            discord.Color.red(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        if before.name == after.name and before.color == after.color:
            return
        actor = await _get_audit_actor(after.guild, discord.AuditLogAction.role_update, after.id)
        await _send_server_log(
            after.guild, "roles", "✏️ تعديل رتبة",
            f"الرتبة: {after.mention} (قبل: `{before.name}` -> بعد: `{after.name}`)",
            discord.Color.gold(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Member):
        actor = await _get_audit_actor(guild, discord.AuditLogAction.ban, user.id)
        await _send_server_log(
            guild, "moderation", "🔨 حظر عضو (Ban)",
            f"العضو: **{user.display_name}** (`{user.id}`)",
            discord.Color.dark_red(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        actor = await _get_audit_actor(guild, discord.AuditLogAction.unban, user.id)
        await _send_server_log(
            guild, "moderation", "🔓 فك حظر عضو (Unban)",
            f"العضو: **{user.display_name}** (`{user.id}`)",
            discord.Color.green(),
            fields=[("بواسطة", actor, True)] if actor else None,
        )

    async def on_member_remove(self, member: discord.Member):
        actor = await _get_audit_actor(member.guild, discord.AuditLogAction.kick, member.id)
        if actor:
            await _send_server_log(
                member.guild, "moderation", "👢 طرد عضو (Kick)",
                f"العضو: **{member.display_name}** (`{member.id}`)",
                discord.Color.red(),
                fields=[("بواسطة", actor, True)],
            )
        else:
            await _send_server_log(
                member.guild, "moderation", "🚪 مغادرة عضو للسيرفر",
                f"العضو: **{member.display_name}** (`{member.id}`)",
                discord.Color.orange(),
            )

    async def on_member_join(self, member: discord.Member):
        await _send_server_log(
            member.guild, "moderation", "👋 انضمام عضو جديد",
            f"العضو: {member.mention} (`{member.id}`)",
            discord.Color.green(),
        )

    async def on_bulk_message_delete(self, messages: list[discord.Message]):
        if not messages or not messages[0].guild:
            return
        ch = messages[0].channel
        await _send_server_log(
            messages[0].guild, "messages", "🧹 مسح جماعي للرسائل",
            f"تم مسح **{len(messages)}** رسالة في {ch.mention}",
            discord.Color.dark_red(),
        )

    async def on_thread_create(self, thread: discord.Thread):
        await _send_server_log(
            thread.guild, "channels", "🧵 إنشاء ثريد جديد",
            f"الثريد: {thread.mention} (`{thread.name}`)",
            discord.Color.green(),
        )

    async def on_thread_delete(self, thread: discord.Thread):
        await _send_server_log(
            thread.guild, "channels", "🗑️ حذف ثريد",
            f"الثريد: **{thread.name}**",
            discord.Color.red(),
        )

    async def on_guild_update(self, before: discord.Guild, after: discord.Guild):
        changes = []
        if before.name != after.name:
            changes.append(("الاسم", f"`{before.name}` -> `{after.name}`", False))
        if before.icon != after.icon:
            changes.append(("صورة السيرفر", "تم تغيير صورة السيرفر 🖼️", False))
        if before.banner != after.banner:
            changes.append(("البانر", "تم تغيير بانر السيرفر", False))
        if not changes:
            return
        actor = await _get_audit_actor(after, discord.AuditLogAction.guild_update)
        if actor:
            changes.append(("بواسطة", actor, True))
        await _send_server_log(
            after, "server", "⚙️ تحديث إعدادات السيرفر",
            f"تم تعديل إعدادات **{after.name}**",
            discord.Color.gold(),
            fields=changes,
        )

    async def on_invite_create(self, invite: discord.Invite):
        if not invite.guild:
            return
        inviter = invite.inviter.mention if invite.inviter else "غير معروف"
        ch_txt = invite.channel.mention if invite.channel else "?"
        await _send_server_log(
            invite.guild, "server", "🔗 إنشاء رابط دعوة",
            f"الرابط: `{invite.code}` إلى {ch_txt}",
            discord.Color.green(),
            fields=[("أنشأه", inviter, True), ("أقصى استخدام", str(invite.max_uses or "غير محدود"), True)],
        )

    async def on_invite_delete(self, invite: discord.Invite):
        if not invite.guild:
            return
        await _send_server_log(
            invite.guild, "server", "🗑️ حذف رابط دعوة",
            f"تم حذف رابط الدعوة `{invite.code}`",
            discord.Color.red(),
        )

    async def on_guild_emojis_update(self, guild: discord.Guild, before: tuple[discord.Emoji, ...], after: tuple[discord.Emoji, ...]):
        added = [str(e) for e in after if e not in before]
        removed = [e.name for e in before if e not in after]
        if not added and not removed:
            return
        fields = []
        if added:
            fields.append(("➕ إيموجي أُضيفت", " ".join(added[:15]), False))
        if removed:
            fields.append(("➖ إيموجي حُذفت", "، ".join(removed[:15]), False))
        await _send_server_log(
            guild, "server", "😀 تحديث إيموجي السيرفر",
            f"تم تعديل إيموجي **{guild.name}**",
            discord.Color.blurple(),
            fields=fields,
        )

    async def on_member_update(self, before: discord.Member, after: discord.Member):
        # 1) تغيير اللقب (Nickname)
        if before.nick != after.nick:
            await _send_server_log(
                after.guild, "moderation", "✏️ تغيير لقب عضو",
                f"العضو: {after.mention}",
                discord.Color.gold(),
                fields=[("اللقب السابق", before.nick or before.name, True), ("اللقب الجديد", after.nick or after.name, True)],
            )
        # 2) التايم آوت (Timeout)
        if before.timed_out_until != after.timed_out_until:
            if after.timed_out_until:
                await _send_server_log(
                    after.guild, "moderation", "⏳ تايم آوت لعضو (Timeout)",
                    f"العضو: {after.mention}",
                    discord.Color.orange(),
                    fields=[("ينتهي في", f"<t:{int(after.timed_out_until.timestamp())}:R>", True)],
                )
            else:
                await _send_server_log(
                    after.guild, "moderation", "✅ فك التايم آوت عن عضو",
                    f"العضو: {after.mention}",
                    discord.Color.green(),
                )
        # 3) تغيير الرتب
        if before.roles == after.roles:
            return
        added = [r.mention for r in after.roles if r not in before.roles]
        removed = [r.mention for r in before.roles if r not in after.roles]
        if not added and not removed:
            return
        fields = []
        if added:
            fields.append(("➕ رتب أُضيفت", " ".join(added), False))
        if removed:
            fields.append(("➖ رتب أُزيلت", " ".join(removed), False))
        await _send_server_log(
            after.guild, "roles", "🎭 تحديث رتب عضو",
            f"العضو: {after.mention}",
            discord.Color.blurple(),
            fields=fields,
        )


bot = Bot()


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    print("Slash command error:", repr(error))
    traceback.print_exception(type(error), error, error.__traceback__)
    msg = f"صار خطأ بتنفيذ الأمر: `{error}`"
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception:
        pass


class PlaySongModal(discord.ui.Modal, title="🎵 تشغيل أو إضافة أغنية"):
    query = discord.ui.TextInput(
        label="اسم الأغنية أو الرابط (تنضاف للقائمة إذا أكو أغنية شغّالة)",
        placeholder="مثال: سيف نبيل عشك موت",
        required=True,
        max_length=150,
    )

    def __init__(self, guild_id: int):
        super().__init__()
        self.guild_id = guild_id

    async def on_submit(self, interaction: discord.Interaction):
        sess = bot.session_objs.get(self.guild_id)
        if not sess:
            return await interaction.response.send_message("البوت مو موجود بروم صوتي حالياً.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        q = str(self.query.value).strip()
        should_queue = sess.player.is_playing_music() or sess.is_fetching_music
        ok, info, was_queued = await sess.enqueue_or_play(q, force_queue=should_queue)
        if ok:
            if was_queued:
                await interaction.followup.send(f"➕ تمت الإضافة للقائمة (#{len(sess.music_queue)}): **{q}** — اضغط ⏭️ للتخطي فوراً.", ephemeral=True)
            else:
                await interaction.followup.send(f"🎵 جاري تشغيل: **{info}**", ephemeral=True)
        else:
            await interaction.followup.send(f"❌ ما گدرت أشغّل الأغنية: `{info}`", ephemeral=True)


class ControlPanelView(discord.ui.View):
    """لوحة تحكم احترافية بأزرار متناسقة لا تنكسر بشات الروم الصوتي."""

    def __init__(self, guild_id: int):
        super().__init__(timeout=None)
        self.guild_id = guild_id
        self._sync_labels()

    def _get_sess(self) -> VoiceSession | None:
        return bot.session_objs.get(self.guild_id)

    def _sync_labels(self):
        cfg = load_bot_settings(guild_id=self.guild_id)
        sess = self._get_sess()
        only_owner = sess.only_owner if sess else bool(cfg.get("only_owner", True))
        wake_word = sess.wake_word if sess else str(cfg.get("wake_word", WAKE_WORD))
        wake_mode = sess.wake_mode if sess else bool(cfg.get("wake_mode", True))
        welcome_on = sess.welcome_enabled if sess else bool(cfg.get("welcome_enabled", True))
        autoplay_on = sess.autoplay if sess else bool(cfg.get("autoplay", False))
        playing = bool(sess and sess.player.is_playing_music())
        is_paused = bool(sess and sess.player.paused)
        loop_on = bool(sess and sess.loop_song)
        has_next = bool(sess and (playing or sess.music_queue))
        trans_lang = sess.translator_lang if sess else ""

        self.btn_pause_yt.emoji = "▶️" if is_paused else "⏸️"
        self.btn_pause_yt.disabled = not playing
        self.btn_skip_yt.disabled = not has_next
        self.btn_stop_yt.disabled = not playing and not bool(sess and sess.music_queue)
        self.btn_loop_yt.style = discord.ButtonStyle.success if loop_on else discord.ButtonStyle.secondary
        self.btn_autoplay.style = discord.ButtonStyle.success if autoplay_on else discord.ButtonStyle.secondary

        self.btn_owner_mode.label = "المطور" if only_owner else "الكل"
        self.btn_owner_mode.emoji = "👑" if only_owner else "👥"
        self.btn_owner_mode.style = discord.ButtonStyle.danger if only_owner else discord.ButtonStyle.success
        self.btn_voice_toggle.label = wake_word

        self.btn_wake_toggle.label = "بالاسم" if wake_mode else "مفتوح"
        self.btn_wake_toggle.style = discord.ButtonStyle.primary if wake_mode else discord.ButtonStyle.secondary
        self.btn_translator.label = trans_lang[:8] if trans_lang else "مترجم"
        self.btn_translator.style = discord.ButtonStyle.success if trans_lang else discord.ButtonStyle.secondary
        self.btn_welcome.style = discord.ButtonStyle.success if welcome_on else discord.ButtonStyle.secondary

    def build_embed(self) -> discord.Embed:
        cfg = load_bot_settings(guild_id=self.guild_id)
        sess = self._get_sess()
        only_owner = sess.only_owner if sess else bool(cfg.get("only_owner", True))
        wake_word = sess.wake_word if sess else str(cfg.get("wake_word", WAKE_WORD))
        voice = sess.voice_name if sess else str(cfg.get("voice", VOICE))
        wake_mode = sess.wake_mode if sess else bool(cfg.get("wake_mode", True))
        welcome_on = sess.welcome_enabled if sess else bool(cfg.get("welcome_enabled", True))
        autoplay_on = sess.autoplay if sess else bool(cfg.get("autoplay", False))
        trans_lang = sess.translator_lang if sess else ""
        vol_pct = int((sess.player.music_volume if sess else 0.60) * 100)
        filled = max(0, min(8, round(vol_pct / 18.75)))
        vol_bar = "▰" * filled + "▱" * (8 - filled)

        ch_name = getattr(getattr(sess, "vc", None), "channel", None)
        ch_label = ch_name.name if ch_name else "الروم الصوتي"

        if sess and sess.player.is_playing_music():
            badges = []
            if sess.loop_song:
                badges.append("🔁 تكرار")
            if autoplay_on:
                badges.append("📻 راديو")
            badge_txt = ("  •  " + " • ".join(badges)) if badges else ""
            if sess.player.paused:
                color = discord.Color.from_rgb(245, 194, 66)
                track_line = f"⏸️ **متوقفة مؤقتاً**{badge_txt}\n`{sess.player.yt_title[:75]}`"
            else:
                color = discord.Color.from_rgb(46, 204, 113)
                track_line = f"▶️ **قيد التشغيل الآن**{badge_txt}\n`{sess.player.yt_title[:75]}`"
        else:
            color = discord.Color.from_rgb(88, 101, 242)
            track_line = "⏹️ لا توجد أغنية مشغّلة حالياً" + ("  •  📻 راديو" if autoplay_on else "")

        music_lines = [track_line, f"🔊 `{vol_bar}` **{vol_pct}%**"]
        if sess and sess.music_queue:
            preview = " • ".join(f"`{i+1}. {q[:22]}`" for i, q in enumerate(sess.music_queue[:3]))
            more = f" (+{len(sess.music_queue) - 3})" if len(sess.music_queue) > 3 else ""
            music_lines.append(f"📋 **القائمة ({len(sess.music_queue)}):** {preview}{more}")

        mode_txt = "👑 المطور فقط" if only_owner else "👥 الجميع"
        wake_txt = "🔒 بالاسم" if wake_mode else "🔓 مفتوح"
        trans_txt = f"🟢 {trans_lang}" if trans_lang else "⚪ مطفي"
        wel_txt = "🟢 شغّال" if welcome_on else "⚪ مطفي"
        ap_txt = "🟢 شغّال" if autoplay_on else "⚪ مطفي"
        settings_block = (
            f"🎭 **{wake_word}** (`{voice}`)  •  {mode_txt}\n"
            f"🎙️ {wake_txt}  •  🌍 {trans_txt}  •  👋 {wel_txt}  •  📻 {ap_txt}"
        )

        status_raw = (sess.last_status_msg if sess else "🟢 جاهز للاستماع...").strip()
        status_block = "\n".join(f"> {line}" for line in status_raw.splitlines()[:4])

        emb = discord.Embed(
            description=f"🟢 متصل في **{ch_label}**",
            color=color,
        )
        icon_url = bot.user.display_avatar.url if bot.user else None
        emb.set_author(name=f"لوحة تحكم {wake_word}", icon_url=icon_url)
        emb.add_field(name="🎵 المشغّل الموسيقي", value="\n".join(music_lines), inline=False)
        emb.add_field(name="⚙️ الإعدادات", value=settings_block, inline=False)
        emb.add_field(name="💬 آخر تحديث", value=status_block, inline=False)
        if sess and sess.last_image_url:
            emb.set_image(url=sess.last_image_url)
        emb.set_footer(text="ALSHKA AI • رسالة حيّة تتحدّث تلقائياً", icon_url=icon_url)
        return emb

    async def _check_auth(self, interaction: discord.Interaction) -> VoiceSession | None:
        sess = self._get_sess()
        if not sess:
            await interaction.response.send_message("البوت مو صاعد بروم صوتي حالياً.", ephemeral=True)
            return None
        if not sess._is_controller(interaction.user.id):
            await interaction.response.send_message("🔒 التحكم فقط للمطور أو الشخص اللي صعّد البوت بالروم.", ephemeral=True)
            return None
        return sess

    # ── الصف الأول: مشغّل الموسيقى (أيقونات أنيقة لا تنكسر بالعرض الضيق) ──
    @discord.ui.button(label="أغنية", emoji="🎵", style=discord.ButtonStyle.success, row=0)
    async def btn_play_yt(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        await interaction.response.send_modal(PlaySongModal(self.guild_id))

    @discord.ui.button(emoji="⏸️", style=discord.ButtonStyle.primary, row=0)
    async def btn_pause_yt(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        if not sess.player.is_playing_music():
            return await interaction.response.send_message("ماكو أغنية تشتغل حالياً.", ephemeral=True)
        sess.player.toggle_pause()
        if sess.beeps_enabled:
            sess._play_audio(CMD_BEEP)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="⏭️", style=discord.ButtonStyle.secondary, row=0)
    async def btn_skip_yt(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        await interaction.response.defer()
        await sess.skip_music()
        self._sync_labels()
        await interaction.edit_original_response(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="⏹️", style=discord.ButtonStyle.danger, row=0)
    async def btn_stop_yt(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        stopped = sess.stop_youtube_music(clear_queue=True)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)
        if not stopped:
            await interaction.followup.send("ماكو أغنية تشتغل حالياً.", ephemeral=True)

    @discord.ui.button(emoji="🔁", style=discord.ButtonStyle.secondary, row=0)
    async def btn_loop_yt(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.loop_song = not sess.loop_song
        if sess.beeps_enabled:
            sess._play_audio(CMD_BEEP)
        sess.last_status_msg = "🔁 تم تفعيل تكرار الأغنية" if sess.loop_song else "🔁 تم إيقاف التكرار"
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    # ── الصف الثاني: الصوت والراديو والشخصية ──
    @discord.ui.button(emoji="🔉", style=discord.ButtonStyle.secondary, row=1)
    async def btn_vol_down(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.player.music_volume = max(0.10, round(sess.player.music_volume - 0.20, 2))
        if sess.beeps_enabled:
            sess._play_audio(CMD_BEEP)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="🔊", style=discord.ButtonStyle.secondary, row=1)
    async def btn_vol_up(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.player.music_volume = min(1.50, round(sess.player.music_volume + 0.20, 2))
        if sess.beeps_enabled:
            sess._play_audio(CMD_BEEP)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="📻", style=discord.ButtonStyle.secondary, row=1)
    async def btn_autoplay(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        new_ap = not sess.autoplay
        sess.apply_settings_update({"autoplay": new_ap}, bypass_auth=True)
        if sess.beeps_enabled:
            sess._play_audio(CMD_BEEP)
        sess.last_status_msg = "📻 تم تفعيل الراديو التلقائي الذكي" if new_ap else "📻 تم إيقاف الراديو التلقائي"
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="🔇", style=discord.ButtonStyle.secondary, row=1)
    async def btn_quiet(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.request_close_convo("panel")
        sess.last_status_msg = "🔇 تم إغلاق المحادثة — وضع الانتظار"
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="علشكا", emoji="🎭", style=discord.ButtonStyle.primary, row=1)
    async def btn_voice_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        is_female = _norm_ar(sess.wake_word) == "اليكسا"
        target_voice = "رجالي" if is_female else "بنت"
        sess.apply_settings_update({"voice": target_voice}, bypass_auth=True)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    # ── الصف الثالث: وضع الرد، النداء، المترجم، الترحيب، والخروج ──
    @discord.ui.button(label="المطور", emoji="👑", style=discord.ButtonStyle.danger, row=2)
    async def btn_owner_mode(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.apply_settings_update({"only_owner": not sess.only_owner}, bypass_auth=True)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="بالاسم", emoji="🎙️", style=discord.ButtonStyle.primary, row=2)
    async def btn_wake_toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.apply_settings_update({"wake_mode": not sess.wake_mode}, bypass_auth=True)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="مترجم", emoji="🌍", style=discord.ButtonStyle.secondary, row=2)
    async def btn_translator(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        await interaction.response.defer()
        if sess.translator_lang:
            await sess.set_translator_mode(False)
        else:
            await sess.set_translator_mode(True, "إنجليزي")
        self._sync_labels()
        await interaction.edit_original_response(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="👋", style=discord.ButtonStyle.success, row=2)
    async def btn_welcome(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.apply_settings_update({"welcome_enabled": not sess.welcome_enabled}, bypass_auth=True)
        self._sync_labels()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(emoji="🚪", style=discord.ButtonStyle.danger, row=2)
    async def btn_leave(self, interaction: discord.Interaction, button: discord.ui.Button):
        sess = await self._check_auth(interaction)
        if not sess:
            return
        sess.player.stop_music()
        sess.request_leave("panel", caller_uid=interaction.user.id)
        await interaction.response.send_message("👋 جاري الخروج من الروم...", ephemeral=True)


@bot.tree.command(name="join", description="ادخل الروم الصوتي وافتح لوحة التحكم")
@app_commands.guild_only()
async def join(interaction: discord.Interaction):
    if not interaction.user.voice or not interaction.user.voice.channel:
        return await interaction.response.send_message("ادخل روم صوتي اول.", ephemeral=True)
    if interaction.guild.voice_client:
        return await interaction.response.send_message("انا موجود بروم هسه.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    vch = interaction.user.voice.channel
    vc = await vch.connect(cls=voice_recv.VoiceRecvClient)
    session = VoiceSession(vc, interaction.user.id, text_channel=interaction.channel)
    session.last_status_msg = f"🟢 دخلت الروم — ناديني بـ **{session.wake_word}**"
    bot.session_objs[interaction.guild.id] = session
    bot.sessions[interaction.guild.id] = asyncio.create_task(session.run())
    view = ControlPanelView(interaction.guild.id)
    emb = view.build_embed()
    # رسالة واحدة فقط بالروم وتتعدّل تلقائياً مع كل الرسائل والأوامر
    panel_msg = None
    try:
        if hasattr(vch, "send"):
            panel_msg = await vch.send(embed=emb, view=view)
    except Exception as e:
        print("panel send in vc err:", repr(e))
    if panel_msg is not None:
        session.panel_message = panel_msg
        session.panel_view = view
        await interaction.followup.send(f"🟢 تم فتح لوحة التحكم في روم **{vch.name}**.", ephemeral=True)
    else:
        panel_msg = await interaction.followup.send(embed=emb, view=view, wait=True)
        session.panel_message = panel_msg
        session.panel_view = view


@bot.tree.command(name="mode", description="تحديد منو يرد عليه البوت (الكل أو المطور فقط)")
@app_commands.guild_only()
@app_commands.choices(
    target=[
        app_commands.Choice(name="👥 الرد على الكل", value="all"),
        app_commands.Choice(name="👑 الرد على المطور/اللي صعّد البوت فقط", value="owner"),
    ]
)
async def reply_mode(interaction: discord.Interaction, target: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    is_allowed = (interaction.user.id == OWNER_ID) or (sess is not None and sess._is_controller(interaction.user.id))
    if not is_allowed:
        return await interaction.response.send_message("🔒 هذا الأمر للمطور أو الشخص اللي صعّد البوت فقط.", ephemeral=True)
    only_owner = target.value == "owner"
    if sess:
        sess.apply_settings_update({"only_owner": only_owner}, bypass_auth=True)
    else:
        save_bot_settings({"only_owner": only_owner}, guild_id=interaction.guild.id)
    msg = "👑 تم تحويل الرد إلى **المطور/اللي صعّد البوت فقط**." if only_owner else "👥 تم تحويل الرد إلى **الجميع**."
    await interaction.response.send_message(msg, ephemeral=True)


@bot.tree.command(name="leave", description="اطلع من الروم الصوتي")
@app_commands.guild_only()
async def leave(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if not vc:
        return await interaction.response.send_message("ما موجود بأي روم.", ephemeral=True)
    sess = bot.session_objs.get(interaction.guild.id)
    if sess and not sess._is_authorized_to_leave(interaction.user.id):
        return await interaction.response.send_message("فقط المشرف أو الشخص اللي دخّلني يگدر يطلعني.", ephemeral=True)
    if sess:
        sess.player.stop_music()
        await sess.refresh_panel(closed=True)
    bot.session_objs.pop(interaction.guild.id, None)
    task = bot.sessions.pop(interaction.guild.id, None)
    if task:
        task.cancel()
    await vc.disconnect()
    await interaction.response.send_message("مع السلامة 👋")


@bot.tree.command(name="voice", description="تغيير صوت علشكا وحفظه لهذا السيرفر")
@app_commands.guild_only()
@app_commands.choices(
    name=[app_commands.Choice(name=v, value=v) for v in AVAILABLE_VOICES]
)
async def change_voice(interaction: discord.Interaction, name: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    is_allowed = (
        interaction.user.id == OWNER_ID
        or (sess is not None and sess._is_controller(interaction.user.id))
        or (isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator)
    )
    if not is_allowed:
        return await interaction.response.send_message("🔒 هذا الأمر للمطور أو اللي صعّد البوت أو المشرفين فقط.", ephemeral=True)
    if sess:
        sess.apply_settings_update({"voice": name.value}, bypass_auth=True)
    else:
        save_bot_settings({"voice": name.value}, guild_id=interaction.guild.id)
    await interaction.response.send_message(f"تم تغيير الصوت وحفظه لهذا السيرفر إلى **{name.value}** 🔊", ephemeral=True)


@bot.tree.command(name="style", description="تغيير لهجة وأسلوب علشكا وحفظه لهذا السيرفر")
@app_commands.guild_only()
@app_commands.choices(
    mode=[app_commands.Choice(name=k, value=k) for k in VOICE_STYLES.keys()]
)
async def change_style(interaction: discord.Interaction, mode: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    is_allowed = (
        interaction.user.id == OWNER_ID
        or (sess is not None and sess._is_controller(interaction.user.id))
        or (isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator)
    )
    if not is_allowed:
        return await interaction.response.send_message("🔒 هذا الأمر للمطور أو اللي صعّد البوت أو المشرفين فقط.", ephemeral=True)
    if sess:
        sess.apply_settings_update({"style": mode.value}, bypass_auth=True)
    else:
        save_bot_settings({"style": mode.value}, guild_id=interaction.guild.id)
    await interaction.response.send_message(f"تم تغيير الأسلوب وحفظه لهذا السيرفر إلى **{mode.value}** 🎭", ephemeral=True)


@bot.tree.command(name="protect", description="تفعيل أو إيقاف حماية المغادرة (فقط المشرفين أو اللي دخّله)")
@app_commands.guild_only()
@app_commands.choices(
    state=[
        app_commands.Choice(name="تفعيل الحماية (المشرفين فقط)", value="on"),
        app_commands.Choice(name="إيقاف الحماية (الكل يگدر يطلعه)", value="off"),
    ]
)
async def protect(interaction: discord.Interaction, state: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    if sess and not sess._is_authorized_to_leave(interaction.user.id):
        return await interaction.response.send_message("هذا الأمر للمشرفين أو اللي دخّل البوت فقط.", ephemeral=True)
    val = state.value == "on"
    if sess:
        sess.apply_settings_update({"admin_only_leave": val}, bypass_auth=True)
    else:
        save_bot_settings({"admin_only_leave": val}, guild_id=interaction.guild.id)
    msg = "تم **تفعيل** حماية المغادرة وحفظها 🔒" if val else "تم **إيقاف** حماية المغادرة وحفظها 🔓"
    await interaction.response.send_message(msg, ephemeral=True)


@bot.tree.command(name="settings", description="عرض إعدادات البوت الحالية لهذا السيرفر")
@app_commands.guild_only()
async def show_settings(interaction: discord.Interaction):
    cfg = load_bot_settings(guild_id=interaction.guild.id)
    lines = [
        f"• **الاسم الحالي:** {cfg.get('wake_word', WAKE_WORD)}",
        f"• **الصوت:** {cfg.get('voice')}",
        f"• **اللهجة/الأسلوب:** {cfg.get('style')}",
        f"• **وضع الرد:** {'المطور/اللي صعّده فقط 👑' if cfg.get('only_owner') else 'الجميع 👥'}",
        f"• **نظام النداء:** {'مفعّل (بالاسم فقط)' if cfg.get('wake_mode') else 'مطفّي (يرد على الكل)'}",
        f"• **الترحيب التلقائي:** {'مفعّل 👋' if cfg.get('welcome_enabled', True) else 'مطفّي'}",
        f"• **مدة السكوت:** {cfg.get('convo_timeout')} ثانية",
        f"• **نغمات التنبيه:** {'مفعّلة' if cfg.get('beeps_enabled') else 'مطفّية'}",
        f"• **حماية المغادرة:** {'للمشرفين فقط 🔒' if cfg.get('admin_only_leave') else 'مفتوحة للكل 🔓'}",
        f"• **السيرفرات المتصل بها البوت حالياً:** {len(bot.session_objs)} / {len(bot.guilds)}",
    ]
    await interaction.response.send_message("⚙️ **إعدادات هذا السيرفر:**\n" + "\n".join(lines), ephemeral=True)


@bot.tree.command(name="memory", description="عرض ذاكرة البوت الدائمة عنك وعن هذا السيرفر")
@app_commands.guild_only()
async def show_memory(interaction: discord.Interaction):
    user_mem = get_user_memories(interaction.user.id)
    mem = get_guild_memories(interaction.guild.id)
    hist = get_convo_history(interaction.guild.id)
    parts: list[str] = []
    if user_mem:
        parts.append("👤 **ذاكرتي الدائمة عنك (عبر كل السيرفرات):**\n• " + "\n• ".join(user_mem[:15]))
    if mem:
        lines = [f"• **{u}**: " + " | ".join(notes) for u, notes in list(mem.items())[:15]]
        parts.append("🏠 **ذاكرة هذا السيرفر:**\n" + "\n".join(lines))
    if hist:
        parts.append(f"💬 **آخر محادثات محفوظة:** {len(hist)} محادثة")
    if not parts:
        return await interaction.response.send_message("ماكو معلومات محفوظة بعد — احجي وياي بالروم وگلي شي عن نفسك وراح أحفظه فوراً! 🧠", ephemeral=True)
    await interaction.response.send_message("🧠 **الذاكرة المحفوظة:**\n\n" + "\n\n".join(parts)[:1950], ephemeral=True)


@bot.tree.command(name="stats", description="لوحة إحصائيات البوت للمطور")
@app_commands.guild_only()
async def bot_stats(interaction: discord.Interaction):
    is_admin = interaction.user.id == OWNER_ID or (
        isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator
    )
    if not is_admin:
        return await interaction.response.send_message("🔒 هذا الأمر للمطور أو المشرفين فقط.", ephemeral=True)

    uptime_sec = int(time.monotonic() - BOT_START_TIME)
    days, rem = divmod(uptime_sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    uptime_parts = []
    if days:
        uptime_parts.append(f"{days} يوم")
    if hours:
        uptime_parts.append(f"{hours} ساعة")
    if mins:
        uptime_parts.append(f"{mins} دقيقة")
    uptime_parts.append(f"{secs} ثانية")
    uptime_str = " و ".join(uptime_parts)

    mem_data = _load_memory()
    users_count = len(mem_data.get("_users", {})) if isinstance(mem_data.get("_users"), dict) else 0
    hist_count = sum(
        len(v) for v in (mem_data.get("_history") or {}).values() if isinstance(v, list)
    )
    guild_mem_count = sum(
        len(v) for k, v in mem_data.items() if k not in ("_users", "_history") and isinstance(v, dict)
    )
    music_active = sum(1 for s in bot.session_objs.values() if s.player.is_playing_music())
    storage_status = (
        f"✅ دائم — Railway Volume (`{_data_dir}`)"
        if _railway_vol
        else f"⚠️ مؤقت (`{_data_dir}`) — اربط Volume على `/data` في Railway"
    )

    active_lines = []
    for gid, s in list(bot.session_objs.items())[:10]:
        g = bot.get_guild(gid)
        ch = getattr(s.vc, "channel", None)
        g_name = g.name if g else str(gid)
        c_name = ch.name if ch else "?"
        tag = "🎵" if s.player.is_playing_music() else "🎙️"
        active_lines.append(f"{tag} **{g_name}** — `{c_name}` ({s.wake_word})")

    emb = discord.Embed(
        title="📊 لوحة إحصائيات البوت",
        color=discord.Color.from_rgb(88, 101, 242),
    )
    icon_url = bot.user.display_avatar.url if bot.user else None
    if icon_url:
        emb.set_thumbnail(url=icon_url)
    emb.add_field(
        name="🌐 السيرفرات والجلسات",
        value=(
            f"• **إجمالي السيرفرات:** {len(bot.guilds)}\n"
            f"• **الرومات النشطة الآن:** {len(bot.session_objs)}\n"
            f"• **جلسات تشغّل أغاني:** {music_active}"
        ),
        inline=False,
    )
    emb.add_field(
        name="🧠 الذاكرة والتخزين",
        value=(
            f"• **أشخاص محفوظين عبر السيرفرات:** {users_count}\n"
            f"• **سجلات ذاكرة السيرفرات:** {guild_mem_count}\n"
            f"• **محادثات محفوظة:** {hist_count}\n"
            f"• **مسار الحفظ:** {storage_status}"
        ),
        inline=False,
    )
    emb.add_field(
        name="⚡ الأداء والتشغيل",
        value=(
            f"• **مدة التشغيل:** {uptime_str}\n"
            f"• **أغاني بالكاش الفوري:** {len(_MUSIC_CACHE)}\n"
            f"• **حزم صوت معالجة:** {STATS['mic_packets']:,} دخل • {STATS['gemini_audio']:,} رد"
        ),
        inline=False,
    )
    if active_lines:
        emb.add_field(name="🔊 الجلسات النشطة حالياً", value="\n".join(active_lines), inline=False)
    emb.set_footer(text="ALSHKA AI • Developer Dashboard", icon_url=icon_url)
    await interaction.response.send_message(embed=emb, ephemeral=True)


@bot.tree.command(name="imagine", description="إنشاء صورة احترافية بالذكاء الاصطناعي بأفضل نموذج")
@app_commands.guild_only()
@app_commands.describe(prompt="اكتب وصف الصورة (بالعربي أو الإنجليزي)", aspect="أبعاد الصورة")
@app_commands.choices(
    aspect=[
        app_commands.Choice(name="مربع (1:1)", value="1:1"),
        app_commands.Choice(name="عريض / خلفية (16:9)", value="16:9"),
        app_commands.Choice(name="طولي / ستوري (9:16)", value="9:16"),
    ]
)
async def imagine_cmd(
    interaction: discord.Interaction,
    prompt: str,
    aspect: app_commands.Choice[str] | None = None,
):
    ar = aspect.value if aspect else "1:1"
    await interaction.response.defer()
    img_bytes, mdl_used, err = await _generate_ai_image(prompt.strip(), aspect_ratio=ar)
    if not img_bytes:
        return await interaction.followup.send(f"❌ ما گدرت أنشئ الصورة حالياً: `{err}`", ephemeral=True)
    fname = "alshka_ai_image.png"
    emb = discord.Embed(
        title="🎨 صورة بالذكاء الاصطناعي",
        description=f"> {prompt[:350]}",
        color=discord.Color.from_rgb(88, 101, 242),
    )
    emb.set_image(url=f"attachment://{fname}")
    icon_url = bot.user.display_avatar.url if bot.user else None
    emb.set_footer(text=f"ALSHKA AI • {mdl_used} • {ar}", icon_url=icon_url)
    await interaction.followup.send(embed=emb, file=discord.File(io.BytesIO(img_bytes), filename=fname))


@bot.tree.command(name="server", description="أمر واحد بالذكاء الاصطناعي لكل شي بالسيرفر (إعادة تصميم، ترتيب، تعديل، ولوقات كاملة)")
@app_commands.guild_only()
@app_commands.describe(request="اكتب أي طلب بالعربي أو العراقي (مثال: رتب السيرفر كامل وامسح القديم وسوي لوقات لكل شي)")
async def server_unified_cmd(
    interaction: discord.Interaction,
    request: str = "رتب السيرفر بالكامل بشكل أنيق وسوي لوقات لكل شي",
):
    is_admin = interaction.user.id == OWNER_ID or (
        isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator
    )
    if not is_admin:
        return await interaction.response.send_message("🔒 هذا الأمر للمطور أو الأدمن فقط.", ephemeral=True)
    await interaction.response.defer(ephemeral=True)
    active_vc = getattr(interaction.guild.voice_client, "channel", None) if interaction.guild.voice_client else None
    ok, summary = await _ai_unified_server_command(interaction.guild, request.strip(), active_vc=active_vc)
    emb = discord.Embed(
        title="🧠 إدارة وترتيب السيرفر بالذكاء الاصطناعي",
        description=f"> {request[:220]}\n\n{summary[:3600]}",
        color=discord.Color.green() if ok else discord.Color.red(),
    )
    emb.set_footer(text="ALSHKA AI • All-in-One Server Architect")
    try:
        await interaction.followup.send(embed=emb, ephemeral=True)
    except Exception:
        pass


try:
    from security_suite import setup_security_suite
    SECURITY_SUITE = setup_security_suite(bot, OWNER_ID, _data_dir, load_bot_settings, save_bot_settings)
    print("[SecuritySuite] Enterprise Server Architect & Security Suite loaded")
except Exception as _sec_e:
    SECURITY_SUITE = None
    print("!!! SecuritySuite load error:", repr(_sec_e))

bot.run(TOKEN)
