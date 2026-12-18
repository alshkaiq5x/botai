require("dotenv").config();
const {
  Client, GatewayIntentBits, Events, REST, Routes, SlashCommandBuilder,
} = require("discord.js");
const {
  joinVoiceChannel, getVoiceConnection, createAudioPlayer, createAudioResource,
  entersState, EndBehaviorType, StreamType, VoiceConnectionStatus, AudioPlayerStatus,
} = require("@discordjs/voice");
const prism = require("prism-media");
const fs = require("fs");
const path = require("path");
const { spawn } = require("child_process");
const Groq = require("groq-sdk");
const { MsEdgeTTS, OUTPUT_FORMAT } = require("msedge-tts");

// DAVE (E2EE) handshake and per-packet decrypt are done inside @discordjs/voice.

const TTS_VOICE = process.env.TTS_VOICE || "ar-IQ-BasselNeural"; // أو ar-IQ-RanaNeural
const STT_MODELS = [
  process.env.STT_MODEL,
  "whisper-large-v3-turbo",
  "whisper-large-v3",
].filter(Boolean);
const sttCooldownUntil = new Map(); // model -> timestamp ms
const LLM_MODELS = [
  process.env.LLM_MODEL,
  "openai/gpt-oss-120b",
  "llama-3.3-70b-versatile",
  "qwen/qwen3-32b",
  "meta-llama/llama-4-scout-17b-16e-instruct",
  "openai/gpt-oss-20b",
  "llama-3.1-8b-instant",
].filter(Boolean);
const HALLUCINATIONS = ["ترجمة نانسي", "Amara.org", "اشتركوا في القناة", "شكرا للمشاهدة"];
const SILENCE_MS = 1000;      // صمت يعني خلصت جملتك
const MIN_SECONDS = 0.7;      // أقل مدة كلام تنقبل
const MAX_SECONDS = 20;       // أقصى طول مقطع
const MIN_RMS = 180;          // متوسط المقطع
const FRAME_RMS = 400;        // إطار واحد يُعد كلام          // أقل من هذا = صمت/ضجيج
const MIN_LOUD_FRAMES = 8;    // أقل عدد إطارات كلام فعلي (~160ms) لتجنب استهلاك الحد على طقات المايك
const RATE = 48000, CHANNELS = 2;
const SYSTEM_PROMPT =
  "أنت بوت صوتي بديسكورد. احچي باللهجة العراقية بشكل ودود وطبيعي. " +
  "خلي ردودك قصيرة جداً (جملة أو جملتين) لأنها تنقرا بالصوت. " +
  "لا تستخدم إيموجي ولا رموز ولا قوائم ولا markdown. " +
  "ترد على كل شخص باسمه وتتعامل وياه حسب اللي تعرفه عنه. " +
  "إذا ذكر الشخص معلومة ثابتة عن نفسه (اسمه، شغله، هواياته، شنو يحب) أضف بآخر ردك سطر بهذا الشكل بالضبط: [[حفظ: المعلومة]] وبدون ما تقراه بالرد. " +
  "إذا ناداك المتكلم أو طلب منك إنك أنت تنزل أو تطلع أو تغادر الروم الصوتي، ودّعه بجملة قصيرة وأضف بآخر ردك: [[خروج]] بدون ما تقراها (أما إذا هو يودعك لأنه هو طالع فلا تضيفها).";

