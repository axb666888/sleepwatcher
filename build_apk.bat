@echo off
rem Windows 一键构建 debug APK：需要安装 Docker Desktop（WSL2 后端）并保持运行
cd /d %~dp0
if not exist "%USERPROFILE%\.buildozer" mkdir "%USERPROFILE%\.buildozer"
docker run --rm ^
  -v "%cd%":/home/user/hostcwd ^
  -v "%USERPROFILE%\.buildozer":/home/user/.buildozer ^
  -e GRADLE_OPTS="-Xmx2048m" ^
  kivy/buildozer android debug
dir bin\*.apk