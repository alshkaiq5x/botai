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
const { MsEdgeTTS, OUTPUT_FORMAT } = require("msedge-tts");

// DAVE (E2EE) handshake and per-packet decrypt are done inside @discordjs/voice.

const TTS_VOICE = process.env.TTS_VOICE || "ar-IQ-BasselNeural"; // أو ar-IQ-RanaNeural

// ===== Google AI Studio (Gemini API) =====
const GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models";
// تفريغ صوتي: gemini-transcribe-1 (مجاني: 30 طلب/دقيقة، 300 طلب/يوم)
// كود اللغة العراقية: ar-IQ (يمكن تغييره عبر متغير البيئة STT_LANG_CODES)
const STT_LANG_CODES = (process.env.STT_LANG_CODES || "ar-IQ").split(",").map((s) => s.trim()).filter(Boolean);
const STT_MODELS = [...new Set([
  process.env.STT_MODEL || "gemini-transcribe-1",
  ...(process.env.STT_FALLBACK_MODELS || "gemini-3.5-transcribe").split(",").map((s) => s.trim()),
].filter(Boolean))];
const sttCooldownUntil = new Map(); // model -> timestamp ms

// الردود: gemini-3.5-flash-lite افتراضياً + بدائل عند الحد/الفشل
const LLM_MODELS = [...new Set([
  process.env.LLM_MODEL || "gemini-3.5-flash-lite",
  ...(process.env.LLM_FALLBACK_MODELS || "gemini-3.6-flash,gemini-3.8-flash").split(",").map((s) => s.trim()),
].filter(Boolean))];
const llmCooldownUntil = new Map(); // model -> timestamp ms
const HALLUCINATIONS = ["ترجمة نانسي", "Amara.org", "اشتركوا في القناة", "شكرا للمشاهدة"];
const SILENCE_MS = 1000;      // صمت يعني خلصت جملتك
const MIN_SECONDS = 0.7;      // أقل مدة كلام تنقبل
const MAX_SECONDS = 20;       // أقصى طول مقطع
const MIN_RMS = 180;          // متوسط المقطع
const FRAME_RMS = 400;        // إطار واحد يُعد كلام          // أقل من هذا = صمت/ضجيج
const MIN_LOUD_FRAMES = 8;    // أقل عدد إطارات كلام فعلي (~160ms) لتجنب استهلاك الحد على طقات المايك
const RATE = 48000, CHANNELS = 2;

// وضع المتابعة (Follow-up mode) بأسلوب "هاي الكسا"
const FOLLOW_UP_INITIAL_MS = 10_000;  // مدة أولية بعد كلمة التنبيه (10 ثواني)
const FOLLOW_UP_EXTEND_MS = 8_000;    // تمديد بعد كل أمر في وضع المتابعة (8 ثواني)

// Smart Speaker Focus - تركيز ذكي على متحدث واحد
const SPEAKER_FOCUS_ENABLED = true;        // تفعيل التركيز الذكي
const SPEAKER_FOCUS_HOLD_MS = 3_000;       // يمسك نفس المتحدث لـ 3 ثواني بعد سكوته
const SPEAKER_FOCUS_SWITCH_COOLDOWN_MS = 1_500; // تبريد قبل تبديل المتحدث (يمنع الترنح)
const SPEAKER_FOCUS_MIN_RMS_DIFF = 50;     // أقل فرق RMS لتبديل المتحدث

// تأكيدات صوتية فورية بأسلوب الكسا
const CONFIRMATIONS = [
  "حاضر", "تمام", "أمرك", "وكو", "طيب", "ماشي", "بشر", "إن شاء الله"
];
let lastConfirmationIndex = -1;
function getRandomConfirmation() {
  // تجنب تكرار نفس التأكيد مرتين متتاليين
  let idx;
  do {
    idx = Math.floor(Math.random() * CONFIRMATIONS.length);
  } while (idx === lastConfirmationIndex && CONFIRMATIONS.length > 1);
  lastConfirmationIndex = idx;
  return CONFIRMATIONS[idx];
}

// نطق تأكيد سريع (بدون انتظار طويل)
async function speakConfirmation(session, text) {
  if (!session.active) return;
  try {
    const tts = new MsEdgeTTS();
    await tts.setMetadata(TTS_VOICE, OUTPUT_FORMAT.WEBM_24KHZ_16BIT_MONO_OPUS);
    const { audioStream } = tts.toStream(text);
    const resource = createAudioResource(audioStream, { inputType: StreamType.WebmOpus });
    session.player.play(resource);
    await entersState(session.player, AudioPlayerStatus.Playing, 5_000);
    await entersState(session.player, AudioPlayerStatus.Idle, 5_000);
  } catch (e) {
    console.log(`confirmation TTS error: ${e.message}`);
  }
}

