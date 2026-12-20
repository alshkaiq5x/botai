import os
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

        if getattr(VoiceConnectionState, "_dave02_patched", False):
            return

        _orig_send_ready = DiscordVoiceWebSocket.send_transition_ready
        _orig_exec = VoiceConnectionState._execute_transition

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

_data_dir = Path(os.getenv("DATA_DIR", "/data" if os.path.isdir("/data") else "."))
MEMORY_FILE = _data_dir / "memory.json"
SETTINGS_FILE = _data_dir / "settings.json"
_MEMORY_LOCK = threading.Lock()
_SETTINGS_LOCK = threading.Lock()

DEFAULT_SETTINGS = {
    "voice": VOICE,
    "style": "عراقي",
    "convo_timeout": CONVO_TIMEOUT,
    "admin_only_leave": ADMIN_ONLY_LEAVE,
    "beeps_enabled": True,
    "wake_mode": bool(WAKE_WORD),
    "wake_word": WAKE_WORD,
    "only_owner": False,
}


def load_bot_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    with _SETTINGS_LOCK:
        try:
            if SETTINGS_FILE.exists():
                saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    cfg.update(saved)
        except Exception as e:
            print("settings load error:", repr(e))
    return cfg


def save_bot_settings(updates: dict) -> dict:
    cfg = load_bot_settings()
    cfg.update(updates)
    with _SETTINGS_LOCK:
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            print("settings save error:", repr(e))
    return cfg


def resolve_voice_name(raw: str | None) -> tuple[str | None, str | None]:
    if not raw:
        return None, None
    s = _norm_ar(str(raw).strip())
    # اختيار الصوت بناءً على الوصف
    v_name = None
    new_name = None
    
    if any(k in s for k in ("بنت", "بنات", "نسائ", "انثي", "انث", "مراه", "امراه", "female", "girl", "woman")):
        new_name = "اليكسا"
        if any(k in s for k in ("ناعم", "هادي", "هادئ", "soft")):
            v_name = "Aoede"
        elif any(k in s for k in ("حيوي", "نشيط", "مرح")):
            v_name = "Zephyr"
        else:
            v_name = "Kore"
    elif any(k in s for k in ("رجال", "رجل", "ولد", "شاب", "ذكر", "male", "boy", "man")):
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


def remember_fact(guild_id: int, user_name: str, note: str) -> list[str]:
    data = _load_memory()
    g = data.setdefault(str(guild_id), {})
    notes = g.setdefault(user_name.strip(), [])
    note = note.strip()
    if note and note not in notes:
        notes.append(note)
        if len(notes) > 10:
            notes[:] = notes[-10:]
    _save_memory(data)
    return notes


def get_guild_memories(guild_id: int) -> dict[str, list[str]]:
    return _load_memory().get(str(guild_id), {})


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
TIMER_BEEP = _make_chime((880.0, 1175.0, 880.0, 1175.0), 0.09, 0.20)  # نغمة انتهاء المؤقت


