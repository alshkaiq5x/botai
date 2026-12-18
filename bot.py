import asyncio
import audioop
import io
import os
import tempfile
import threading
import time
import wave

import davey
import discord
import edge_tts
from discord import app_commands
from discord.ext import commands, voice_recv
from dotenv import load_dotenv
from groq import Groq, NotFoundError, PermissionDeniedError

load_dotenv()

if not discord.opus.is_loaded():
    try:
        discord.opus.load_opus("libopus.so.0")
    except Exception as e:
        print(f"opus load error: {e}")

groq = Groq(api_key=os.environ["GROQ_API_KEY"])

TTS_VOICE = "ar-IQ-BasselNeural"  # أو ar-IQ-RanaNeural لصوت بنت
STT_MODEL = "whisper-large-v3"
LLM_MODELS = [m for m in [
    os.environ.get("LLM_MODEL"),
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "openai/gpt-oss-20b",
] if m]
HALLUCINATIONS = ("ترجمة نانسي", "Amara.org", "اشتركوا في القناة", "شكرا للمشاهدة")
SILENCE_GAP = 1.0     # ثواني صمت تعني خلصت جملتك
MIN_SECONDS = 0.6     # أقل مدة كلام تنقبل
SAMPLE_RATE = 48000   # ديسكورد: 48kHz ستيريو 16-bit

SYSTEM_PROMPT = (
    "أنت بوت صوتي بديسكورد. احچي باللهجة العراقية بشكل ودود وطبيعي. "
    "خلي ردودك قصيرة جداً (جملة أو جملتين) لأنها تنقرا بالصوت. "
    "لا تستخدم إيموجي ولا رموز ولا قوائم ولا markdown."
)

import logging
for _n in ("discord.voice_state", "discord.gateway"):
    logging.getLogger(_n).setLevel(logging.DEBUG)  # لتشخيص DAVE/MLS

bot = commands.Bot(command_prefix="!", intents=discord.Intents.default())
sessions = {}  # guild_id -> Session


class VADSink(voice_recv.AudioSink):
    """يجمع صوت كل شخص، والـ watcher يقطعه عند الصمت."""

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.buffers = {}
        self.last = {}
        self.lock = threading.Lock()
        self.seen = set()

    def wants_opus(self) -> bool:
        return False  # نريد PCM جاهز

    def write(self, user, data):
        if user is None or self.session.busy or not data.pcm:
            return
        if user.id not in self.seen:
            self.seen.add(user.id)
            print(f"وصلني صوت من {user}")
        with self.lock:
            self.buffers.setdefault(user.id, bytearray()).extend(data.pcm)
            self.last[user.id] = time.monotonic()

    def clear(self):
        with self.lock:
            self.buffers.clear()
            self.last.clear()

    def cleanup(self):
        pass


class Session:
    def __init__(self, vc, channel=None):
        self.vc = vc
        self.channel = channel  # روم النص لإرسال الردود والأخطاء
        self.busy = False
        self.active = True
        self.history = []
        self.sink = VADSink(self)


def pcm_to_wav(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def transcribe(pcm: bytes) -> str:
    result = groq.audio.transcriptions.create(
        file=("speech.wav", pcm_to_wav(pcm)),
        model=STT_MODEL,
        language="ar",
        response_format="text",
    )
    return (result if isinstance(result, str) else result.text).strip()


def think(session: Session, text: str) -> str:
    session.history.append({"role": "user", "content": text})
    session.history = session.history[-10:]
    reply = ""
    for model in list(LLM_MODELS):
        try:
            resp = groq.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": SYSTEM_PROMPT}, *session.history],
                max_tokens=600,
                temperature=0.7,
            )
        except (NotFoundError, PermissionDeniedError) as e:
            print(f"موديل {model} غير متاح: {e!r}")
            LLM_MODELS.remove(model)
            continue
        reply = (resp.choices[0].message.content or "").strip()
        if reply:
            break
        print(f"موديل {model} رجّع رد فارغ، أجرب اللي بعده")
    if not reply:
        session.history.pop()
        raise RuntimeError("الموديلات ما رجعت أي رد (أو غير متاحة بحساب Groq)")
    session.history.append({"role": "assistant", "content": reply})
    return reply


