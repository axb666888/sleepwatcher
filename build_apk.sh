#!/usr/bin/env bash
# 一条命令构建 debug APK（WSL2 / Linux / macOS 通用，需要先装好 Docker）
# 首次构建会下载 Android SDK/NDK 并编译依赖，约 40~90 分钟，磁盘预留 15GB+
set -e
cd "$(dirname "$0")"
mkdir -p "$HOME/.buildozer"
docker run --rm \
  -v "$PWD":/home/user/hostcwd \
  -v "$HOME/.buildozer":/home/user/.buildozer \
  -e GRADLE_OPTS="-Xmx2048m" \
  kivy/buildozer android debug
ls -lh bin/*.apk