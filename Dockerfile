FROM node:22-bookworm-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg curl ca-certificates tini \
    && curl -fsSL https://deno.land/install.sh | DENO_INSTALL=/usr/local sh \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# package-lock.json ضروري لـ npm ci (بناء قابل للتكرار)
COPY package.json package-lock.json ./
RUN npm ci --omit=dev && npm cache clean --force

COPY index.js ./

ENV NODE_ENV=production
# tini يعالج إشارات SIGTERM ويجمع عمليات اليتيمة
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["node", "index.js"]