async def speak(session: Session, text: str):
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        await edge_tts.Communicate(text, TTS_VOICE).save(path)
        done = asyncio.Event()
        loop = asyncio.get_running_loop()
        session.vc.play(
            discord.FFmpegPCMAudio(path),
            after=lambda e: loop.call_soon_threadsafe(done.set),
        )
        await done.wait()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def post(session: Session, text: str):
    if not session.channel:
        return
    try:
        await session.channel.send(text[:1900])
    except Exception as e:
        print(f"فشل إرسال النص: {e!r}")


async def handle_utterance(session: Session, pcm: bytes):
    session.busy = True
    try:
        rms = audioop.rms(pcm, 2)
        print(f"مقطع صوتي: {len(pcm) / (SAMPLE_RATE * 4):.1f}s rms={rms}")
        if rms < 150:
            return  # صمت/ضجيج، تجنب هلوسة Whisper
        text = await asyncio.to_thread(transcribe, pcm)
        if len(text) < 2 or any(h in text for h in HALLUCINATIONS):
            print(f"تجاهلت نص مشكوك فيه: {text!r}")
            return
        print(f"سمعت: {text}")
        try:
            reply = await asyncio.to_thread(think, session, text)
        except Exception as e:
            print(f"خطأ LLM: {e!r}")
            await post(session, f"🎤 سمعت: {text}\n⚠️ خطأ بالرد: {e}")
            return
        print(f"رديت: {reply}")
        await post(session, f"🎤 {text}\n🤖 {reply}")
        try:
            await speak(session, reply)
        except Exception as e:
            print(f"خطأ صوت: {e!r}")
            await post(session, f"⚠️ فشل الرد الصوتي: {e}")
    except Exception as e:
        print(f"خطأ: {e!r}")
        await post(session, f"⚠️ خطأ: {e}")
    finally:
        session.sink.clear()
        session.busy = False


def patch_dave_transitions():
    """discord.py لا يبلّغ جلسة davey بالانتقالات (prepare/execute) فتبقى ready=False للأبد.
    نبلّغها هنا: بعد commit/welcome نستدعي prepare_transition، والانتقال 0 ينفَّذ فوراً."""
    import struct
    from discord.gateway import DiscordVoiceWebSocket as WS
    from discord.voice_state import VoiceConnectionState as VCS

    orig_binary = WS.received_binary_message
    orig_execute = VCS._execute_transition

    async def received_binary_message(self, msg):
        await orig_binary(self, msg)
        try:
            state = self._connection
            session = state.dave_session
            if session is None or len(msg) < 5 or msg[2] not in (29, 30):
                return
            tid = struct.unpack_from(">H", msg, 3)[0]
            if tid == 0 and not session.ready:
                session.prepare_transition(0, state.dave_protocol_version)
                session.execute_transition(0)
                print(f"DAVE transition 0 executed: ready={session.ready} status={session.status}")
            elif tid != 0:
                session.prepare_transition(tid, state.dave_protocol_version)
        except Exception as e:
            print(f"DAVE transition patch error: {e!r}")

    async def _execute_transition(self, transition_id):
        await orig_execute(self, transition_id)
        try:
            if self.dave_session is not None:
                ok = self.dave_session.execute_transition(transition_id)
                print(f"DAVE transition {transition_id} executed={ok} ready={self.dave_session.ready}")
        except Exception as e:
            print(f"DAVE execute error: {e!r}")

    WS.received_binary_message = received_binary_message
    VCS._execute_transition = _execute_transition


patch_dave_transitions()


OPUS_SILENCE = b"\xf8\xff\xfe"