// على Railway نستخدم مسار الـ volume تلقائياً حتى تبقى الذاكرة بعد كل نشر
const DATA_DIR = process.env.DATA_DIR || process.env.RAILWAY_VOLUME_MOUNT_PATH || path.join(__dirname, "data");
const DATA_FILE = path.join(DATA_DIR, "people.json");
// GuildMembers intent (privileged) لازم فقط لجلب اسم عضو مو موجود بالكاش.
// لازم تفعيله من Discord Developer Portal قبل تشغيله وإلا login يفشل.
const USE_MEMBER_INTENT = process.env.GUILD_MEMBERS_INTENT === "1";
const YT_RE = /^https?:\/\/(www\.|m\.|music\.)?(youtube\.com|youtu\.be)\/\S+$/i;
let people = {};
try { people = JSON.parse(fs.readFileSync(DATA_FILE, "utf8")); } catch {}
function savePeople() {
  try {
    fs.mkdirSync(path.dirname(DATA_FILE), { recursive: true });
    fs.writeFileSync(DATA_FILE, JSON.stringify(people, null, 1));
  } catch (e) { console.log(`save people failed: ${e.message}`); }
}
async function getPerson(session, userId) {
  let p = people[userId] || (people[userId] = { name: userId, notes: [], talks: 0 });
  // الكاش يكفي لأن GuildVoiceStates يخزّن أعضاء الروم الصوتي.
  // fetch يحتاج GuildMembers intent، فنحاوله فقط إذا مفعّل.
  const cached = session.guild.members.cache.get(userId);
  if (cached) p.name = cached.displayName;
  else if (USE_MEMBER_INTENT) {
    try {
      const m = await session.guild.members.fetch(userId);
      p.name = m.displayName;
    } catch {}
  }
  return p;
}
function roomNames(session) {
  // session.channel قناة نصية وما عدها members؛ لازم القناة الصوتية.
  const ch = session.guild.channels.cache.get(session.channelId);
  return [...(ch?.members?.values() || [])].filter((m) => !m.user.bot).map((m) => m.displayName);
}
function normAr(s) {
  return s
    .replace(/[\u064B-\u065F\u0670\u0640]/g, "")
    .replace(/[أإآ]/g, "ا")
    .replace(/ة/g, "ه")
    .replace(/[.,،!؟?;:"'()[\]{}\-_]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}
function escRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }
function botNames(session) {
  const raw = [
    "بوت", "البوت", "بوتي", "يابوت", "يبوت", "روبوت",
    client.user?.username,
    client.user?.globalName,
    session.guild.members.me?.displayName,
  ];
  const set = new Set();
  for (const r of raw) {
    if (!r) continue;
    const n = normAr(r);
    if (n.length >= 2) set.add(escRe(n));
    for (const part of n.split(" ")) {
      if (part.length >= 3) set.add(escRe(part));
    }
  }
  return [...set];
}
function isLeaveCommand(session, text) {
  const t = normAr(text);
  if (!t) return false;
  // استثناء النفي أو الأسئلة أو الكلام عن النفس ("شلون انزل لعبة"، "راح انزل"، "بوت لا تنزل")
  if (/(?:^|\s)(?:لا|مو|ما|لحد|شلون|كيف|وين|ليش|متى|يمتى|اريد|راح|رح|خل|خلي|جاي|كاعد|دا)\s+(?:انزل|تنزل|نزل|اطلع|تطلع|غادر|تغادر|افصل|تفصل)(?:\s|$)/.test(t)) {
    return false;
  }
  const names = botNames(session).join("|");
  const verb = "(?:انزل|تنزل|نزل|اطلع|تطلع|غادر|تغادر|افصل|تفصل)";
  const pre = "(?:يا|يلا|هاي|هلو|اسمع|اقول|اكول|حبيبي|عيني|كافي|بلا\\s+زحمه|مشكور|شكرا)";
  const tail = "(?:من\\s+(?:الروم|القناه|الصوت|الاتصال|المكالمه)|بره|برا|هسه|يلا|شويه|عيني|حبيبي|بلا\\s+زحمه|مشكور|شكرا)";

  // 1) مناداة البوت + أمر النزول/الخروج ("يا بوت انزل"، "بوت اطلع من الروم"، "انزل يا بوت")
  const calledBefore = new RegExp(
    `^(?:${pre}\\s+)*(?:${names})\\s+(?:(?:${pre}|تقدر|تكدر)\\s+)*${verb}(?:\\s+${tail})*$`, "i"
  );
  const calledAfter = new RegExp(
    `^(?:${pre}\\s+)*${verb}(?:\\s+${tail})*\\s+(?:يا\\s+)?(?:${names})(?:\\s+${tail})*$`, "i"
  );
  if (calledBefore.test(t) || calledAfter.test(t)) return true;

  // 2) أمر صريح بمغادرة الروم ("انزل من الروم"، "اطلع من القناة")
  const explicitRoom = new RegExp(
    `^(?:${pre}\\s+)*${verb}\\s+من\\s+(?:الروم|القناه|الصوت|الاتصال|المكالمه)(?:\\s+${tail})*$`, "i"
  );
  if (explicitRoom.test(t)) return true;

  // 3) إذا المتكلم وحده ويا البوت بالروم وگال مباشرة "انزل" / "اطلع" / "غادر"
  if (roomNames(session).length <= 1) {
    const solo = new RegExp(`^(?:${pre}\\s+)*${verb}(?:\\s+${tail})*$`, "i");
    if (solo.test(t)) return true;
  }
  return false;
}

const { DISCORD_TOKEN, GROQ_API_KEY } = process.env;
if (!DISCORD_TOKEN || !GROQ_API_KEY) {
  console.error("Missing DISCORD_TOKEN or GROQ_API_KEY");
  process.exit(1);
}

const groq = new Groq({ apiKey: GROQ_API_KEY });
const client = new Client({
  intents: [
    GatewayIntentBits.Guilds,
    GatewayIntentBits.GuildVoiceStates,
    ...(USE_MEMBER_INTENT ? [GatewayIntentBits.GuildMembers] : []),
  ],
});
const sessions = new Map(); // guildId -> session
const joining = new Set();  // guildId -> جاري الدخول (نمنع سباق /join المزدوج)

function pcmToWav(pcm) {
  const h = Buffer.alloc(44);
  h.write("RIFF", 0); h.writeUInt32LE(36 + pcm.length, 4); h.write("WAVE", 8);
  h.write("fmt ", 12); h.writeUInt32LE(16, 16); h.writeUInt16LE(1, 20);
  h.writeUInt16LE(CHANNELS, 22); h.writeUInt32LE(RATE, 24);
  h.writeUInt32LE(RATE * CHANNELS * 2, 28); h.writeUInt16LE(CHANNELS * 2, 32);
  h.writeUInt16LE(16, 34); h.write("data", 36); h.writeUInt32LE(pcm.length, 40);
  return Buffer.concat([h, pcm]);
}

function rms(pcm) {
  const n = Math.floor(pcm.length / 2);
  if (!n) return 0;
  let sum = 0;
  for (let i = 0; i < n; i++) { const s = pcm.readInt16LE(i * 2); sum += s * s; }
  return Math.sqrt(sum / n);
}

function parseRetryMs(e) {
  const h = e?.headers?.get?.("retry-after") ?? e?.headers?.["retry-after"];
  if (h && !Number.isNaN(Number(h))) return Math.max(5_000, Number(h) * 1000);
  const msg = String(e?.message || "");
  const m = msg.match(/try again in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?/i);
  if (m && (m[1] || m[2] || m[3])) {
    const ms = ((Number(m[1]) || 0) * 3600 + (Number(m[2]) || 0) * 60 + (Number(m[3]) || 0)) * 1000;
    if (ms > 0) return Math.max(5_000, Math.ceil(ms));
  }
  return 60_000;
}

function formatWait(ms) {
  const sec = Math.ceil(ms / 1000);
  if (sec < 60) return `${sec} ثانية`;
  const mins = Math.ceil(sec / 60);
  if (mins < 60) return `${mins} دقيقة`;
  const hrs = Math.floor(mins / 60);
  const rem = mins % 60;
  return rem ? `${hrs} ساعة و${rem} دقيقة` : `${hrs} ساعة`;
}

async function transcribe(pcm) {
  const now = Date.now();
  const models = [...new Set(STT_MODELS)];
  const ready = models.filter((m) => (sttCooldownUntil.get(m) || 0) <= now);
  if (!ready.length) {
    const nextAt = Math.min(...models.map((m) => sttCooldownUntil.get(m) || now));
    const err = new Error("STT rate limited");
    err.code = "STT_RATE_LIMIT";
    err.retryAfterMs = Math.max(1000, nextAt - now);
    throw err;
  }
  const wav = pcmToWav(pcm);
  let lastErr = null;
  for (const model of ready) {
    try {
      const file = await Groq.toFile(wav, "speech.wav", { type: "audio/wav" });
      const r = await groq.audio.transcriptions.create({
        file, model, language: "ar", response_format: "text",
      });
      return (typeof r === "string" ? r : r.text || "").trim();
    } catch (e) {
      lastErr = e;
      if (e.status === 429) {
        const waitMs = parseRetryMs(e);
        sttCooldownUntil.set(model, Date.now() + waitMs);
        console.log(`STT ${model} rate-limited for ${Math.ceil(waitMs / 1000)}s, trying fallback`);
        continue;
      }
      if (e.status >= 500) {
        console.log(`STT ${model} server error (${e.status}), trying fallback`);
        continue;
      }
      throw e;
    }
  }
  if (lastErr?.status === 429) {
    const nextAt = Math.min(...models.map((m) => sttCooldownUntil.get(m) || Date.now() + 60_000));
    const err = new Error("STT rate limited");
    err.code = "STT_RATE_LIMIT";
    err.retryAfterMs = Math.max(1000, nextAt - Date.now());
    throw err;
  }
  throw lastErr || new Error("فشل التحويل الصوتي");
}

async function think(session, text, person) {
  const others = roomNames(session);
  const ctx = `\n\nالمتكلم الحين: ${person.name}.` +
    (person.notes.length ? ` شتعرف عنه: ${person.notes.join("؛ ")}.` : " ما تعرف عنه شي بعد.") +
    (others.length ? ` الموجودين بالروم: ${others.join("، ")}.` : "");
  session.history.push({ role: "user", content: `${person.name}: ${text}` });
  session.history = session.history.slice(-10);
  let reply = "";
  for (const model of [...new Set(LLM_MODELS)]) {
    try {
      const resp = await groq.chat.completions.create({
        model, max_tokens: 600, temperature: 0.7,
        messages: [{ role: "system", content: SYSTEM_PROMPT + ctx }, ...session.history],
      });
      reply = (resp.choices?.[0]?.message?.content || "").replace(/<think>[\s\S]*?<\/think>/g, "").trim();
      if (reply) break;
      console.log(`model ${model} returned empty reply, trying next`);
    } catch (e) {
      if (e.status === 429 || e.status >= 500) {
        console.log(`model ${model} rate-limited/failing (${e.status}), trying next`);
        continue; // حد مؤقت: نجرب اللي بعده بدون ما نحذف الموديل
      }
      if (e.status === 404 || e.status === 403) {
        console.log(`model ${model} unavailable: ${e.message}`);
        LLM_MODELS.splice(LLM_MODELS.indexOf(model), 1);
        continue;
      }
      session.history.pop();
      throw e;
    }
  }
  if (!reply) {
    session.history.pop();
    throw new Error("الموديلات ما رجعت أي رد (أو غير متاحة بحساب Groq)");
  }
  for (const m of reply.matchAll(/\[\[\s*حفظ\s*:\s*([^\]]+)\]\]/g)) {
    const note = m[1].trim();
    if (note && !person.notes.includes(note)) person.notes.push(note);
    person.notes = person.notes.slice(-15);
  }
  const leave = /\[\[\s*خروج\s*\]\]/.test(reply);
  reply = reply.replace(/\[\[[^\]]*\]\]/g, "").trim();
  // الرد ممكن يطلع فاضي لو الموديل رجّع بس وسوم [[حفظ]]/[[خروج]]؛ ما نبعث نص فاضي للـ TTS
  if (!reply) {
    reply = leave ? `تدلل ${person.name}، بالسلامة!` : `سمعتك ${person.name}، بس ما طلع عندي رد هالمرة.`;
  }
  savePeople();
  session.history.push({ role: "assistant", content: reply });
  return { reply, leave };
}

