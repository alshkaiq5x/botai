# botai — بوت ديسكورد صوتي عراقي

يسمع بالروم الصوتي (Whisper/Groq) → يرد باللهجة العراقية (Groq LLM) → ينطق الرد (Edge TTS)،
ويتذكر معلومات الأشخاص، ويشغّل أغاني يوتيوب بالأمر الصوتي.

## التشغيل على Railway

1. ارفع المجلد إلى GitHub، وبـ Railway: **New Project → Deploy from GitHub repo**.
   Railway يلتقط `Dockerfile` تلقائياً (ffmpeg + yt-dlp + deno مثبتة داخل الصورة).
2. **Variables** — أضف على الأقل:
   - `DISCORD_TOKEN`
   - `GROQ_API_KEY`
   - (اختياري) `LLM_MODEL`, `TTS_VOICE`, `GUILD_MEMBERS_INTENT`, `YT_COOKIES`
3. **Volume** — أضف Volume واربطه بمسار `/data`.
   الكود يقرأ `RAILWAY_VOLUME_MOUNT_PATH` تلقائياً ويحفظ `people.json` هناك،
   فذاكرة الأشخاص تبقى بعد كل نشر. بدون Volume الذاكرة تضيع مع كل deploy.
4. Deploy. أول تشغيل لازم يطبع `logged in as ...`.

### ملاحظات Railway

- يوتيوب غالباً يحجب IPs مراكز البيانات: إذا ظهر «sign in / not a bot» حط `YT_COOKIES`
  (محتوى ملف كوكيز Netscape بسطر واحد مع `\n` بين الأسطر).
- يُفضّل 1GB RAM أو أكثر (ffmpeg + yt-dlp).
- Railway يرسل `SIGTERM` عند كل نشر، والبوت يطلع من الرومات بهدوء قبل إغلاق الحاوية.
- `GUILD_MEMBERS_INTENT=1` يحتاج تفعيل **Server Members Intent** من Discord Developer Portal،
  وإلا يفشل تسجيل الدخول. بدونه الأسماء تُقرأ من الكاش (تشتغل لأعضاء الروم الصوتي).

## الأوامر

| الأمر | الوظيفة |
|---|---|
| `/join` | يدخل رومك الصوتي |
| `/play url` | يشغّل رابط يوتيوب |
| `/stop` | يوقف الموسيقى |
| `/leave` | يطلع من الروم |

أوامر صوتية: «شغل <اسم أغنية>»، «وكف»، و«يا بوت انزل» / «بوت اطلع من الروم» للخروج.

## تشغيل محلي (اختياري)

```bash
npm install
copy .env.example .env   # ثم املأ التوكنات
npm start
```

يحتاج `ffmpeg` و`yt-dlp` على الـ PATH لتشغيل الموسيقى.