def build_system_prompt(style_key: str = "عراقي", wake_mode: bool = True, wake_word: str = "علشكا") -> str:
    style_desc = VOICE_STYLES.get(style_key, VOICE_STYLES["عراقي"])
    s = (
        f"انت {wake_word}، صديق ذكي وعفوي تتكلم مثل بشر حقيقي داخل روم صوتي بدسكورد. "
        "عندك شخصية ثابتة باسمك الحالي، ولازم تلتزم باسمك وما تقلد غير شخصيات أو أسماء نهائياً. "
        + style_desc
        + " لا تقرأ رموز او ايموجي. اذا انقاطعت اسكت فوراً. "
        "عندك أدوات ذكية استخدمها عند الحاجة: "
        "1) get_room_info: لمعرفة اسم السيرفر والروم والموجودين حالياً ومنو يتكلم. "
        "2) leave_voice_channel: اذا طلبوا منك المغادرة او الخروج من الروم. "
        "3) close_conversation: اذا كالوا الك اسكت او خلص او كافي حتى تغلق المحادثة وترجع لوضع الانتظار. "
        "4) move_to_channel: اذا طلبوا منك تنتقل لروم صوتي ثاني بالاسم. "
        "5) send_chat_message: اذا طلبوا منك تكتب شي او رابط او كود بالشات النصي. "
        "6) remember_user و get_memories: لحفظ وتذكر معلومات الأشخاص بالسيرفر (اسمهم، لعبتهم المفضلة، لقبهم). "
        "7) set_timer: اذا طلبوا منك تضبط مؤقت او منبه بعد مدة معينة (ثواني او دقايق). "
        "8) update_game_score: لإدارة الألعاب والمسابقات الثقافية وحساب نقاط اللاعبين بالروم. "
        "9) play_youtube: لتشغيل أغنية أو فيديو من يوتيوب مباشرة بالروم الصوتي.)",
        "وعندك أيضاً بحث جوجل المباشر للأخبار والطقس والمباريات والمعلومات الحديثة."
    )
    if wake_word and wake_mode:
        w_norm = _norm_ar(wake_word)
        if w_norm == "اليكسا":
            vars_str = "(اليكسا، اليكسة، أليكسا، Alexa)"
        else:
            vars_str = "(علشكا، علشكه، علشكة)"

        s += (
            f" اسمك هو ({wake_word}) وممكن ينادوك فقط بـ {vars_str}. "
            f"اذا سألك احد عن اسمك كول اسمي {wake_word}. "
            "تعمل بذكاء مثل بشر حقيقي بالروم مع نظام أليكسا: "
            f"1) في وضع الانتظار: لا تتكلم ولا ترد ولا تصدر اي صوت ابداً الا اذا ناداك شخص باسمك {vars_str}. "
            "اذا الناس يحجون بيناتهم بدون ما ينادوك، ابقى ساكت تماماً. "
            f"2) بمجرد ما يناديك شخص باسمك {vars_str}، افتح محادثة وياه وتكلم معه بشكل طبيعي بدون ما يحتاج يعيد اسمك. "
            f"3) اذا أكثر من شخص ناداك باسمك {vars_str} او انضم للحديث معك، تفاعل وياهم كلهم بذكاء مثل بشر حقيقي قاعد ويا أصدقائه — "
            "تجاوب كل واحد على كلامه وتميّز بينهم بلطف وعفوية، واذا صار كلام جانبي مو موجّه الك لا تقاطعهم."
        )
    return s


def _norm_ar(text: str) -> str:
    return text.lower().replace("أ", "ا").replace("إ", "ا").replace("آ", "ا").replace("ة", "ه").replace("ى", "ي")


def _matches_wake(text: str, target: str = "علشكا") -> bool:
    if not target or not text:
        return False
    t = _norm_ar(text)
    t_ns = t.replace(" ", "")
    
    target_norm = _norm_ar(target)
    if target_norm == "اليكسا":
        variants = {"اليكسا", "اليكسه", "alexa"}
    else:
        variants = {"علشكا", "علشكه"}
        
    return any(v in t or v in t_ns for v in variants)


def _matches_leave(text: str) -> bool:
    if not text:
        return False
    t = _norm_ar(text)
    phrases = (
        "غادر",
        "اطلع من الروم",
        "اخرج من الروم",
        "اترك الروم",
        "انزل من الروم",
        "اطلع برا",
        "طلع من الروم",
        "خروج من الروم",
        "leave",
    )
    return any(p in t for p in phrases)