async function speak(session, text) {
  stopMusic(session);
  const tts = new MsEdgeTTS();
  await tts.setMetadata(TTS_VOICE, OUTPUT_FORMAT.WEBM_24KHZ_16BIT_MONO_OPUS);
  const { audioStream } = tts.toStream(text);
  const resource = createAudioResource(audioStream, { inputType: StreamType.WebmOpus });
  session.player.play(resource);
  await entersState(session.player, AudioPlayerStatus.Playing, 10_000);
  await entersState(session.player, AudioPlayerStatus.Idle, 120_000);
}

async function post(session, text) {
  try { await session.channel?.send(text.slice(0, 1900)); }
  catch (e) { console.log(`text post failed: ${e.message}`); }
}

async function handleUtterance(session, pcm, userId) {
  session.busy = true;
  try {
    const level = rms(pcm);
    console.log(`utterance user=${userId} ${(pcm.length / (RATE * CHANNELS * 2)).toFixed(1)}s rms=${level.toFixed(0)}`);
    if (level < MIN_RMS) return;
    let text;
    try {
      text = await transcribe(pcm);
    } catch (e) {
      if (e.code === "STT_RATE_LIMIT") {
        const now = Date.now();
        if (now >= (session.rateNoticeUntil || 0)) {
          session.rateNoticeUntil = now + Math.min(e.retryAfterMs, 5 * 60_000);
          await post(session, `⏳ وصلت الحد اليومي لتحويل الصوت على Groq، رح أرجع أسمعكم بعد ${formatWait(e.retryAfterMs)}.`);
        }
        return;
      }
      throw e;
    }
    if (text.length < 2 || HALLUCINATIONS.some((h) => text.includes(h))) {
      console.log(`ignored suspicious transcript: ${JSON.stringify(text)}`);
      return;
    }
    console.log(`heard: ${text}`);
    const person = await getPerson(session, userId);
    person.talks++;
    // أمر صوتي لمغادرة الروم: "يا بوت انزل" / "بوت اطلع" / "انزل من الروم"
    if (isLeaveCommand(session, text)) {
      console.log(`voice leave requested by ${person.name}: ${text}`);
      savePeople();
      stopMusic(session);
      const bye = `تدلل ${person.name}، بالسلامة!`;
      await post(session, `🎤 ${person.name}: ${text}\n👋 ${bye}`);
      try { if (session.active) await speak(session, bye); }
      catch (e) { console.log(`TTS error on leave: ${e.message}`); }
      await destroySession(session.guild.id);
      return;
    }
    // أوامر صوتية للموسيقى: "شغل <اسم أغنية>" / "وكف"
    const STOP_RE = /^\W*(وكف|وقف|اطفي|أطفي|سكت|كافي)/;
    const PLAY_RE = /(?:شغل|شغّل|شغلي|شغال|شغلو|دز|اسمعني|سمعني)\s+(.{2,})/;
    const pm = text.match(PLAY_RE);
    if (session.music && STOP_RE.test(text)) { stopMusic(session); await post(session, `⏹ ${person.name} وقف الموسيقى`); return; }
    if (pm) {
      const q = pm[1].replace(/[.،,!؟?]+$/g, "").trim();
      console.log(`music request: ${q}`);
      await post(session, `🎵 ${person.name} طلب: ${q}`);
      try { await startMusic(session, q); }
      catch (e) { await post(session, `⚠️ ما كدرت أشغل: ${e.message}`); }
      return;
    }
    if (session.music) return; // أثناء الأغنية: فقط أوامر شغل/وكف/انزل
    let reply, leave = false;
    try { ({ reply, leave } = await think(session, text, person)); }
    catch (e) {
      console.log(`LLM error: ${e.message}`);
      return post(session, `🎤 سمعت: ${text}\n⚠️ خطأ بالرد: ${e.message}`);
    }
    console.log(`replied: ${reply}${leave ? " [leaving]" : ""}`);
    await post(session, `🎤 ${person.name}: ${text}\n${leave ? "👋" : "🤖"} ${reply}`);
    try { if (session.active && reply) await speak(session, reply); }
    catch (e) {
      console.log(`TTS error: ${e.message}`);
      if (!leave) await post(session, `⚠️ فشل الرد الصوتي: ${e.message}`);
    }
    if (leave) await destroySession(session.guild.id);
  } catch (e) {
    console.log(`error: ${e.stack || e}`);
    await post(session, `⚠️ خطأ: ${e.message}`);
  } finally {
    session.busy = false;
  }
}

