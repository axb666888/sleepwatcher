[app]

# 应用名称与包信息
title = SleepWatcher
package.name = sleepwatcher
package.domain = org

source.dir = .
source.include_exts = py,png,jpg,kv,atlas,tflite,bin,yaml,txt,ttf,otf,wav,mp4,json
source.exclude_dirs = bin,data,export,.git,__pycache__,build,dist,tests,libs,native-build,scripts
source.exclude_patterns = ui/*.pyc, *.pyc, .DS_Store

version = 0.4.0

# 依赖（Android 端由 p4a 编译）
# tflite-runtime：离线运行 YAMNet（鼾声/人声识别）与 MoveNet（人体 17 关键点）
requirements = python3,kivy,numpy,opencv,pyyaml,audiostream,pyjnius,android,tflite-runtime

# 横竖屏（竖屏，与界面一致）
orientation = portrait
fullscreen = 0

# Android 打包参数
android.api = 33
android.build_tools_version = 34.0.0
android.ndk = 25b
android.minapi = 24
android.ndk_api = 24
android.archs = arm64-v8a
android.allow_backup = False
android.private_storage = True
android.accept_sdk_license = True
android.logcat_filters = *:S python:D
android.presplash_color = #080A0F

# CI 交叉编译的原生工具（由 scripts/build_native_tools.sh 生成）：
# libffmpeg.so（FFmpeg CLI，录制/合成 mp4）、libwhispercli.so（whisper.cpp，梦话转写）
android.add_libs_arm64_v8a = libs/arm64-v8a/*.so

# 前台常驻服务（python-for-android PythonService），由 foreground_service.py 启动
services = sleepwatcher_service:sleepwatcher_service.py

# 权限：录音、相机、前台服务、通知、后台常驻、媒体读取、外部存储写入
android.permissions = RECORD_AUDIO,CAMERA,FOREGROUND_SERVICE,POST_NOTIFICATIONS,WAKE_LOCK,READ_MEDIA_VIDEO,READ_MEDIA_AUDIO,WRITE_EXTERNAL_STORAGE,READ_EXTERNAL_STORAGE

# 桌面端调试命令（buildozer android debug 之前可在电脑上直接跑 main.py）
# p4a.branch = master
# android.debug_artifact = apk

# 固定 p4a 版本：该版本使用 Python 3.11.5 + NDK 25b，与 audiostream/numpy/kivy 完全兼容
p4a.branch = v2024.01.21

[buildozer]
log_level = 2
warn_on_root = 1