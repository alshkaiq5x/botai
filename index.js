require("dotenv").config();
const {
  Client, GatewayIntentBits, Events, REST, Routes, SlashCommandBuilder,
} = require("discord.js");
const {
  joinVoiceChannel, getVoiceConnection, createAudioPlayer, createAudioResource,
  entersState, EndBehaviorType, StreamType, VoiceConnectionStatus, AudioPlayerStatus,
} = require("@discordjs/voice");
const prism = require("prism-media");
const Groq = require("groq-sdk");
const { MsEdgeTTS, OUTPUT_FORMAT } = require("msedge-tts");

// DAVE (E2EE) handshake and per-packet decrypt are done inside @discordjs/voice.

const TTS_VOICE = process.env.TTS_VOICE || "ar-IQ-BasselNeural"; // أو ar-IQ-RanaNeural
const STT_MODEL = "whisper-large-v3";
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
const MIN_SECONDS = 0.6;      // أقل مدة كلام تنقبل
const MAX_SECONDS = 20;       // أقصى طول مقطع
const MIN_RMS = 150;          // متوسط المقطع
const FRAME_RMS = 400;        // إطار واحد يُعد كلام          // أقل من هذا = صمت/ضجيج
const RATE = 48000, CHANNELS = 2;
const SYSTEM_PROMPT =
  "أنت بوت صوتي بديسكورد. احچي باللهجة العراقية بشكل ودود وطبيعي. " +
  "خلي ردودك قصيرة جداً (جملة أو جملتين) لأنها تنقرا بالصوت. " +
  "لا تستخدم إيموجي ولا رموز ولا قوائم ولا markdown.";

const { DISCORD_TOKEN, GROQ_API_KEY } = process.env;
if (!DISCORD_TOKEN || !GROQ_API_KEY) {
  console.error("Missing DISCORD_TOKEN or GROQ_API_KEY");
  process.exit(1);
}

const groq = new Groq({ apiKey: GROQ_API_KEY });
const client = new Client({
  intents: [GatewayIntentBits.Guilds, GatewayIntentBits.GuildVoiceStates],
});
const sessions = new Map(); // guildId -> session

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

async function transcribe(pcm) {
  const file = await Groq.toFile(pcmToWav(pcm), "speech.wav", { type: "audio/wav" });
  const r = await groq.audio.transcriptions.create({
    file, model: STT_MODEL, language: "ar", response_format: "text",
  });
  return (typeof r === "string" ? r : r.text || "").trim();
}

async function think(session, text) {
  session.history.push({ role: "user", content: text });
  session.history = session.history.slice(-10);
  let reply = "";
  for (const model of [...new Set(LLM_MODELS)]) {
    try {
      const resp = await groq.chat.completions.create({
        model, max_tokens: 600, temperature: 0.7,
        messages: [{ role: "system", content: SYSTEM_PROMPT }, ...session.history],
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
  session.history.push({ role: "assistant", content: reply });
  return reply;
}

async function speak(session, text) {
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
    const text = await transcribe(pcm);
    if (text.length < 2 || HALLUCINATIONS.some((h) => text.includes(h))) {
      console.log(`ignored suspicious transcript: ${JSON.stringify(text)}`);
      return;
    }
    console.log(`heard: ${text}`);
    let reply;
    try { reply = await think(session, text); }
    catch (e) {
      console.log(`LLM error: ${e.message}`);
      return post(session, `🎤 سمعت: ${text}\n⚠️ خطأ بالرد: ${e.message}`);
    }
    console.log(`replied: ${reply}`);
    await post(session, `🎤 ${text}\n🤖 ${reply}`);
    try { await speak(session, reply); }
    catch (e) {
      console.log(`TTS error: ${e.message}`);
      await post(session, `⚠️ فشل الرد الصوتي: ${e.message}`);
    }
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
    let started = false, lastLoud = 0, preroll = [];
    const t0 = Date.now();
    const stop = () => { opus.unpipe(decoder); opus.destroy(); decoder.end(); };
    decoder.on("data", (c) => {
      const loud = rms(c) >= FRAME_RMS;
      const now = Date.now();
      if (loud) { started = true; lastLoud = now; }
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
    const finish = () => {
      session.listening.delete(userId);
      const pcm = Buffer.concat(chunks);
      if (started && session.active && !session.busy && pcm.length >= RATE * CHANNELS * 2 * MIN_SECONDS) {
        handleUtterance(session, pcm, userId);
      }
    };
    decoder.once("end", finish);
    decoder.once("error", (e) => { console.log(`decode error: ${e.message}`); });
    opus.once("error", (e) => { console.log(`stream error: ${e.message}`); });
    opus.pipe(decoder);
  });
}

async function destroySession(guildId) {
  const s = sessions.get(guildId);
  if (!s) return;
  s.active = false;
  sessions.delete(guildId);
  s.player.stop(true);
  try { s.connection.destroy(); } catch {}
}

async function join(interaction) {
  const channel = interaction.member?.voice?.channel;
  if (!channel) return interaction.reply("ادخل روم صوتي أول وبعدين اكتب الأمر.");
  if (sessions.has(interaction.guildId)) return interaction.reply("أني موجود بروم صوتي بالفعل.");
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
  }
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
    else if (interaction.commandName === "leave") await leave(interaction);
  } catch (e) { console.log(`command error: ${e.stack || e}`); }
});

client.once(Events.ClientReady, async (c) => {
  console.log(`logged in as ${c.user.tag}`);
  const commands = [
    new SlashCommandBuilder().setName("join").setDescription("يدخل الروم الصوتي مالتك"),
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
client.login(DISCORD_TOKEN);
