# syntax=docker/dockerfile:1
# H5 壳 APK：用 Cordova 把 uni-app H5 产物打成可安装 debug APK（便于真机试用）。
# 正式 uni-app 原生包仍建议 HBuilderX 云打包，见 docs/DEPLOY.md。
FROM node:22-bookworm AS h5
WORKDIR /src
COPY app/package.json app/package-lock.json ./
RUN npm ci --registry=https://registry.npmmirror.com
COPY app/ ./
RUN npm run build:h5

# beevelop 已改用 CalVer（vYYYY.MM.MICRO），旧标签 v11.1.0 已下线。
# 镜像自带 Build Tools 35.0.0；cordova-android@15 要 36.0.0 会炸，故钉 14.x。
FROM beevelop/cordova:v2025.08.3 AS cordova
WORKDIR /work
RUN cordova create paike-shell com.paike.pilot "排课副驾" \
    && cd paike-shell \
    && cordova platform add android@14.0.1

COPY --from=h5 /src/dist/build/h5/ /work/paike-shell/www/
WORKDIR /work/paike-shell

# 允许明文 HTTP 访问局域网 API（debug）
RUN printf '%s\n' \
      '<?xml version="1.0" encoding="utf-8"?>' \
      '<widget id="com.paike.pilot" version="1.0.0" xmlns="http://www.w3.org/ns/widgets" xmlns:cdv="http://cordova.apache.org/ns/1.0">' \
      '  <name>排课副驾</name>' \
      '  <content src="index.html" />' \
      '  <access origin="*" />' \
      '  <allow-intent href="http://*/*" />' \
      '  <allow-intent href="https://*/*" />' \
      '  <preference name="AndroidInsecureFileModeEnabled" value="true" />' \
      '  <preference name="AndroidXEnabled" value="true" />' \
      '</widget>' > config.xml

RUN cordova build android --debug \
    && find platforms/android -name '*-debug.apk' -print

FROM alpine:3.20 AS export
# Cordova/AGP 产物路径偶有变动，按文件名收集
COPY --from=cordova /work/paike-shell/platforms/android/ /tmp/android/
RUN mkdir -p /out \
    && apk=$(find /tmp/android -name '*-debug.apk' | head -n1) \
    && test -n "$apk" \
    && cp "$apk" /out/paike-pilot-debug.apk
CMD ["cp", "/out/paike-pilot-debug.apk", "/artifacts/paike-pilot-debug.apk"]
