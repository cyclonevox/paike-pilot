# syntax=docker/dockerfile:1
# H5 壳 APK：用 Cordova 把 uni-app H5 产物打成可安装 debug APK（便于真机试用）。
# 正式 uni-app 原生包仍建议 HBuilderX 云打包，见 docs/DEPLOY.md。
FROM node:22-bookworm AS h5
WORKDIR /src
COPY app/package.json app/package-lock.json ./
RUN npm ci --registry=https://registry.npmmirror.com
COPY app/ ./
RUN npm run build:h5

FROM beevelop/cordova:v11.1.0 AS cordova
WORKDIR /work
# Cordova Android 平台需要 JDK/Android SDK（镜像已带）
RUN cordova create paike-shell com.paike.pilot "排课副驾" \
    && cd paike-shell \
    && cordova platform add android@12.0.1

COPY --from=h5 /src/dist/build/h5/ /work/paike-shell/www/
WORKDIR /work/paike-shell

# 允许明文 HTTP 访问局域网 API（debug）
RUN mkdir -p res/xml \
    && printf '%s\n' \
      '<?xml version="1.0" encoding="utf-8"?>' \
      '<widget id="com.paike.pilot" version="1.0.0" xmlns="http://www.w3.org/ns/widgets" xmlns:cdv="http://cordova.apache.org/ns/1.0">' \
      '  <name>排课副驾</name>' \
      '  <content src="index.html" />' \
      '  <access origin="*" />' \
      '  <allow-intent href="http://*/*" />' \
      '  <allow-intent href="https://*/*" />' \
      '  <preference name="AndroidInsecureFileModeEnabled" value="true" />' \
      '</widget>' > config.xml

RUN cordova build android --debug

FROM alpine:3.20 AS export
COPY --from=cordova /work/paike-shell/platforms/android/app/build/outputs/apk/debug/app-debug.apk /out/paike-pilot-debug.apk
CMD ["cp", "/out/paike-pilot-debug.apk", "/artifacts/paike-pilot-debug.apk"]
