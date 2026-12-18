FROM node:22-bookworm-slim

# نسخة yt-dlp: latest أو وسم إصدار ثابت مثل 2025.01.26
ARG YTDLP_VERSION=latest

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg python3 curl unzip ca-certificates tini \
    && if [ "$YTDLP_VERSION" = "latest" ]; then \
         url="https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"; \
       else \
         url="https://github.com/yt-dlp/yt-dlp/releases/download/${YTDLP_VERSION}/yt-dlp"; \
       fi \
    && curl -fsSL "$url" -o /usr/local/bin/yt-dlp \
    && chmod a+rx /usr/local/bin/yt-dlp \
    && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# package-lock.json ضروري لـ npm ci (بناء قابل للتكرار)
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

COPY index.js ./

ENV NODE_ENV=production
# tini يعالج إشارات SIGTERM ويجمع عمليات yt-dlp/ffmpeg اليتيمة
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["node", "index.js"]
