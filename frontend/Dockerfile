# -----------------------------------------------------------------------------
# Stage 1: Dependencies — install node_modules for better layer caching
# -----------------------------------------------------------------------------
FROM node:22-alpine AS deps

WORKDIR /app

# Install dependencies only (no dev source yet)
COPY package.json package-lock.json* ./
RUN npm ci

# -----------------------------------------------------------------------------
# Stage 2: Builder — build the Vite app
# -----------------------------------------------------------------------------
FROM node:22-alpine AS builder

WORKDIR /app

# Copy dependencies from deps stage
COPY --from=deps /app/node_modules ./node_modules
COPY . .

# Build-time API URL (browser calls backend directly; backend must allow CORS)
ARG VITE_API_URL=http://localhost:8003
ENV VITE_API_URL=${VITE_API_URL}

RUN npm run build

# -----------------------------------------------------------------------------
# Stage 3: Runtime — serve static files with Node (serve)
# -----------------------------------------------------------------------------
FROM node:22-alpine AS runtime

WORKDIR /app

# Copy built assets from builder
COPY --from=builder /app/dist ./dist

# serve: static file server with SPA fallback
RUN npm install -g serve

EXPOSE 5173

CMD ["serve", "-s", "dist", "-l", "5173"]