const SYSTEM_PROMPT =
  "اسمك علشكا. أنت بوت صوتي بديسكورد. احچي باللهجة العراقية بشكل ودود وطبيعي. " +
  "خلي ردودك قصيرة جداً (جملة أو جملتين) لأنها تنقرا بالصوت. " +
  "لا تستخدم إيموجي ولا رموز ولا قوائم ولا markdown. " +
  "ترد على كل شخص باسمه وتتعامل وياه حسب اللي تعرفه عنه. " +
  "لديك ذاكرة ذكية تتعلم منها تلقائياً: تستخرج معلومات ثابتة (العمر، المدينة، العمل، الهوايات)، تفضيلات (يحب/ما يحب)، وحقائق من المحادثة. " +
  "إذا ذكر الشخص معلومة ثابتة مهمة وأردت تأكيد حفظها، أضف بآخر ردك سطر بهذا الشكل بالضبط: [[حفظ: المعلومة]] وبدون ما تقراه بالرد. " +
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

function emptyPerson(userId) {
  return {
    name: userId,
    profile: {},           // الاسم، العمر، المدينة، العمل، الهوايات، اللهجة
    preferences: {         // تفضيلات
      likes: [],           // مواضيع/أشياء يحبها
      dislikes: [],        // مواضيع/أشياء لا يحبها
      activeHours: []      // ساعات النشاط المعتادة
    },
    facts: [],             // حقائق مستخرجة تلقائياً (أحدث أولاً)
    conversationSummary: "", // ملخص دوري للمحادثات الطويلة
    talks: 0,              // عدد مرات الكلام
    lastSeen: Date.now()   // آخر تفاعل
  };
}

function migratePerson(p) {
  // هجرة من التنسيق القديم (notes[]) إلى الجديد
  if (p.notes && !p.facts) {
    p.facts = (p.notes || []).map(n => ({ text: n, source: "explicit", time: Date.now() }));
    delete p.notes;
  }
  p.profile = p.profile || {};
  p.preferences = p.preferences || { likes: [], dislikes: [], activeHours: [] };
  p.conversationSummary = p.conversationSummary || "";
  p.lastSeen = p.lastSeen || Date.now();
  return p;
}

function savePeople() {
  try {
    fs.mkdirSync(path.dirname(DATA_FILE), { recursive: true });
    fs.writeFileSync(DATA_FILE, JSON.stringify(people, null, 1));
  } catch (e) { console.log(`save people failed: ${e.message}`); }
}