def enable_dave_decrypt(vc):
    """voice-recv لا يفك تشفير DAVE (E2EE)، نفكه هنا بعد فك تشفير النقل."""
    decryptor = vc._reader.decryptor
    orig = decryptor.decrypt_rtp
    conn = vc._connection

    stats = {"ok": 0, "no_uid": 0, "not_ready": 0, "fail": 0, "plain": 0}

    def report(kind, err=None):
        stats[kind] += 1
        n = sum(stats.values())
        if n == 1 or n % 100 == 0 or (kind == "fail" and stats["fail"] <= 3):
            print(f"DAVE stats: {stats} {err!r}" if err else f"DAVE stats: {stats}")

    def decrypt_rtp(packet):
        data = orig(packet)
        session = getattr(conn, "dave_session", None)
        if not session or not conn.dave_protocol_version:
            report("plain")
            return data
        uid = vc._ssrc_to_id.get(packet.ssrc)
        if uid is None or not session.ready:
            report("no_uid" if uid is None else "not_ready")
            n = stats["no_uid"] + stats["not_ready"]
            if n <= 3 or n % 200 == 0:
                print(
                    f"DAVE skip: uid={uid} ready={session.ready} status={session.status} "
                    f"epoch={session.epoch} users={session.get_user_ids()} proto={conn.dave_protocol_version} ssrcs={dict(vc._ssrc_to_id)} pkt_ssrc={packet.ssrc}"
                )
            return OPUS_SILENCE
        try:
            out = bytes(session.decrypt(uid, davey.MediaType.audio, data))
            report("ok")
            return out
        except Exception as e:
            report("fail", e)
            return OPUS_SILENCE

    decryptor.decrypt_rtp = decrypt_rtp


async def watcher(session: Session):
    sink = session.sink
    min_bytes = int(SAMPLE_RATE * 2 * 2 * MIN_SECONDS)
    while session.active:
        await asyncio.sleep(0.25)
        now = time.monotonic()
        ready = []
        with sink.lock:
            for uid, last in list(sink.last.items()):
                if now - last > SILENCE_GAP:
                    ready.append(bytes(sink.buffers.pop(uid, b"")))
                    del sink.last[uid]
        for pcm in ready:
            if session.busy or len(pcm) < min_bytes:
                continue
            await handle_utterance(session, pcm)


async def clear_stale_voice(guild):
    """بعد إعادة تشغيل البوت يبقى ديسكورد شايف البوت بالروم؛ نطلعه قبل الدخول من جديد."""
    if guild and guild.me and guild.me.voice and guild.voice_client is None:
        print("stale voice state: leaving first")
        await guild.change_voice_state(channel=None)
        await asyncio.sleep(2)


@bot.tree.command(name="join", description="يدخل الروم الصوتي مالتك")
async def join(interaction: discord.Interaction):
    voice = getattr(interaction.user, "voice", None)
    if not voice or not voice.channel:
        return await interaction.response.send_message("ادخل روم صوتي أول وبعدين اكتب الأمر.")
    if interaction.guild_id in sessions:
        return await interaction.response.send_message("أني موجود بروم صوتي بالفعل.")
    await interaction.response.defer()
    try:
        await clear_stale_voice(interaction.guild)
        vc = await voice.channel.connect(cls=voice_recv.VoiceRecvClient)
        session = Session(vc, interaction.channel)
        vc.listen(session.sink)
        enable_dave_decrypt(vc)
        sessions[interaction.guild_id] = session
        ds = getattr(vc._connection, "dave_session", None)
        for _ in range(20):
            if ds is None or ds.ready:
                break
            await asyncio.sleep(0.25)
            ds = getattr(vc._connection, "dave_session", None)
        print(f"DAVE after join: proto={vc._connection.dave_protocol_version} "
              f"ready={getattr(ds, 'ready', None)} status={getattr(ds, 'status', None)}")
        asyncio.create_task(watcher(session))
    except Exception as e:
        print(f"join error: {e!r}")
        return await interaction.followup.send(f"فشل الدخول: {e}")
    await interaction.followup.send("دخلت! احچي وياي.")


@bot.tree.command(name="leave", description="يطلع من الروم الصوتي")
async def leave(interaction: discord.Interaction):
    session = sessions.pop(interaction.guild_id, None)
    if not session:
        return await interaction.response.send_message("ما أني بأي روم صوتي.")
    session.active = False
    try:
        session.vc.stop_listening()
    except Exception:
        pass
    await session.vc.disconnect()
    await interaction.response.send_message("بالسلامة!")


@bot.event
async def setup_hook():
    await bot.tree.sync()


@bot.event
async def on_ready():
    print(f"شغال كـ {bot.user}")
    for g in bot.guilds:
        try:
            await clear_stale_voice(g)
        except Exception as e:
            print(f"stale cleanup error: {e!r}")


bot.run(os.environ["DISCORD_TOKEN"])