function listen(session) {
  const { receiver } = session.connection;
  receiver.speaking.on("start", (userId) => {
    if (session.busy || session.listening.has(userId)) return;
    if (userId === client.user.id) return;
    session.listening.add(userId);
    if (!session.seen.has(userId)) {
      session.seen.add(userId);
      console.log(`receiving audio from ${userId}`);
    }
    const opus = receiver.subscribe(userId, {
      end: { behavior: EndBehaviorType.AfterSilence, duration: SILENCE_MS },
    });
    const decoder = new prism.opus.Decoder({ rate: RATE, channels: CHANNELS, frameSize: 960 });
    const chunks = [];
    // VAD على الطاقة: ديسكورد يرسل حزم باستمرار حتى مع الضجيج، فما نعتمد على انقطاع الحزم
    let started = false, lastLoud = 0, loudFrames = 0, preroll = [];
    const t0 = Date.now();
    const stop = () => { opus.unpipe(decoder); opus.destroy(); decoder.end(); };
    decoder.on("data", (c) => {
      const loud = rms(c) >= FRAME_RMS;
      const now = Date.now();
      if (loud) { started = true; lastLoud = now; loudFrames++; }
      if (!started) {
        preroll.push(c);
        if (preroll.length > 10) preroll.shift(); // ~200ms قبل الكلام
        if (now - t0 > 5000) stop(); // ما في كلام فعلي
        return;
      }
      if (preroll.length) { chunks.push(...preroll); preroll = []; }
      chunks.push(c);
      if (now - lastLoud > SILENCE_MS || now - t0 > MAX_SECONDS * 1000) stop();
    });
    let finished = false;
    const finish = () => {
      if (finished) return;
      finished = true;
      session.listening.delete(userId); // لازم دايماً، وإلا المستخدم يعلق للأبد
      const pcm = Buffer.concat(chunks);
      if (started && loudFrames >= MIN_LOUD_FRAMES && session.active && !session.busy && pcm.length >= RATE * CHANNELS * 2 * MIN_SECONDS) {
        handleUtterance(session, pcm, userId);
      }
    };
    decoder.once("end", finish);
    decoder.once("error", (e) => {
      console.log(`decode error: ${e.message}`);
      try { opus.unpipe(decoder); opus.destroy(); } catch {}
      finish();
    });
    opus.once("error", (e) => { console.log(`stream error: ${e.message}`); finish(); });
    opus.pipe(decoder);
  });
}