async function getPerson(session, userId) {
  let p = people[userId] || (people[userId] = emptyPerson(userId));
  p = migratePerson(p);
  // تحديث الاسم من الكاش
  const cached = session.guild.members.cache.get(userId);
  if (cached) p.name = cached.displayName;
  else if (USE_MEMBER_INTENT) {
    try {
      const m = await session.guild.members.fetch(userId);
      p.name = m.displayName;
    } catch {}
  }
  p.lastSeen = Date.now();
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
    // اسم البوت: علشكا
    "علشكا", "يا علشكا", "هلا علشكا", "هاي علشكا", "أهلا علشكا", "مرحبا علشكا", "علشكتي",
    // كلمات تنبيه بأسلوب "هاي الكسا" (القديمة للتوافق)
    "هاي بوت", "هلا بوت", "أهلا بوت", "مرحبا بوت",
    "بوت", "البوت", "بوتي", "يابوت", "يبوت", "روبوت",
    // الاسم الفعلي للبوت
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
// التحقق إذا كان النص ينادي البوت باسمه
function isBotCalled(session, text) {
  const t = normAr(text);
  if (!t) return false;
  const names = botNames(session);
  if (!names.length) return false;
  // نبحث عن أي اسم من أسماء البوت في النص (كلمة كاملة أو جزء من كلمة)
  const nameRegex = new RegExp(`(^|\\s)(${names.join("|")})($|\\s)`, "i");
  const called = nameRegex.test(t);
  
  // تفعيل وضع المتابعة (Follow-up mode) عند المناداة
  if (called) {
    session.followUpUntil = Date.now() + FOLLOW_UP_INITIAL_MS;
    console.log(`[DEBUG] Wake word detected! Follow-up mode activated for ${FOLLOW_UP_INITIAL_MS/1000}s`);
  }
  
  return called;
}

// فحص إذا كنا في وضع المتابعة (بعد المناداة مباشرة)
function isInFollowUpMode(session) {
  return session.followUpUntil && Date.now() < session.followUpUntil;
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

const { DISCORD_TOKEN, GEMINI_API_KEY, GOOGLE_API_KEY } = process.env;
const GEMINI_KEY = GEMINI_API_KEY || GOOGLE_API_KEY;
if (!DISCORD_TOKEN || !GEMINI_KEY) {
  console.error("Missing DISCORD_TOKEN or GEMINI_API_KEY (Google AI Studio key)");
  process.exit(1);
}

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
  if (e?.retryAfterMs) return Math.max(1_000, e.retryAfterMs);
  const h = e?.headers?.get?.("retry-after") ?? e?.headers?.["retry-after"];
  if (h && !Number.isNaN(Number(h))) return Math.max(5_000, Number(h) * 1000);
  const msg = String(e?.message || "");
  const m = msg.match(/(?:try again|retry) in\s+(?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?/i);
  if (m && (m[1] || m[2] || m[3])) {
    const ms = ((Number(m[1]) || 0) * 3600 + (Number(m[2]) || 0) * 60 + (Number(m[3]) || 0)) * 1000;
    if (ms > 0) return Math.max(5_000, Math.ceil(ms));
  }
  return 60_000;
}

// نداء موحّد لـ Gemini generateContent (Google AI Studio) عبر REST بدون SDK
async function geminiGenerate(model, body) {
  const res = await fetch(`${GEMINI_BASE}/${encodeURIComponent(model)}:generateContent`, {
    method: "POST",
    headers: { "content-type": "application/json", "x-goog-api-key": GEMINI_KEY },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(60_000),
  });
  const raw = await res.text();
  let json = null;
  try { json = raw ? JSON.parse(raw) : null; } catch {}
  if (!res.ok) {
    const g = json?.error || {};
    const err = new Error(g.message || `Gemini HTTP ${res.status}`);
    err.status = res.status;
    err.apiStatus = g.status;
    err.headers = res.headers;
    // Gemini أحياناً يحط وقت الانتظار بـ details[].retryDelay
    if (Array.isArray(g.details)) {
      for (const d of g.details) {
        const m = String(d?.retryDelay || "").match(/^([\d.]+)s$/);
        if (m) { err.retryAfterMs = Math.max(1_000, Math.ceil(Number(m[1]) * 1000)); break; }
      }
    }
    if (!err.retryAfterMs) err.retryAfterMs = parseRetryMs(err);
    throw err;
  }
  return json;
}

// استخراج نص الرد (نتجاهل أجزاء التفكير thought)
function geminiText(json) {
  const parts = json?.candidates?.[0]?.content?.parts;
  if (!Array.isArray(parts)) return "";
  return parts.filter((p) => p && !p.thought).map((p) => p.text || "").join("").trim();
}

// استخراج نص التفريغ الصوتي من gemini-transcribe-*
function geminiTranscript(json) {
  const parts = json?.candidates?.[0]?.content?.parts;
  if (!Array.isArray(parts)) return "";
  return parts
    .map((p) => p?.audioTranscription?.text ?? p?.text ?? "")
    .join(" ")
    .replace(/\s+/g, " ")
    .trim();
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

// رسائل الخطأ تنشر بالقناة: لا نطلع JSON خام (فيه org ID وتفاصيل داخلية)
function shortError(e) {
  const status = e?.status;
  const msg = String(e?.message || e || "");
  if (status === 401 || e?.apiStatus === "UNAUTHENTICATED" || /API key not valid/i.test(msg)) {
    return "مفتاح Gemini غير صحيح (تحقق من GEMINI_API_KEY بمتغيرات Railway)";
  }
  if (e?.apiStatus === "PERMISSION_DENIED") return "مفتاح Gemini ما عنده صلاحية لهذا الموديل";
  if (status === 413) return "الملف الصوتي كبير";
  if (status === 429) return "الخدمة وصلت حد الاستخدام، جرب بعد شوية";
  const clean = msg.replace(/\{[\s\S]*$/, "").replace(/\s+/g, " ").trim().slice(0, 140);
  return clean || "خطأ غير معروف";
}

async function transcribe(pcm) {
  const now = Date.now();
  const models = [...new Set(STT_MODELS)];
  const ready = models.filter((m) => (sttCooldownUntil.get(m) || 0) <= now);
  if (!ready.length) {
    const nextAt = Math.min(...models.map((m) => sttCooldownUntil.get(m) || now));
    const err = new Error("STT rate limited");
    err.code = "STT_RATE_LIMIT";
    err.retryAfterMs = Math.max(1000, Math.max(0, nextAt - now));
    throw err;
  }
  const audio = pcmToWav(pcm).toString("base64");
  let lastErr = null;
  for (const model of ready) {
    try {
      const body = {
        contents: [{ role: "user", parts: [{ inlineData: { mimeType: "audio/wav", data: audio } }] }],
      };
      if (STT_LANG_CODES.length) body.generationConfig = { audioTranscriptionConfig: { languageCodes: STT_LANG_CODES } };
      const json = await geminiGenerate(model, body);
      return geminiTranscript(json);
    } catch (e) {
      lastErr = e;
      if (e.status === 429) {
        const waitMs = parseRetryMs(e);
        sttCooldownUntil.set(model, Date.now() + waitMs);
        console.log(`STT ${model} rate-limited for ${Math.ceil(waitMs / 1000)}s, trying fallback`);
        continue;
      }
      if (!e.status || e.status >= 500) {
        console.log(`STT ${model} server/network error (${e.status || e.message}), trying fallback`);
        continue;
      }
      // موديل مو متاح/محجوب على حسابك: نشيله حتى ما نعيد المحاولة بيه كل مرة
      if (e.status === 404 || e.status === 403) {
        console.log(`STT model ${model} unavailable: ${e.message}`);
        const i = STT_MODELS.indexOf(model);
        if (i >= 0) STT_MODELS.splice(i, 1);
        if (STT_MODELS.length) continue;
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

// بناء السياق الغني للـ LLM من الذاكرة الجديدة
function buildContext(person, others) {
  const parts = [`\n\nالمتكلم الحين: ${person.name}.`];
  
  // البروفايل (معلومات ثابتة)
  const profileBits = [];
  if (person.profile.age) profileBits.push(`العمر: ${person.profile.age}`);
  if (person.profile.city) profileBits.push(`المدينة: ${person.profile.city}`);
  if (person.profile.job) profileBits.push(`العمل/الدراسة: ${person.profile.job}`);
  if (person.profile.hobbies?.length) profileBits.push(`الهوايات: ${person.profile.hobbies.join("، ")}`);
  if (person.profile.dialect) profileBits.push(`اللهجة المفضلة: ${person.profile.dialect}`);
  if (profileBits.length) parts.push(`\nمعلومات ثابتة عنه: ${profileBits.join("؛ ")}.`);
  
  // التفضيلات
  const prefBits = [];
  if (person.preferences.likes?.length) prefBits.push(`يحب: ${person.preferences.likes.join("، ")}`);
  if (person.preferences.dislikes?.length) prefBits.push(`ما يحب: ${person.preferences.dislikes.join("، ")}`);
  if (prefBits.length) parts.push(`\nتفضيلاته: ${prefBits.join("؛ ")}.`);
  
  // الحقائق المستخرجة (أحدث 10)
  const recentFacts = (person.facts || []).slice(0, 10).map(f => f.text);
  if (recentFacts.length) parts.push(`\nحقائق تعرفها عنه: ${recentFacts.join("؛ ")}.`);
  
  // ملخص المحادثات السابقة
  if (person.conversationSummary) parts.push(`\nملخص محادثات سابقة: ${person.conversationSummary}.`);
  
  // الموجودين بالروم
  if (others.length) parts.push(`\nالموجودين بالروم: ${others.join("، ")}.`);
  
  if (parts.length === 1) parts.push(" ما تعرف عنه شي بعد.");
  
  return parts.join("");
}

// استخراج حقائق ذكي من المحادثة (يُستدعى دورياً)
async function extractFacts(session, person, newUserText, newBotReply) {
  person.talks = (person.talks || 0) + 1;
  if (person.talks % 5 !== 0) return;
  
  const historyText = session.history
    .slice(-10)
    .map(m => `${m.role === "user" ? person.name : "البوت"}: ${m.content}`)
    .join("\n");
  
  const extractPrompt = `استخرج من المحادثة التالية معلومات ثابتة أو تفضيلات عن "${person.name}".
أرجع JSON فقط بهذا الشكل:
{
  "profile": {"age": "", "city": "", "job": "", "hobbies": [], "dialect": ""},
  "preferences": {"likes": [], "dislikes": []},
  "facts": ["حقيقة 1", "حقيقة 2"]
}
املأ فقط ما تتأكد منه من المحادثة. إذا لا يوجد شي جديد أرجع حقول فاضية.

محادثة:
${historyText}`;
  
  try {
    for (const model of [...new Set(LLM_MODELS)]) {
      if ((llmCooldownUntil.get(model) || 0) > Date.now()) continue;
      try {
        const resp = await geminiGenerate(model, {
          contents: [{ role: "user", parts: [{ text: extractPrompt }] }],
          generationConfig: { temperature: 0.2, maxOutputTokens: 512 },
        });
        const txt = geminiText(resp).trim();
        const json = JSON.parse(txt);
        
        if (json.profile) {
          for (const [k, v] of Object.entries(json.profile)) {
            if (v && !person.profile[k]) person.profile[k] = v;
          }
        }
        if (json.preferences) {
          for (const like of json.preferences.likes || []) {
            if (like && !person.preferences.likes.includes(like)) person.preferences.likes.push(like);
          }
          for (const dislike of json.preferences.dislikes || []) {
            if (dislike && !person.preferences.dislikes.includes(dislike)) person.preferences.dislikes.push(dislike);
          }
          person.preferences.likes = person.preferences.likes.slice(-20);
          person.preferences.dislikes = person.preferences.dislikes.slice(-20);
        }
        for (const fact of json.facts || []) {
          const exists = person.facts.some(f => f.text === fact);
          if (!exists && fact) person.facts.unshift({ text: fact, source: "auto", time: Date.now() });
        }
        person.facts = person.facts.slice(0, 50);
        
        console.log(`extracted facts for ${person.name}:`, json);
        break;
      } catch (e) {
        if (e.status === 429 || e.status >= 500 || !e.status) continue;
        throw e;
      }
    }
  } catch (e) {
    console.log(`fact extraction failed: ${e.message}`);
  }
}

// تحديث ملخص المحادثات (كل 20 رسالة)
async function updateConversationSummary(session, person) {
  if ((person.talks || 0) % 20 !== 0) return;
  if (session.history.length < 6) return;
  
  const historyText = session.history
    .slice(-20)
    .map(m => `${m.role === "user" ? person.name : "البوت"}: ${m.content}`)
    .join("\n");
  
  const summaryPrompt = `لخص المحادثة التالية بـ 2-3 جمل قصيرة باللهجة العراقية، ركز على المواضيع الرئيسية وشخصية المتكلم:
${historyText}`;
  
  try {
    for (const model of [...new Set(LLM_MODELS)]) {
      if ((llmCooldownUntil.get(model) || 0) > Date.now()) continue;
      try {
        const resp = await geminiGenerate(model, {
          contents: [{ role: "user", parts: [{ text: summaryPrompt }] }],
          generationConfig: { temperature: 0.3, maxOutputTokens: 200 },
        });
        const summary = geminiText(resp).trim();
        if (summary) person.conversationSummary = summary;
        console.log(`updated summary for ${person.name}: ${summary}`);
        break;
      } catch (e) {
        if (e.status === 429 || e.status >= 500 || !e.status) continue;
        throw e;
      }
    }
  } catch (e) {
    console.log(`summary update failed: ${e.message}`);
  }
}

async function think(session, text, person) {
  const others = roomNames(session);
  const ctx = buildContext(person, others);
  
  session.history.push({ role: "user", content: `${person.name}: ${text}` });
  session.history = session.history.slice(-10);
  let reply = "";
  for (const model of [...new Set(LLM_MODELS)]) {
    if ((llmCooldownUntil.get(model) || 0) > Date.now()) continue;
    try {
      const contents = session.history.map((m) => ({
        role: m.role === "assistant" ? "model" : "user",
        parts: [{ text: m.content }],
      }));
      while (contents.length && contents[0].role === "model") contents.shift();
      const resp = await geminiGenerate(model, {
        systemInstruction: { parts: [{ text: SYSTEM_PROMPT + ctx }] },
        contents,
        generationConfig: { temperature: 0.7, maxOutputTokens: 1024 },
      });
      reply = geminiText(resp).replace(/<think[\s\S]*?<\/think>/g, "").trim();
      if (reply) break;
      console.log(`model ${model} returned empty reply, trying next`);
    } catch (e) {
      if (e.status === 429 || e.status >= 500 || !e.status) {
        if (e.status === 429) {
          const waitMs = parseRetryMs(e);
          llmCooldownUntil.set(model, Date.now() + waitMs);
          console.log(`model ${model} rate-limited for ${Math.ceil(waitMs / 1000)}s, trying next`);
        } else {
          console.log(`model ${model} failing (${e.status || e.message}), trying next`);
        }
        continue;
      }
      if (e.status === 404 || e.status === 403) {
        console.log(`model ${model} unavailable: ${e.message}`);
        const i = LLM_MODELS.indexOf(model);
        if (i >= 0) LLM_MODELS.splice(i, 1);
        continue;
      }
      session.history.pop();
      throw e;
    }
  }
  if (!reply) {
    session.history.pop();
    const waits = [...new Set(LLM_MODELS)]
      .map((m) => (llmCooldownUntil.get(m) || 0) - Date.now())
      .filter((x) => x > 0);
    if (waits.length) throw new Error(`الموديلات وصلت حد الاستخدام مؤقتاً، جرب بعد ${formatWait(Math.min(...waits))}`);
    throw new Error("الموديلات ما رجعت أي رد (أو غير متاحة بحساب Gemini)");
  }
  
  // دعم الوسم القديم [[حفظ: ...]] للتوافق - يخزن في facts
  for (const m of reply.matchAll(/\[\[\s*حفظ\s*:\s*([^\]]+)\]\]/g)) {
    const note = m[1].trim();
    if (note) {
      const exists = person.facts.some(f => f.text === note);
      if (!exists) person.facts.unshift({ text: note, source: "explicit", time: Date.now() });
    }
  }
  person.facts = person.facts.slice(0, 50);
  
  const leave = /\[\[\s*خروج\s*\]\]/.test(reply);
  reply = reply.replace(/\[\[[^\]]*\]\]/g, "").trim();
  if (!reply) {
    reply = leave ? `تدلل ${person.name}، بالسلامة!` : `سمعتك ${person.name}، بس ما طلع عندي رد هالمرة.`;
  }
  
  session.history.push({ role: "assistant", content: reply });
  
  // استخراج حقائق ذكي + تحديث ملخص (في الخلفية، ما ننتظر)
  extractFacts(session, person, text, reply).catch(e => console.log(`bg extract error: ${e.message}`));
  updateConversationSummary(session, person).catch(e => console.log(`bg summary error: ${e.message}`));
  
  savePeople();
  return { reply, leave };
}

async function speak(session, text) {
  console.log(`[DEBUG] speak() starting: "${text.slice(0, 50)}..."`);
  stopMusic(session);
  const tts = new MsEdgeTTS();
  await tts.setMetadata(TTS_VOICE, OUTPUT_FORMAT.WEBM_24KHZ_16BIT_MONO_OPUS);
  const { audioStream } = tts.toStream(text);
  const resource = createAudioResource(audioStream, { inputType: StreamType.WebmOpus });
  session.player.play(resource);
  console.log(`[DEBUG] speak() waiting for Playing...`);
  await entersState(session.player, AudioPlayerStatus.Playing, 10_000);
  console.log(`[DEBUG] speak() playing, waiting for Idle...`);
  await entersState(session.player, AudioPlayerStatus.Idle, 120_000);
  console.log(`[DEBUG] speak() done`);
}

async function post(session, text) {
  // معطل: لا ترسل نصوص للقناة ( chỉ صوتي)
  console.log(`[text disabled] ${text.slice(0, 100)}`);
}

async function handleUtterance(session, pcm, userId) {
  session.busy = true;
  try {
    const duration = (pcm.length / (RATE * CHANNELS * 2)).toFixed(1);
    const level = rms(pcm);
    console.log(`[DEBUG] utterance user=${userId} dur=${duration}s rms=${level.toFixed(0)} MIN_RMS=${MIN_RMS} MIN_SEC=${MIN_SECONDS} MAX_SEC=${MAX_SECONDS}`);
    if (level < MIN_RMS) {
      console.log(`[DEBUG] rejected: low RMS (${level.toFixed(0)} < ${MIN_RMS})`);
      return;
    }
    if (duration < MIN_SECONDS) {
      console.log(`[DEBUG] rejected: too short (${duration}s < ${MIN_SECONDS}s)`);
      return;
    }
    if (duration > MAX_SECONDS) {
      console.log(`[DEBUG] rejected: too long (${duration}s > ${MAX_SECONDS}s)`);
      return;
    }
    let text;
    try {
      console.log(`[DEBUG] sending to STT...`);
      text = await transcribe(pcm);
      console.log(`[DEBUG] STT result: "${text}"`);
    } catch (e) {
      console.log(`[DEBUG] STT error: ${e.message}`, e.stack);
      if (e.code === "STT_RATE_LIMIT") {
        const now = Date.now();
        if (now >= (session.rateNoticeUntil || 0)) {
          session.rateNoticeUntil = now + Math.min(e.retryAfterMs, 5 * 60_000);
          await post(session, `⏳ وصلنا حد تحويل الصوت على Google AI Studio مؤقتاً، رح أرجع أسمعكم بعد ${formatWait(e.retryAfterMs)}.`);
        }
        return;
      }
      throw e;
    }
    if (text.length < 2 || HALLUCINATIONS.some((h) => text.includes(h))) {
      console.log(`[DEBUG] ignored suspicious transcript: ${JSON.stringify(text)}`);
      return;
    }
    console.log(`[DEBUG] heard: "${text}"`);
    // فحص المناداة أو وضع المتابعة
    const called = isBotCalled(session, text);
    const followUp = isInFollowUpMode(session);
    console.log(`[DEBUG] isBotCalled: ${called}, followUpMode: ${followUp}`, { botNames: botNames(session), normText: normAr(text) });
    if (!called && !followUp) {
      console.log(`[DEBUG] ignored: bot not called and not in follow-up mode`);
      return;
    }
    if (followUp && !called) {
      console.log(`[DEBUG] Follow-up mode: accepting command without wake word`);
      // تمديد وضع المتابعة لأمر آخر
      session.followUpUntil = Date.now() + FOLLOW_UP_EXTEND_MS;
    }
    const person = await getPerson(session, userId);
    person.talks++;
    console.log(`[DEBUG] processing for person: ${person.name}, talks: ${person.talks}`);
    // أمر صوتي لمغادرة الروم: "يا بوت انزل" / "بوت اطلع" / "انزل من الروم"
    if (isLeaveCommand(session, text)) {
      console.log(`voice leave requested by ${person.name}: ${text}`);
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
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
    if (session.music && STOP_RE.test(text)) { 
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
      stopMusic(session); 
      await post(session, `⏹ ${person.name} وقف الموسيقى`); 
      return; 
    }
    if (pm) {
      const q = pm[1].replace(/[.،,!؟?]+$/g, "").trim();
      console.log(`music request: ${q}`);
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
      await post(session, `🎵 ${person.name} طلب: ${q}`);
      try { await startMusic(session, q); }
      catch (e) { await post(session, `⚠️ ما كدرت أشغل: ${shortError(e)}`); }
      return;
    }
    // أوامر صوتية للذاكرة
    const MEMORY_INFO_RE = /(?:شنو|شسم|شلون|وين)\s+(?:تعرف|تحفظ|عندك)\s+(?:عني|علي|معلوماتي|ذاكرتي)/i;
    const MEMORY_CLEAR_RE = /(?:امسح|احذف|نظف|صفّر|صفر)\s+(?:ذاكرتي|معلوماتي|تحفظ عني|تعرف عني)/i;
    const MEMORY_SUMMARY_RE = /(?:ملخص|خلاصة)\s+(?:محادثات|كلام|حوار)/i;
    
    if (MEMORY_INFO_RE.test(text)) {
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
      const facts = person.facts?.slice(0, 10).map(f => f.text) || [];
      const profile = person.profile || {};
      const prefs = person.preferences || { likes: [], dislikes: [] };
      const summary = person.conversationSummary || "";
      
      let reply = `شنو أعرف عنك يا ${person.name}:\n`;
      if (Object.keys(profile).length) {
        reply += `\n📋 بروفايلك:`;
        if (profile.age) reply += `\n• العمر: ${profile.age}`;
        if (profile.city) reply += `\n• المدينة: ${profile.city}`;
        if (profile.job) reply += `\n• الشغل/الدراسة: ${profile.job}`;
        if (profile.hobbies?.length) reply += `\n• الهوايات: ${profile.hobbies.join("، ")}`;
        if (profile.dialect) reply += `\n• اللهجة: ${profile.dialect}`;
      }
      if (prefs.likes?.length) reply += `\n\n❤️ تحب: ${prefs.likes.join("، ")}`;
      if (prefs.dislikes?.length) reply += `\n\n💔 ما تحب: ${prefs.dislikes.join("، ")}`;
      if (facts.length) reply += `\n\n🧠 حقائق (${facts.length}): ${facts.join("؛ ")}`;
      if (summary) reply += `\n\n📝 ملخص محادثات: ${summary}`;
      if (!Object.keys(profile).length && !prefs.likes?.length && !facts.length && !summary) {
        reply = `ما أعرف عنك شي بعد يا ${person.name}، احچي وأنا أتعلم!`;
      }
      await post(session, `🎤 ${person.name}: ${text}\n🤖 ${reply}`);
      if (session.active) await speak(session, reply);
      return;
    }
    
    if (MEMORY_CLEAR_RE.test(text)) {
      // امسح الذاكرة ما عدا الاسم
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
      const oldName = person.name;
      people[userId] = emptyPerson(userId);
      people[userId].name = oldName;
      savePeople();
      const reply = `تمسحت ذاكرتك يا ${person.name}، صرت كأني أشوفك أول مرة!`;
      await post(session, `🎤 ${person.name}: ${text}\n🤖 ${reply}`);
      if (session.active) await speak(session, reply);
      return;
    }
    
    if (MEMORY_SUMMARY_RE.test(text)) {
      const confirmation = getRandomConfirmation();
      await speakConfirmation(session, confirmation);
      const summary = person.conversationSummary || "ماكو ملخص بعد، نحتاج محادثات أكثر.";
      const reply = `ملخص محادثاتنا: ${summary}`;
      await post(session, `🎤 ${person.name}: ${text}\n🤖 ${reply}`);
      if (session.active) await speak(session, reply);
      return;
    }
    
    if (session.music) {
      console.log(`[DEBUG] music playing, ignoring non-music command`);
      return; // أثناء الأغنية: فقط أوامر شغل/وكف/انزل/ذاكرة
    }
    let reply, leave = false;
    try {
      console.log(`[DEBUG] calling think()...`);
      ({ reply, leave } = await think(session, text, person));
      console.log(`[DEBUG] think() returned: reply="${reply}", leave=${leave}`);
    } catch (e) {
      console.log(`[DEBUG] LLM error: ${e.message}`, e.stack);
      return post(session, `🎤 سمعت: ${text}\n⚠️ خطأ بالرد: ${shortError(e)}`);
    }
    console.log(`[DEBUG] replied: "${reply}"${leave ? " [leaving]" : ""}`);
    await post(session, `🎤 ${person.name}: ${text}\n${leave ? "👋" : "🤖"} ${reply}`);
    try { 
      if (session.active && reply) {
        console.log(`[DEBUG] calling speak()...`);
        await speak(session, reply);
        console.log(`[DEBUG] speak() done`);
      }
    } catch (e) {
      console.log(`[DEBUG] TTS error: ${e.message}`, e.stack);
      if (!leave) await post(session, `⚠️ فشل الرد الصوتي: ${shortError(e)}`);
    }
    if (leave) await destroySession(session.guild.id);
  } catch (e) {
    console.log(`error: ${e.stack || e}`);
    await post(session, `⚠️ خطأ: ${shortError(e)}`);
  } finally {
    session.busy = false;
  }
}

function listen(session) {
  const { receiver } = session.connection;
  const speakerRMS = new Map();
  
  function updateFocus(currentUserId, currentRMS) {
    if (!SPEAKER_FOCUS_ENABLED) return currentUserId;
    const now = Date.now();
    speakerRMS.set(currentUserId, { rms: currentRMS, lastUpdate: now });
    for (const [uid, data] of speakerRMS.entries()) {
      if (now - data.lastUpdate > 5000) speakerRMS.delete(uid);
    }
    const speakers = Array.from(speakerRMS.entries());
    if (speakers.length <= 1) return currentUserId;
    if (session.followUpUntil && now < session.followUpUntil) {
      if (session.focusedSpeakerId && speakerRMS.has(session.focusedSpeakerId)) {
        session.focusHoldUntil = now + SPEAKER_FOCUS_HOLD_MS;
        return session.focusedSpeakerId;
      }
    }
    if (session.focusedSpeakerId && now < session.focusHoldUntil) {
      if (speakerRMS.has(session.focusedSpeakerId)) return session.focusedSpeakerId;
    }
    if (now - session.lastFocusSwitch < SPEAKER_FOCUS_SWITCH_COOLDOWN_MS) {
      if (session.focusedSpeakerId && speakerRMS.has(session.focusedSpeakerId)) return session.focusedSpeakerId;
    }
    let loudest = speakers.reduce((max, [uid, data]) => data.rms > max.rms ? { uid, rms: data.rms } : max, { uid: null, rms: -1 });
    if (session.focusedSpeakerId && speakerRMS.has(session.focusedSpeakerId)) {
      const curRMS = speakerRMS.get(session.focusedSpeakerId).rms;
      if (loudest.rms - curRMS < SPEAKER_FOCUS_MIN_RMS_DIFF) return session.focusedSpeakerId;
    }
    if (loudest.uid && loudest.uid !== session.focusedSpeakerId) {
      console.log(`[FOCUS] Switch: ${session.focusedSpeakerId} -> ${loudest.uid} (RMS: ${loudest.rms})`);
      session.focusedSpeakerId = loudest.uid;
      session.focusedSpeakerRMS = loudest.rms;
      session.lastFocusSwitch = now;
      session.focusHoldUntil = now + SPEAKER_FOCUS_HOLD_MS;
    } else if (!session.focusedSpeakerId && loudest.uid) {
      console.log(`[FOCUS] Initial: ${loudest.uid} (RMS: ${loudest.rms})`);
      session.focusedSpeakerId = loudest.uid;
      session.focusedSpeakerRMS = loudest.rms;
      session.lastFocusSwitch = now;
      session.focusHoldUntil = now + SPEAKER_FOCUS_HOLD_MS;
    }
    return session.focusedSpeakerId;
  }
  
  receiver.speaking.on("start", (userId) => {
    console.log(`[DEBUG] speaking start: userId=${userId}, busy=${session.busy}, listening=${session.listening.has(userId)}`);
    if (session.busy || session.listening.has(userId)) return;
    if (userId === client.user.id) return;
    session.listening.add(userId);
    if (!session.seen.has(userId)) {
      session.seen.add(userId);
      console.log(`[DEBUG] first time receiving audio from ${userId}`);
    }
    const opus = receiver.subscribe(userId, { end: { behavior: EndBehaviorType.AfterSilence, duration: SILENCE_MS } });
    const decoder = new prism.opus.Decoder({ rate: RATE, channels: CHANNELS, frameSize: 960 });
    const chunks = [];
    let started = false, lastLoud = 0, loudFrames = 0, preroll = [], currentRMS = 0;
    const t0 = Date.now();
    const stop = () => { opus.unpipe(decoder); opus.destroy(); decoder.end(); };
    decoder.on("data", (c) => {
      const loud = rms(c) >= FRAME_RMS;
      const now = Date.now();
      currentRMS = rms(c);
      const focusedId = updateFocus(userId, currentRMS);
      if (focusedId !== userId) {
        if (loud) { started = true; lastLoud = now; loudFrames++; }
        if (now - lastLoud > SILENCE_MS || now - t0 > MAX_SECONDS * 1000) stop();
        return;
      }
      if (loud) { started = true; lastLoud = now; loudFrames++; }
      if (!started) {
        preroll.push(c);
        if (preroll.length > 10) preroll.shift();
        if (now - t0 > 5000) stop();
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
      session.listening.delete(userId);
      speakerRMS.delete(userId);
      if (session.focusedSpeakerId === userId) { session.focusedSpeakerId = null; session.focusedSpeakerRMS = 0; }
      const pcm = Buffer.concat(chunks);
      const duration = (pcm.length / (RATE * CHANNELS * 2)).toFixed(1);
      console.log(`[DEBUG] finish: userId=${userId}, started=${started}, loudFrames=${loudFrames}, duration=${duration}s, active=${session.active}, busy=${session.busy}, MIN_LOUD_FRAMES=${MIN_LOUD_FRAMES}`);
      if (started && loudFrames >= MIN_LOUD_FRAMES && session.active && !session.busy && pcm.length >= RATE * CHANNELS * 2 * MIN_SECONDS) {
        console.log(`[DEBUG] calling handleUtterance...`);
        handleUtterance(session, pcm, userId);
      } else { console.log(`[DEBUG] NOT calling handleUtterance - conditions not met`); }
    };
    decoder.once("end", finish);
    decoder.once("error", (e) => { console.log(`[DEBUG] decode error: ${e.message}`); try { opus.unpipe(decoder); opus.destroy(); } catch {}; finish(); });
    opus.once("error", (e) => { console.log(`[DEBUG] stream error: ${e.message}`); finish(); });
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
      followUpUntil: 0, // timestamp لانتهاء وضع المتابعة
      // Smart Speaker Focus
      focusedSpeakerId: null,      // userId المتحدث المركز عليه حالياً
      focusedSpeakerRMS: 0,        // RMS المتحدث المركز عليه
      focusHoldUntil: 0,           // متى ينتهي التركيز الإجباري
      lastFocusSwitch: 0,          // آخر مرة تبدل فيها التركيز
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