def _matches_stop(text: str) -> bool:
    if not text:
        return False
    t = _norm_ar(text)
    phrases = ("اسكت", "سكت", "خلص", "كافي", "انهاء المحادثه", "اغلق المحادثه", "وقف كلام", "stop")
    return any(p in t for p in phrases)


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
            description="الانتقال إلى روم صوتي آخر بنفس السيرفر حسب اسمه.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "channel_name": types.Schema(type=types.Type.STRING, description="اسم الروم الصوتي المطلوب الانتقال إليه"),
                },
                required=["channel_name"],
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
            description="حفظ معلومة دائمة عن شخص بالسيرفر حتى تتذكرها لاحقاً (مثل اسمه الحقيقي، لعبته المفضلة، لقبه).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "user_name": types.Schema(type=types.Type.STRING, description="اسم الشخص بدسكورد"),
                    "note": types.Schema(type=types.Type.STRING, description="المعلومة المطلوب حفظها عنه"),
                },
                required=["user_name", "note"],
            ),
        ),
        types.FunctionDeclaration(
            name="get_memories",
            description="استرجاع كل المعلومات المحفوظة عن الأشخاص في هذا السيرفر.",
            parameters=types.Schema(type=types.Type.OBJECT, properties={}),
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
            name="update_game_score",
            description="إدارة نقاط المسابقات والألعاب الصوتية الجماعية بالروم (إضافة نقاط، عرض النتائج، أو تصفير).",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "action": types.Schema(type=types.Type.STRING, description="add لإضافة نقاط، show لعرض النقاط، reset لتصفير اللعبة"),
                    "player_name": types.Schema(type=types.Type.STRING, description="اسم اللاعب (مطلوب مع add)"),
                    "points": types.Schema(type=types.Type.INTEGER, description="عدد النقاط المضافة (افتراضي 1)"),
                },
                required=["action"],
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
                    "only_owner": types.Schema(type=types.Type.BOOLEAN, description="true للرد على صاحب البوت فقط، false للرد على جميع الناس"),
                    "use_play_youtube": types.Schema(type=types.Type.BOOLEAN, description="تفعيل أو إيقاف تشغيل الأغاني من يوتيوب"),
                },
            ),
        ),
        types.FunctionDeclaration(
            name="play_youtube",
            description="بحث وتشغيل أغنية أو فيديو من يوتيوب بالروم الصوتي بدون الحاجة للتسجيل أو الكوكيز. يمكنك أن تطلب: \\\"شكلة أغنية [اسم الأغنية]\\\" أو \\\"شكلة أغنية [اسم الفنان]\\\" أو \\\"شكلة فيديو [العنوان]\\\".",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={"query": types.Schema(type=types.Type.STRING, description="اسم الأغنية، الفنان، أو عنوان الفيديو للبحث")},
                required=["query"],
            ),
        ),
    ],
)