async function destroySession(guildId) {
  const s = sessions.get(guildId);
  if (!s) return;
  s.active = false;
  sessions.delete(guildId);
  stopMusic(s);
  s.player.stop(true);
  try { s.connection.destroy(); } catch {}
}

async function join(interaction) {
  const channel = interaction.member?.voice?.channel;
  if (!channel) return interaction.reply("ادخل روم صوتي أول وبعدين اكتب الأمر.");
  if (sessions.has(interaction.guildId) || joining.has(interaction.guildId)) {
    return interaction.reply("أني موجود بروم صوتي بالفعل.");
  }
  joining.add(interaction.guildId);
  await interaction.deferReply();
  try {
    const connection = joinVoiceChannel({
      channelId: channel.id,
      guildId: channel.guild.id,
      adapterCreator: channel.guild.voiceAdapterCreator,
      selfDeaf: false,
      selfMute: false,
      daveEncryption: true,
    });
    connection.on("debug", (m) => { if (/dave|mls/i.test(m)) console.log(`[voice] ${m}`); });
    await entersState(connection, VoiceConnectionStatus.Ready, 20_000);
    const player = createAudioPlayer();
    connection.subscribe(player);
    const session = {
      connection, player, channel: interaction.channel, history: [],
      guild: channel.guild, channelId: channel.id, music: null,
      busy: false, active: true, listening: new Set(), seen: new Set(),
    };
    sessions.set(interaction.guildId, session);
    connection.on(VoiceConnectionStatus.Disconnected, async () => {
      try {
        await Promise.race([
          entersState(connection, VoiceConnectionStatus.Signalling, 5_000),
          entersState(connection, VoiceConnectionStatus.Connecting, 5_000),
        ]);
      } catch { destroySession(interaction.guildId); }
    });
    connection.on(VoiceConnectionStatus.Destroyed, () => destroySession(interaction.guildId));
    listen(session);
    await interaction.editReply("دخلت! احچي وياي.");
  } catch (e) {
    console.log(`join error: ${e.stack || e}`);
    getVoiceConnection(interaction.guildId)?.destroy();
    sessions.delete(interaction.guildId);
    await interaction.editReply(`فشل الدخول: ${e.message}`);
  } finally {
    joining.delete(interaction.guildId);
  }
}

