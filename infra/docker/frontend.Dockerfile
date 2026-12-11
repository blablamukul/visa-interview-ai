# syntax=docker/dockerfile:1.7

FROM node:22-bookworm-slim AS dependencies
WORKDIR /workspace
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci

FROM dependencies AS builder
ENV NEXT_TELEMETRY_DISABLED=1 \
    NODE_ENV=production
COPY . ./
RUN --mount=type=secret,id=firebase_config,required=false \
    node scripts/build-with-firebase-config.cjs
RUN npm prune --omit=dev

FROM node:22-bookworm-slim AS runtime
ENV HOSTNAME=0.0.0.0 \
    NEXT_TELEMETRY_DISABLED=1 \
    NODE_ENV=production \
    PORT=8080

RUN groupadd --gid 10001 visavoice \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/visavoice visavoice

WORKDIR /workspace
COPY --from=builder --chown=visavoice:visavoice /workspace/package.json /workspace/package-lock.json ./
COPY --from=builder --chown=visavoice:visavoice /workspace/node_modules ./node_modules
COPY --from=builder --chown=visavoice:visavoice /workspace/.next ./.next
COPY --from=builder --chown=visavoice:visavoice /workspace/public ./public

USER 10001:10001
EXPOSE 8080

CMD ["sh", "-c", "exec ./node_modules/.bin/next start --hostname \"$HOSTNAME\" --port \"$PORT\""]
