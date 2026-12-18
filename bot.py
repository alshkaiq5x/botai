import asyncio
import os
import tempfile
import threading
import time
import wave
import io

import discord
import edge_tts
from discord import sinks
from dotenv import load_dotenv
from groq import Groq

load_dotenv()

if not discord.opus.is_loaded():
    try:
        discord.opus.load_opus("libopus.so.0")
    except Exception as e:
        print(f"opus load error: {e}")

groq = Groq(api_key=os.environ["GROQ_API_KEY"])

TTS_VOICE = "ar-IQ-BasselNeural"  # أو ar-IQ-RanaNeural لصوت بنت
STT_MODEL = "whisper-large-v3"
LLM_MODEL = "llama-3.3-70b-versatile"
SILENCE_GAP = 1.0     # ثواني صمت تعني خلصت جملتك
MIN_SECONDS = 0.6     # أقل مدة كلام تنقبل (يتجاهل الضوضاء)
SAMPLE_RATE = 48000   # ديسكورد: 48kHz، ستيريو، 16-bit

SYSTEM_PROMPT = (
    "أنت بوت صوتي بديسكورد. احچي باللهجة العراقية بشكل ودود وطبيعي. "
    "خلي ردودك قصيرة جداً (جملة أو جملتين) لأنها تنقرا بالصوت. "
    "لا تستخدم إيموجي ولا رموز ولا قوائم ولا markdown."
)

bot = discord.Bot()
sessions = {}  # guild_id -> Session


class Session:
    def __init__(self, vc):
        self.vc = vc
        self.busy = False
        self.active = True
        self.history = []
        self.sink = VADSink(self)


class VADSink(sinks.Sink):
    """يجمع صوت كل شخص، والـ watcher يقطعه عند الصمت."""

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.buffers = {}
        self.last = {}
        self.lock = threading.Lock()

    def write(self, data, user):
        if self.session.busy:
            return
        with self.lock:
            self.buffers.setdefault(user, bytearray()).extend(data)
            self.last[user] = time.monotonic()

    def clear(self):
        with self.lock:
            self.buffers.clear()
            self.last.clear()

    def format_audio(self, audio):
        pass

    def cleanup(self):
        pass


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
    resp = groq.chat.completions.create(
        model=LLM_MODEL,
        messages=[{"role": "system", "content": SYSTEM_PROMPT}, *session.history],
        max_tokens=150,
        temperature=0.7,
    )
    reply = resp.choices[0].message.content.strip()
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


async def handle_utterance(session: Session, pcm: bytes):
    session.busy = True
    try:
        text = await asyncio.to_thread(transcribe, pcm)
        if len(text) < 2:
            return
        print(f"سمعت: {text}")
        reply = await asyncio.to_thread(think, session, text)
        print(f"رديت: {reply}")
        await speak(session, reply)
    except Exception as e:
        print(f"خطأ: {e}")
    finally:
        session.sink.clear()
        session.busy = False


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


async def on_record_done(sink, channel, *args):
    pass


@bot.slash_command(name="join", description="يدخل الروم الصوتي مالتك")
async def join(ctx: discord.ApplicationContext):
    if not ctx.author.voice:
        return await ctx.respond("ادخل روم صوتي أول وبعدين اكتب الأمر.")
    if ctx.guild.id in sessions:
        return await ctx.respond("أني موجود بروم صوتي بالفعل.")
    await ctx.defer()
    vc = await ctx.author.voice.channel.connect()
    session = Session(vc)
    sessions[ctx.guild.id] = session
    vc.start_recording(session.sink, on_record_done, ctx.channel)
    asyncio.create_task(watcher(session))
    await ctx.respond("دخلت! احچي وياي.")


@bot.slash_command(name="leave", description="يطلع من الروم الصوتي")
async def leave(ctx: discord.ApplicationContext):
    session = sessions.pop(ctx.guild.id, None)
    if not session:
        return await ctx.respond("ما أني بأي روم صوتي.")
    session.active = False
    try:
        session.vc.stop_recording()
    except Exception:
        pass
    await session.vc.disconnect()
    await ctx.respond("بالسلامة!")


@bot.event
async def on_ready():
    print(f"شغال كـ {bot.user}")


bot.run(os.environ["DISCORD_TOKEN"])
