FROM node:22-bookworm-slim

WORKDIR /app
COPY package.json ./
RUN npm install --omit=dev --ignore-scripts=false && npm cache clean --force

COPY index.js .

ENV NODE_ENV=production
CMD ["node", "index.js"]