def build_live_config(
    room_context: str = "",
    voice_name: str = VOICE,
    style_key: str = "عراقي",
    use_search: bool = True,
    use_play_youtube: bool = False,
    wake_mode: bool = True,
    wake_word: str = "علشكا",
) -> types.LiveConnectConfig:
    sys_text = build_system_prompt(style_key, wake_mode=wake_mode, wake_word=wake_word) + ("\n" + room_context if room_context else "")
    tools = [BOT_TOOLS]
    if use_search:
        tools.append(types.Tool(google_search=types.GoogleSearch()))
    return types.LiveConnectConfig(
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

FRAME_BYTES = 3840  # 20ms من 48kHz ستيريو 16-bit


class PlaybackSource(discord.AudioSource):
    """يشغل صوت Gemini (24kHz مونو) داخل دسكورد (48kHz ستيريو) بشكل مستمر."""

    def __init__(self):
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.empty_reads = 0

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

    def read(self) -> bytes:
        with self.lock:
            if len(self.buf) >= FRAME_BYTES:
                self.empty_reads = 0
                chunk = bytes(self.buf[:FRAME_BYTES])
                del self.buf[:FRAME_BYTES]
                return chunk
            if self.buf:
                self.empty_reads = 0
                chunk = bytes(self.buf) + b"\x00" * (FRAME_BYTES - len(self.buf))
                self.buf.clear()
                return chunk
            self.empty_reads += 1
            if self.empty_reads <= 25:  # نصف ثانية سكوت قبل ما نوقف (يمنع التقطيع)
                return b"\x00" * FRAME_BYTES
        return b""  # يوقف التشغيل، فيختفي المربع الأخضر

    def is_opus(self) -> bool:
        return False


class YouTubePlaybackSource(discord.AudioSource):
    """تشغيل صوت من يوتيوب مباشرة."""

    def __init__(self, query: str):
        self.buf = bytearray()
        self.lock = threading.Lock()
        self.finished = False
        self.query = query
        self.process = None
        self._load_audio()

    def _load_audio(self):
        """تحميل صوت يوتيوب باستخدام yt-dlp."""
        import subprocess
        try:
            # الحصول على أفضل URL صوتي
            cmd = [
                "yt-dlp", "-g", "-f", "bestaudio[height<=720]",
                "--no-warnings", f"ytsearch:{self.query}"
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if result.returncode != 0 or not result.stdout.strip():
                self.finished = True
                return
            url = result.stdout.strip().split('\n')[0]
            # تحميل وتحويل الصوت إلى 48kHz stereo
            ffmpeg_cmd = [
                "ffmpeg", "-ss", "0", "-i", url,
                "-t", "180",  # حد أقصى 3 دقائق
                "-f", "s16le", "-acodec", "pcm_s16le",
                "-ar", "48000", "-ac", "2",
                "-"
            ]
            self.process = subprocess.Popen(
                ffmpeg_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
            )
        except Exception as e:
            self.finished = True

    def push(self, pcm24k: bytes):
        pass

    def read(self) -> bytes:
        with self.lock:
            if self.finished or self.process is None:
                return b""
            try:
                data = self.process.stdout.read(3840)
                if not data:
                    self.finished = True
                    return b""
                return data
            except Exception:
                self.finished = True
                return b""

    def is_opus(self) -> bool:
        return False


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
        if not LISTEN_ALL and user.id != self.owner_id:
            return
        STATS["mic_packets"] += 1
        a = np.frombuffer(data.pcm, dtype=np.int16)
        if a.size < 12:
            return
        mono = a[: a.size // 2 * 2].reshape(-1, 2).astype(np.float32).mean(axis=1)
        mono = mono[: mono.size // 3 * 3].reshape(-1, 3).mean(axis=1)  # 48k -> 16k
        energy = float(np.abs(mono).mean())
        if energy > 150.0:
            self.voice_session.note_speaker(user, energy)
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
        self.owner_id = owner_id
        self.text_channel = text_channel
        self.queue: asyncio.Queue = asyncio.Queue()
        self.announcements: asyncio.Queue[str] = asyncio.Queue()
        self.player = PlaybackSource()
        self.model_idx = 0
        self.connected_ok = False
        cfg = load_bot_settings()
        self.use_search = cfg.get("use_search", True)
        self.use_play_youtube = cfg.get("use_play_youtube", True)
        self.voice_name: str = str(cfg.get("voice", VOICE))
        self.style_key: str = str(cfg.get("style", "عراقي"))
        self.convo_timeout: float = float(cfg.get("convo_timeout", CONVO_TIMEOUT))
        self.admin_only_leave: bool = bool(cfg.get("admin_only_leave", ADMIN_ONLY_LEAVE))
        self.beeps_enabled: bool = bool(cfg.get("beeps_enabled", True))
        self.only_owner: bool = bool(cfg.get("only_owner", False))
        self.wake_word: str = str(cfg.get("wake_word", WAKE_WORD))
        self.wake_mode: bool = bool(cfg.get("wake_mode", bool(WAKE_WORD)))
        self.use_search = cfg.get("use_search", True)
        self.use_play_youtube = cfg.get("use_play_youtube", True)
        self.scores: dict[str, int] = {}
        self.active_timers: list[asyncio.Task] = []
        self.convo_open: bool = False
        self.active_users: dict[int, str] = {}
        self.turn_woke: bool = False
        self.allow_greeting_audio: bool = False
        self.pending_audio: list[bytes] = []
        self.recent_input_text: str = ""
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

    def _is_authorized_to_leave(self, uid: int | None) -> bool:
        if not self.admin_only_leave:
            return True
        if uid is None:
            return False
        if uid == self.owner_id:
            return True
        guild = getattr(self.vc, "guild", None)
        member = guild.get_member(uid) if guild else None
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
        if self.only_owner:
            return True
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

        if args.get("wake_mode") is not None:
            updates["wake_mode"] = bool(args["wake_mode"])
            need_reconnect = True

        if args.get("admin_only_leave") is not None:
            if bypass_auth or self._is_authorized_to_leave(caller_uid):
                updates["admin_only_leave"] = bool(args["admin_only_leave"])
            else:
                denied.append("admin_only_leave")

        if args.get("only_owner") is not None:
            if bypass_auth or caller_uid == self.owner_id:
                updates["only_owner"] = bool(args["only_owner"])
            else:
                denied.append("only_owner")

        if args.get("use_play_youtube") is not None:
            if bypass_auth or caller_uid == self.owner_id:
                updates["use_play_youtube"] = bool(args["use_play_youtube"])
            else:
                denied.append("use_play_youtube")

        saved = save_bot_settings(updates) if updates else load_bot_settings()
        # تطبيق التغييرات على كل جلسات البوت النشطة فوراً
        for sess in list(bot.session_objs.values()):
            sess.voice_name = str(saved.get("voice", VOICE))
            sess.wake_word = str(saved.get("wake_word", WAKE_WORD))
            sess.style_key = str(saved.get("style", "عراقي"))
            sess.convo_timeout = float(saved.get("convo_timeout", CONVO_TIMEOUT))
            sess.admin_only_leave = bool(saved.get("admin_only_leave", ADMIN_ONLY_LEAVE))
            sess.beeps_enabled = bool(saved.get("beeps_enabled", True))
            sess.only_owner = bool(saved.get("only_owner", False))
            sess.wake_mode = bool(saved.get("wake_mode", bool(WAKE_WORD)))
            sess.use_search = saved.get("use_search", True)
            sess.use_play_youtube = saved.get("use_play_youtube", True)
            if need_reconnect:
                sess.reconnect_requested = True
        if updates:
            print(f"[إعدادات البوت] تم الحفظ والتطبيق على كامل البوت: {updates}")
        return {"updated": updates, "denied": denied, "current_settings": saved}

    async def _send_text_chat(self, text: str) -> bool:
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

    def note_speaker(self, user, energy: float = 200.0):
        if self.only_owner and user.id != self.owner_id:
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
        return self.last_speaker_id, self.last_speaker_name

    def touch_activity(self):
        self.last_activity = time.monotonic()

    def _turn_allowed(self) -> bool:
        if not self._wake_active() or self.allow_greeting_audio or self.turn_woke:
            return True
        if not self.convo_open or not self.active_users:
            return False
        uid, _ = self._pick_caller()
        return uid in self.active_users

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
            mem = get_guild_memories(guild.id)
            if mem:
                mem_lines = "; ".join(f"{k}: {', '.join(v)}" for k, v in list(mem.items())[:15])
                ctx += f"\nذاكرة السيرفر عن الأشخاص: {mem_lines}."
        return ctx

    async def _run(self):
        loop = asyncio.get_running_loop()
        await self._wait_dave_ready(3.0)
        print("[1] starting session, connected =", self.vc.is_connected())
        print("[room]", self._room_context_text())
        print("[2] playback will start when Gemini speaks")
        sink = GeminiSink(loop, self.queue, self.owner_id, self)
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
                    use_play_youtube=True,
                    wake_mode=self.wake_mode,
                    wake_word=self.wake_word,
                )
                async with CLIENTS[version].aio.live.connect(model=model, config=live_cfg) as session:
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
                self.player.clear()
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
            if self.vc.is_playing():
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
                last_audio = time.monotonic()
                ended = False
                await session.send_realtime_input(
                    audio=types.Blob(data=chunk, mime_type="audio/pcm;rate=16000")
                )
            except asyncio.TimeoutError:
                if ended:
                    continue
                gap = time.monotonic() - last_audio
                if gap < 1.0:
                    # نكمل نرسل سكوت حتى Gemini يعرف انك خلصت كلام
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

        if name == "leave_voice_channel":
            if not self.wake_word or self.convo_open or _matches_wake(self.recent_input_text, self.wake_word):
                if self.request_leave(f"tool:{fc.id}", caller_uid):
                    return {"status": "leaving", "instruction": "ودّع المستخدم بجملة عراقية قصيرة جداً."}
                return {"status": "denied", "instruction": "اعتذر بلطف وگول إن بس المشرف أو اللي دخّلك يگدر يطلعك من الروم."}
            return {"status": "ignored", "instruction": "لا تغادر ولا تتكلم لأن المستخدم لم ينادك."}

        if name == "get_room_info":
            info = self.get_room_info_dict()
            print("[أداة get_room_info]", info)
            return info

        if name == "close_conversation":
            self.request_close_convo("tool")
            return {"status": "closed"}

        if name == "move_to_channel":
            target_q = _norm_ar(str(args.get("channel_name", "")).strip())
            if not guild or not target_q:
                return {"status": "error", "reason": "اسم الروم غير واضح"}
            if not self._is_authorized_to_leave(caller_uid):
                return {"status": "denied", "reason": "فقط المشرف أو اللي دخّلك يگدر ينقلك لروم ثاني"}
            vchs = list(guild.voice_channels)
            match = next((c for c in vchs if target_q in _norm_ar(c.name) or _norm_ar(c.name) in target_q), None)
            if not match:
                return {"status": "not_found", "available": [c.name for c in vchs[:15]]}
            try:
                await self.vc.move_to(match)
                print(f"[نقل] تم الانتقال إلى روم: {match.name}")
                return {"status": "moved", "channel": match.name}
            except Exception as e:
                return {"status": "error", "reason": repr(e)}

        if name == "send_chat_message":
            msg = str(args.get("message", "")).strip()
            if not msg:
                return {"status": "error", "reason": "الرسالة فارغة"}
            ok = await self._send_text_chat(msg)
            print(f"[شات] sent={ok}: {msg[:80]}")
            return {"status": "sent" if ok else "failed"}

        if name == "remember_user":
            if not guild:
                return {"status": "error"}
            uname = str(args.get("user_name", "")).strip() or caller_name or "مستخدم"
            note = str(args.get("note", "")).strip()
            notes = remember_fact(guild.id, uname, note)
            print(f"[ذاكرة] حفظت عن {uname}: {note}")
            return {"status": "saved", "user_name": uname, "notes": notes}

        if name == "get_memories":
            mem = get_guild_memories(guild.id) if guild else {}
            return {"memories": mem}

        if name == "set_timer":
            secs = int(args.get("seconds", 60))
            lbl = str(args.get("label", "المؤقت"))
            secs, lbl = self._start_timer(secs, lbl)
            print(f"[مؤقت] تم ضبط مؤقت: {lbl} لمدة {secs}ث")
            return {"status": "started", "seconds": secs, "label": lbl}

        if name == "update_game_score":
            action = str(args.get("action", "show")).lower().strip()
            if action == "reset":
                self.scores.clear()
                return {"status": "reset", "scores": {}}
            if action == "add":
                player = str(args.get("player_name", "")).strip() or caller_name or "لاعب"
                pts = int(args.get("points", 1))
                self.scores[player] = self.scores.get(player, 0) + pts
                return {"status": "updated", "player": player, "score": self.scores[player], "scores": self.scores}
            return {"scores": dict(sorted(self.scores.items(), key=lambda kv: kv[1], reverse=True))}

        if name == "change_bot_settings":
            # إذا طلب "رد بس علي" أو "حصر الرد"، نترجمها لـ only_owner=True
            raw_only = args.get("only_owner")
            if raw_only is None:
                txt = _norm_ar(str(args).lower())
                if any(k in txt for k in ("رد بس علي", "بس اني", "فقط اني", "تجاهل الباقين")):
                    args["only_owner"] = True
                elif any(k in txt for k in ("رد على الكل", "الكل يحجون", "اسمع الكل")):
                    args["only_owner"] = False
            return self.apply_settings_update(args, caller_uid=caller_uid)

        if name == "play_youtube":
            query = str(args.get("query", "")).strip()
            if not query:
                return {"status": "error", "reason": "الرابط أو اسم الأغنية فارغ"}
            # تشغيل الأغنية مباشرة
            yt_source = YouTubePlaybackSource(query)
            if yt_source.finished:
                return {"status": "error", "reason": "فشل البحث أو تحميل الأغنية"}
            self.player.clear()
            self.vc.play(yt_source)
            return {"status": "playing", "query": query}

        return {"status": "unknown_tool"}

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
                    wake_on = self._wake_active()
                    woke = wake_on and _matches_wake(self.recent_input_text, self.wake_word)
                    if woke:
                        self.open_convo("wake_word")
                    if (self.convo_open or woke or not wake_on) and _matches_stop(self.recent_input_text):
                        self.request_close_convo("voice_stop")
                        continue
                    if (self.convo_open or woke or not wake_on) and _matches_leave(self.recent_input_text):
                        self.request_leave("voice_text")
                if sc.output_transcription and sc.output_transcription.text:
                    if self._turn_allowed():
                        print("[البوت]", sc.output_transcription.text)
                if sc.interrupted:
                    self.player.clear()  # قاطعته، يسكت فوراً
                    self.pending_audio.clear()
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
                    self.pending_audio.clear()
                    self.recent_input_text = ""
                    self.turn_woke = False
                    self.allow_greeting_audio = False


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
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


@bot.tree.command(name="join", description="ادخل الروم الصوتي وابدأ احجي وياك")
async def join(interaction: discord.Interaction):
    if not interaction.user.voice or not interaction.user.voice.channel:
        return await interaction.response.send_message("ادخل روم صوتي اول.", ephemeral=True)
    if interaction.guild.voice_client:
        return await interaction.response.send_message("انا موجود بروم هسه.", ephemeral=True)
    await interaction.response.defer()
    vc = await interaction.user.voice.channel.connect(cls=voice_recv.VoiceRecvClient)
    session = VoiceSession(vc, interaction.user.id, text_channel=interaction.channel)
    bot.session_objs[interaction.guild.id] = session
    bot.sessions[interaction.guild.id] = asyncio.create_task(session.run())
    await interaction.followup.send("هلا! ناديني بـ **علشكا** وأنا أرد عليك 🎙️")


@bot.tree.command(name="leave", description="اطلع من الروم الصوتي")
async def leave(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if not vc:
        return await interaction.response.send_message("ما موجود بأي روم.", ephemeral=True)
    sess = bot.session_objs.get(interaction.guild.id)
    if sess and not sess._is_authorized_to_leave(interaction.user.id):
        return await interaction.response.send_message("فقط المشرف أو الشخص اللي دخّلني يگدر يطلعني.", ephemeral=True)
    bot.session_objs.pop(interaction.guild.id, None)
    task = bot.sessions.pop(interaction.guild.id, None)
    if task:
        task.cancel()
    await vc.disconnect()
    await interaction.response.send_message("مع السلامة 👋")


@bot.tree.command(name="voice", description="تغيير صوت علشكا وحفظه بكامل البوت")
@app_commands.choices(
    name=[app_commands.Choice(name=v, value=v) for v in AVAILABLE_VOICES]
)
async def change_voice(interaction: discord.Interaction, name: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    if sess:
        sess.apply_settings_update({"voice": name.value}, bypass_auth=True)
    else:
        save_bot_settings({"voice": name.value})
    await interaction.response.send_message(f"تم تغيير الصوت وحفظه بكامل البوت إلى **{name.value}** 🔊")


@bot.tree.command(name="style", description="تغيير لهجة وأسلوب علشكا وحفظه بكامل البوت")
@app_commands.choices(
    mode=[app_commands.Choice(name=k, value=k) for k in VOICE_STYLES.keys()]
)
async def change_style(interaction: discord.Interaction, mode: app_commands.Choice[str]):
    sess = bot.session_objs.get(interaction.guild.id)
    if sess:
        sess.apply_settings_update({"style": mode.value}, bypass_auth=True)
    else:
        save_bot_settings({"style": mode.value})
    await interaction.response.send_message(f"تم تغيير الأسلوب وحفظه بكامل البوت إلى **{mode.value}** 🎭")


@bot.tree.command(name="protect", description="تفعيل أو إيقاف حماية المغادرة (فقط المشرفين أو اللي دخّله)")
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
        save_bot_settings({"admin_only_leave": val})
    msg = "تم **تفعيل** حماية المغادرة وحفظها 🔒" if val else "تم **إيقاف** حماية المغادرة وحفظها 🔓"
    await interaction.response.send_message(msg)


@bot.tree.command(name="settings", description="عرض إعدادات علشكا الحالية المحفوظة")
async def show_settings(interaction: discord.Interaction):
    cfg = load_bot_settings()
    lines = [
        f"• **الصوت:** {cfg.get('voice')}",
        f"• **اللهجة/الأسلوب:** {cfg.get('style')}",
        f"• **نظام النداء (علشكا):** {'مفعّل' if cfg.get('wake_mode') else 'مطفّي (يرد على الكل)'}",
        f"• **مدة السكوت:** {cfg.get('convo_timeout')} ثانية",
        f"• **نغمات التنبيه:** {'مفعّلة' if cfg.get('beeps_enabled') else 'مطفّية'}",
        f"• **حماية المغادرة:** {'للمشرفين فقط 🔒' if cfg.get('admin_only_leave') else 'مفتوحة للكل 🔓'}",
    ]
    await interaction.response.send_message("⚙️ **إعدادات علشكا الحالية:**\n" + "\n".join(lines), ephemeral=True)


@bot.tree.command(name="memory", description="عرض ذاكرة علشكا المحفوظة عن أعضاء السيرفر")
async def show_memory(interaction: discord.Interaction):
    mem = get_guild_memories(interaction.guild.id)
    if not mem:
        return await interaction.response.send_message("ماكو معلومات محفوظة بعد.", ephemeral=True)
    lines = [f"• **{u}**: " + " | ".join(notes) for u, notes in list(mem.items())[:20]]
    await interaction.response.send_message("🧠 **ذاكرة علشكا:**\n" + "\n".join(lines), ephemeral=True)


@bot.tree.command(name="scores", description="عرض نقاط المسابقة الحالية بالروم")
async def show_scores(interaction: discord.Interaction):
    sess = bot.session_objs.get(interaction.guild.id)
    if not sess or not sess.scores:
        return await interaction.response.send_message("ماكو مسابقة أو نقاط حالياً.", ephemeral=True)
    ranked = sorted(sess.scores.items(), key=lambda kv: kv[1], reverse=True)
    lines = [f"{i}. **{p}**: {s} نقطة" for i, (p, s) in enumerate(ranked, 1)]
    await interaction.response.send_message("🏆 **نتائج المسابقة:**\n" + "\n".join(lines))


bot.run(TOKEN)
