# syntax=docker/dockerfile:1.7

FROM node:22-alpine AS dependencies

WORKDIR /workspace
COPY package.json package-lock.json ./
RUN npm ci

FROM node:22-alpine AS builder

WORKDIR /workspace
ENV NEXT_TELEMETRY_DISABLED=1

COPY --from=dependencies /workspace/node_modules ./node_modules
COPY . .
RUN mkdir -p public
RUN --mount=type=secret,id=firebase_config,required=false \
    node scripts/build-with-firebase-config.cjs

FROM node:22-alpine AS runner

WORKDIR /workspace
ENV HOSTNAME=0.0.0.0 \
    NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=8080

RUN addgroup --system --gid 1001 nodejs \
    && adduser --system --uid 1001 nextjs

COPY --from=builder --chown=nextjs:nodejs /workspace/public ./public
COPY --from=builder --chown=nextjs:nodejs /workspace/.next/standalone ./
COPY --from=builder --chown=nextjs:nodejs /workspace/.next/static ./.next/static

USER nextjs
EXPOSE 8080

CMD ["node", "server.js"]
