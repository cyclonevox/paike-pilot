# syntax=docker/dockerfile:1
# 多阶段：构建 uni-app H5 → nginx 托管，并通过 /api 反代后端
FROM node:22-bookworm AS build

WORKDIR /src
COPY app/package.json app/package-lock.json ./
RUN npm ci --registry=https://registry.npmmirror.com

COPY app/ ./
RUN npm run build:h5

FROM nginx:1.27-alpine AS runtime
COPY docker/h5/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /src/dist/build/h5 /usr/share/nginx/html

EXPOSE 80
HEALTHCHECK --interval=15s --timeout=3s --start-period=5s --retries=3 \
  CMD wget -qO- http://127.0.0.1/ >/dev/null || exit 1