function stopMusic(session) {
  if (!session.music) return false;
  const m = session.music;
  session.music = null;
  try { m.yt.kill("SIGKILL"); } catch {}
  try { m.ff.kill("SIGKILL"); } catch {}
  session.player.stop(true);
  return true;
}

function ytCookiesFile() {
  const c = process.env.YT_COOKIES;
  if (!c) return null;
  const f = "/tmp/yt-cookies.txt";
  try { fs.writeFileSync(f, c.replace(/\\n/g, "\n")); return f; } catch { return null; }
}

async function startMusic(session, input) {
  stopMusic(session);
  const target = YT_RE.test(input) ? input : `ytsearch1:${input}`;
  const cookies = ytCookiesFile();
  const args = ["-q", "--no-warnings", "-f", "bestaudio/best", "--no-playlist", "-o", "-"];
  if (cookies) args.push("--cookies", cookies);
  const yt = spawn("yt-dlp", [...args, target], { stdio: ["ignore", "pipe", "pipe"] });
  const ff = spawn("ffmpeg", ["-loglevel", "error", "-i", "pipe:0", "-vn", "-f", "s16le",
    "-ar", "48000", "-ac", "2", "pipe:1"], { stdio: ["pipe", "pipe", "pipe"] });
  let err = "";
  yt.stderr.on("data", (d) => { err += d; });
  ff.stderr.on("data", (d) => { err += d; });
  yt.stdout.pipe(ff.stdin);
  yt.stdout.on("error", () => {}); ff.stdin.on("error", () => {});
  yt.on("error", (e) => { err += `yt-dlp: ${e.message}`; });
  // بدون هذا، غياب ffmpeg يطلق error بلا listener ويطيح العملية كاملة
  ff.on("error", (e) => { err += `ffmpeg: ${e.message}`; });
  const music = { yt, ff };
  session.music = music;
  try {
    // ننتظر أول بيانات صوت فعلية قبل التشغيل
    await new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error("timeout")), 45_000);
      ff.stdout.once("readable", () => { clearTimeout(t); resolve(); });
      ff.once("close", () => { clearTimeout(t); reject(new Error("no audio")); });
    });
  } catch (e) {
    if (session.music === music) stopMusic(session);
    console.log(`play failed (${e.message}): ${err}`);
    const blocked = /sign in|not a bot|cookies/i.test(err);
    throw new Error(blocked ? "يوتيوب يحجب سيرفر البوت (يحتاج YT_COOKIES)" : (err.trim().split("\n").pop() || e.message).slice(0, 200));
  }
  session.player.play(createAudioResource(ff.stdout, { inputType: StreamType.Raw }));
  console.log(`music playing: ${target}`);
  session.player.once(AudioPlayerStatus.Idle, () => {
    console.log(`music ended: ${err.trim().slice(-200)}`);
    if (session.music === music) stopMusic(session);
  });
}

