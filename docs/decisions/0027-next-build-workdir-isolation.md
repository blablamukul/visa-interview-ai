# 0027 — Isolate the Next.js project root from the `/app` route

## Status

Accepted for the M2 production release on 2026-07-19.

## Context

The first M2 production frontend rendered only `Checking your account` on
every route. Its Linux/amd64 artifact had compiled the protected
`app/app/layout.tsx` module as the root layout: `/login` lost its `<html>` and
`<body>` shell, stylesheet, and login form. The same commit built correctly on
the macOS workspace.

The failure was reproduced from the production Dockerfile. With the Next
project rooted at `/app`, its App Router paths became `/app/app` for the source
directory and `/app/app/app` for the protected `/app` route. The Linux build
aliased the root and protected layouts. Changing no source code and moving the
project root to `/workspace` restored distinct route bundles and the complete
login document.

## Decision

- Both frontend Dockerfiles use `/workspace` as the project and runtime
  working directory.
- No frontend production build may use `/app` as its project root while the
  product has a protected `/app` route.
- Container and deployed smoke verification must load
  `/login?next=%2Fapp`, require the complete login document and stylesheet,
  and reject the terminal auth-checking shell.

## Consequences

Linux/amd64 builds now preserve the root layout, the public landing page, and
the protected `/app` layout as separate modules. The artifact-level smoke gate
catches route-layout aliasing before deployment and also detects future
frontend images that omit their compiled Firebase login surface.
