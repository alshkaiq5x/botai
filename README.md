# botai — بوت ديسكورد صوتي عراقي (علشكا)

يسمع بالروم الصوتي (تفريغ صوتي Gemini Transcribe) → يرد باللهجة العراقية (Gemini Flash) → ينطق الرد (Edge TTS)،
ويتذكر معلومات الأشخاص بذكاء.

## المميزات
- 🎙️ **تفريغ صوتي ذكي**: Gemini Transcribe مع دعم اللهجة العراقية
- 🧠 **ذاكرة ذكية**: يتعلم معلومات الأشخاص تلقائياً (العمر، المدينة، العمل، الهوايات، التفضيلات)
- 🗣️ **محادثة طبيعية**: نظام "هاي الكسا" - تناديه مرة ويظل يستمع لأوامر تالية
- 🎯 **تركيز ذكي**: يركز على متحدث واحد في الروم المزدحم
- ⚡ **تأكيد فوري**: يرد "حاضر"، "تمام"، "أمرك" قبل تنفيذ أي أمر
- 🇮🇶 **لهجة عراقية**: محسّن للغة العراقية (ar-IQ)

## التشغيل على Railway

1. سجّل دخول بحساب Google وخذ مفتاح API مجاني من [Google AI Studio](https://aistudio.google.com/apikey) (بدون بطاقة).
2. ارفع المجلد إلى GitHub، وبـ Railway: **New Project → Deploy from GitHub repo**.
   Railway يلتقط `Dockerfile` تلقائياً (ffmpeg + deno مثبتة داخل الصورة).
3. **Variables** — أضف على الأقل:
   - `DISCORD_TOKEN`
   - `GEMINI_API_KEY`
   - (اختياري) `LLM_MODEL`, `LLM_FALLBACK_MODELS`, `STT_MODEL`, `STT_FALLBACK_MODELS`, `STT_LANG_CODES`,
     `TTS_VOICE`, `GUILD_MEMBERS_INTENT`
4. **Volume** — أضف Volume واربطه بمسار `/data`.
   الكود يقرأ `RAILWAY_VOLUME_MOUNT_PATH` تلقائياً ويحفظ `people.json` هناك،
   فذاكرة الأشخاص تبقى بعد كل نشر. بدون Volume الذاكرة تضيع مع كل deploy.
5. Deploy. أول تشغيل لازم يطبع `logged in as ...`.

### ملاحظات Railway

- **الحدود المجانية في Google AI Studio:**
  - تفريغ الصوت: `gemini-transcribe-1` عليه **30 طلب/دقيقة و300 طلب/يوم** (الحد المجاني).
    البوت يجرّب بعده `gemini-3.5-transcribe`، وإذا وصل الاثنين للحد يوقف مؤقتاً ويبلغ القناة بوقت الرجوع
    بدل رمي أخطاء خام.
  - الردود: `gemini-3.5-flash-lite` افتراضياً، وعند الحد/الفشل يجرّب `gemini-3.6-flash` ثم `gemini-3.8-flash`.
    كلها مجانية ضمن الحد اليومي للحساب.
  - تفريغ الصوت مضبوط افتراضياً على اللهجة العراقية (`STT_LANG_CODES=ar-IQ`).
    لتغيير اللهجة: `STT_LANG_CODES=ar-EG` (مصرية)، `ar-SA` (سعودية)، `ar` (عربي عام).
    إذا تركته فاضي يتعرف على اللغة تلقائياً.
- يُفضّل 1GB RAM أو أكثر.
- Railway يرسل `SIGTERM` عند كل نشر، والبوت يطلع من الرومات بهدوء قبل إغلاق الحاوية.
- `GUILD_MEMBERS_INTENT=1` يحتاج تفعيل **Server Members Intent** من Discord Developer Portal،
  وإلا يفشل تسجيل الدخول. بدونه الأسماء تُقرأ من الكاش (تشتغل لأعضاء الروم الصوتي).

## الأوامر

| الأمر | الوظيفة |
|---|---|
| `/join` | يدخل رومك الصوتي |
| `/leave` | يطلع من الروم |

**أوامر صوتية (قل "هاي علشكا" أولاً):**
- **محادثة**: أي كلام بعد النداء
- **ذاكرة**: "علشكا شنو تعرف عني"، "علشكا امسح ذاكرتي"، "علشكا ملخص محادثات"
- **خروج**: "علشكا انزل"، "علشكا اطلع"، "يا علشكا غادر"
- **نظام "هاي الكسا"**: قل "هاي علشكا" → يرد "أمرك" → ثم أوامر متتالية بدون إعادة النداء لمدة 10 ثواني

## متغيرات البيئة (.env)

```env
# إلزامي
DISCORD_TOKEN=
GEMINI_API_KEY=

# اختياري
LLM_MODEL=gemini-3.5-flash-lite
STT_MODEL=gemini-transcribe-1
STT_LANG_CODES=ar-IQ
TTS_VOICE=ar-IQ-BasselNeural
GUILD_MEMBERS_INTENT=0
```

## تشغيل محلي (اختياري)

```bash
npm install
copy .env.example .env   # ثم املأ DISCORD_TOKEN و GEMINI_API_KEY
npm start
```

يحتاج `ffmpeg` على الـ PATH.