async function play(interaction) {
  const session = sessions.get(interaction.guildId);
  if (!session) return interaction.reply("خليني أدخل الروم أول بأمر /join.");
  const q = interaction.options.getString("url", true).trim();
  await interaction.deferReply();
  try { await startMusic(session, q); await interaction.editReply(`شغلت: ${q}`); }
  catch (e) { await interaction.editReply(`ما كدرت أشغل: ${e.message}`); }
}

async function leave(interaction) {
  if (!sessions.has(interaction.guildId)) return interaction.reply("ما أني بأي روم صوتي.");
  await destroySession(interaction.guildId);
  await interaction.reply("بالسلامة!");
}

client.on(Events.InteractionCreate, async (interaction) => {
  if (!interaction.isChatInputCommand() || !interaction.guildId) return;
  try {
    if (interaction.commandName === "join") await join(interaction);
    else if (interaction.commandName === "play") await play(interaction);
    else if (interaction.commandName === "stop") {
      const s = sessions.get(interaction.guildId);
      await interaction.reply(s && stopMusic(s) ? "وقفت الموسيقى." : "ماكو شي يشتغل.");
    }
    else if (interaction.commandName === "leave") await leave(interaction);
  } catch (e) { console.log(`command error: ${e.stack || e}`); }
});

client.once(Events.ClientReady, async (c) => {
  console.log(`logged in as ${c.user.tag}`);
  const commands = [
    new SlashCommandBuilder().setName("join").setDescription("يدخل الروم الصوتي مالتك"),
    new SlashCommandBuilder().setName("play").setDescription("يشغل رابط يوتيوب بالروم الصوتي")
      .addStringOption((o) => o.setName("url").setDescription("رابط يوتيوب").setRequired(true)),
    new SlashCommandBuilder().setName("stop").setDescription("يوقف الموسيقى"),
    new SlashCommandBuilder().setName("leave").setDescription("يطلع من الروم الصوتي"),
  ].map((x) => x.toJSON());
  await new REST().setToken(DISCORD_TOKEN).put(Routes.applicationCommands(c.user.id), { body: commands });
  // بعد إعادة التشغيل ديسكورد يبقى شايف البوت بالروم؛ نطلعه
  for (const g of c.guilds.cache.values()) {
    try { if (g.members.me?.voice?.channelId) await g.members.me.voice.disconnect(); }
    catch (e) { console.log(`stale voice cleanup failed: ${e.message}`); }
  }
});

process.on("unhandledRejection", (e) => console.log(`unhandled: ${e?.stack || e}`));

// Railway يرسل SIGTERM عند كل نشر/إعادة تشغيل: نطلع من الرومات بهدوء
// حتى ما يبقى البوت شبح بالقناة الصوتية بعد ما تنشغل النسخة الجديدة.
async function shutdown(signal) {
  console.log(`${signal}: shutting down`);
  for (const guildId of [...sessions.keys()]) {
    try { await destroySession(guildId); } catch {}
  }
  try { client.destroy(); } catch {}
  process.exit(0);
}
process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));

// فشل تسجيل الدخول = العملية تموت حتى Railway يعيد التشغيل بدل حاوية "شغالة" بلا بوت
client.login(DISCORD_TOKEN).catch((e) => {
  console.log(`login failed: ${e?.message || e}`);
  process.exit(1);
});
