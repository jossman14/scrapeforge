FROM node:20-slim

ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

RUN addgroup --system appgroup && adduser --system --ingroup appgroup appuser

WORKDIR /app
COPY package*.json ./
RUN npm ci --omit=dev

# Chromium plus its system libraries, in a path the unprivileged user can read.
RUN npx playwright-core install --with-deps chromium && rm -rf /var/lib/apt/lists/*

COPY index.js .

USER appuser

EXPOSE 3000

HEALTHCHECK --interval=20s --timeout=10s --start-period=30s --retries=3 \
  CMD curl -f http://localhost:3000/health || exit 1

CMD ["node", "index.js"]
