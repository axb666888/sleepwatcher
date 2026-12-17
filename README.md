# SleepWatcher — 本地离线睡眠监测 APK（Kivy + TFLite + FFmpeg）

对标 SleepSnaps / SnoreCam：**整夜监测、本地离线、音频分类（打鼾/梦话/噪音）、摄像头体动（翻身）检测、事件时间轴、片段/整段回放、CSV 导出**。全部数据只存本机，不上传云端。

> 非医疗设备，仅作娱乐参考。

---

## 1. 目录结构

```
sleepwatcher/
├── main.py                  # Kivy 入口：4 个页面、路由、界面刷新、回放跳转
├── monitor_controller.py    # 监测总控：音频线程/视频线程/事件线程 + 录制 + 存储
├── pipeline_audio.py        # 麦克风采集、波形、TFLite 分类（缺失时信号特征回退）、whisper 转写
├── pipeline_motion.py       # 摄像头采集、MediaPipe Pose / 帧差法体动检测、曲线
├── event_engine.py          # 事件去抖动、合并、时间戳对齐
├── recorder.py              # 双录制模式：事件触发片段（环形预缓存）/ 整夜连续单文件
├── storage_manager.py       # 按日期存 events.json/clips，清理、CSV/媒体导出、空间统计
├── foreground_service.py    # Android 权限、前台常驻服务、电池优化引导
├── sleepwatcher_service.py  # Android 前台服务进程（buildozer spec 的 services 声明）
├── config_loader.py         # config.yaml 读写与路径解析
├── widgets.py               # 波形+体动曲线、事件时间轴色块、历史趋势图（Kivy 绘制）
├── ui/
│   ├── monitor.kv           # 监测主页（V1：预览+波形+曲线+时间轴+灵敏度+按钮）
│   ├── report.kv            # 报告/回放页（统计卡+播放器+事件列表+导出）
│   ├── history.kv           # 历史记录页（日期列表+7 天趋势）
│   └── settings.kv          # 设置页（模式/预缓冲/间隔/清理/开关/权限/存占用/免责）
├── assets/
│   ├── README.md            # 模型/ffmpeg/whisper 放置说明与降级逻辑
│   ├── tflite/              # 可选：ced_tiny.tflite / yamnet.tflite (+ audio_labels.txt)
│   └── whisper/             # 可选：whisper-cli + ggml-*.bin
├── config.yaml              # 默认参数
├── requirements.txt         # 桌面端依赖
├── buildozer.spec           # Android 打包配置（arm64-v8a, API 33）
└── README.md
```

数据目录：桌面在 `sleepwatcher/data/YYYY-MM-DD/`；Android 在 App 私有可写目录 `data/YYYY-MM-DD/`。
每天目录下：`events.json`（事件元信息）、`clips/`（mp4 片段或整夜单文件 `night_xxx.mp4`）、`export/`（CSV）。

---

## 2. 已实现功能（对照开发文档）

| 文档要求 | 实现位置 |
|---|---|
| 麦克风流式采集 + 实时波形 | `pipeline_audio.py`（Android: audiostream / 桌面: pyaudio→sounddevice→mock） |
| 音频分类：silence/noise/snore/speech | `AudioPipeline.classify()`：TFLite 模型优先；无模型自动回退低频自相关+频谱质心特征分类 |
| 人声→whisper 本地转写，有效文字才算梦话 | `AudioPipeline.transcribe()` + `EventEngine.tick()` 门控（转写器可用时文本为空不记事件） |
| 摄像头采集 + 体动/翻身判定 | `pipeline_motion.py`：MediaPipe Pose（可用时）否则帧差法，连续 3 帧超阈值才触发 |
| 统一时间戳对齐、事件去抖合并 | `event_engine.py`：同一事件持续命中合并，失活超过最小间隔才关闭 |
| 事件触发录制（环形预缓存 1~5s） | `recorder.py` `Recorder.begin_event`：回放预缓存帧/音频 + 实时写入 + 结束后再录 post 秒 |
| 整夜连续录制（单文件 + 事件标记） | `recorder.py` continuous 模式；停止时把所有事件 `clip_path` 指向该文件并写 `offset` |
| 关闭媒体保存只做分析 | 设置页开关 `save_media`，`Recorder.enabled=False` |
| 监测主页（预览/波形/曲线/时间轴/灵敏度/启停） | `ui/monitor.kv` + `main.py::_update_running_ui` |
| 报告回放页（统计/播放器/事件列表/点击跳转） | `ui/report.kv` + `main.py::refresh_report/play_event` |
| 历史记录页（日期卡片 + 周趋势） | `ui/history.kv` + `main.py::refresh_history` |
| 设置页（模式/预缓冲/间隔/清理/开关/权限/电池/存储/免责） | `ui/settings.kv` + `main.py` 相关回调 |
| 存储上限/空间不足自动停止 | `monitor_controller.py::_check_storage`（`min_free_mb` / `max_storage_gb`） |
| 自动清理旧数据、CSV 导出、媒体导出 | `storage_manager.py` |
| Android 权限、前台常驻通知、忽略电池优化引导 | `foreground_service.py` + `buildozer.spec` |

---

## 3. 桌面端运行（先验证功能）

```powershell
# 已在本机 D:\py311 安装：numpy pyyaml kivy opencv-python
cd sleepwatcher
D:\py311\python.exe main.py
```

- 有麦克风/摄像头：pyaudio 或 sounddevice 任一安装即可采音；未安装摄像头或没有设备时自动用占位（mock）继续运行界面。
- 听到/看到事件后点「开始监测」，事件会出现在时间轴；「报告/回放」可回放、导出；「设置」可切换模式与参数。
- 想验证录制链路：`settings` 里切到「整夜连续」，录制几分钟后停止，在 `data/<日期>/clips/` 能看到 `night_*.mp4`。

### 本机已通过的自动化验证
- 核心模块冒烟：配置读写、事件引擎（合并/梦话门控）、存储与 CSV、音频特征分类、帧差体动、事件片段录制（ffprobe 确认含 mpeg4 视频 + aac 音频，4.6s）、连续录制、关闭媒体保存。
- 界面冒烟：4 个 KV 页面全部构建成功，所有控件 id 存在，设置项/灵敏度/模式切换回调正常。

---

## 4. 打包 APK（在 Linux 或 WSL2 中执行）

Buildozer 只能运行在 Linux（Windows 建议 WSL2 Ubuntu 22.04 或官方 Docker 镜像）：

```bash
# 方式 A：官方 docker 镜像（Windows 装好 Docker Desktop 后可直接双击 build_apk.bat；Linux/macOS 用 ./build_apk.sh）
docker run --rm -v "$PWD":/home/user/hostcwd -v ~/.buildozer:/home/user/.buildozer kivy/buildozer android debug

# 方式 B：WSL/Ubuntu 原生
sudo apt update && sudo apt install -y git zip unzip openjdk-17-jdk python3-pip autoconf libtool pkg-config zlib1g-dev libncurses5-dev cmake libffi-dev libssl-dev
pip3 install --user buildozer cython==0.29.36
cd sleepwatcher
buildozer -v android debug      # 产物在 bin/sleepwatcher-0.1.0-arm64-v8a-debug.apk

# 方式 C：GitHub Actions 自动构建（免费，推荐）
# 把 sleepwatcher 目录内容作为仓库根目录推送（自带 .github/workflows/build-apk.yml），
# Actions 跑完后在 Artifacts 下载 sleepwatcher-debug-apk。
```

打包要点（已在 `buildozer.spec` 配好）：
- `android.archs = arm64-v8a`，`android.api = 33`，`android.minapi = 24`
- `requirements = python3,kivy,numpy,opencv,pyyaml,audiostream,pyjnius,android`
- `services = sleepwatcher_service:sleepwatcher_service.py`（前台常驻通知）
- 权限：`RECORD_AUDIO, CAMERA, FOREGROUND_SERVICE, POST_NOTIFICATIONS, WAKE_LOCK, READ_MEDIA_VIDEO, READ_MEDIA_AUDIO, WRITE_EXTERNAL_STORAGE, READ_EXTERNAL_STORAGE`
- `assets/` 整个目录随源码打进 APK 私有目录，程序按 `config_loader.get_asset_path` 自动定位

### 安装后真机自测清单
1. 首次启动弹出麦克风/相机/通知权限，全部允许；点「开始监测」若提示未授权，授权后重试。
2. 状态栏出现「SleepWatcher 睡眠监测运行中」常驻通知。
3. 监测页：预览画面、青色波形、绿色体动曲线随时间滚动；说话/打鼾/翻身触发时间轴色块。
4. 「设置 → 电池优化白名单」跳转系统页面允许；锁屏运行一段时间后回到 App 检查仍为监测中。
5. 「报告/回放」点击事件行回放；「导出 CSV」「导出媒体」成功（Android 导出到 `Download/SleepWatcher/<日期>/`）。
6. 「设置」切换「整夜连续」，整晚后回放长视频并点击事件跳转；切换模式时会自动重启当前监测。
7. 存储不足或达到 `max_storage_gb` 时自动停止并弹出提示。

---

## 5. 可选资源（不强制，缺失自动降级）

详见 `assets/README.md`：
- `assets/tflite/yamnet.tflite`（或 `ced_tiny.tflite` + `audio_labels.txt`）→ 替换信号特征分类，显著提高打鼾/人声准确率
- `assets/whisper/whisper-cli` + `ggml-tiny-q5_1.bin`（Android arm64 静态编译版）→ 梦话转文字
- `assets/ffmpeg-android/ffmpeg`（arm64 静态版，只需内置 mpeg4/aac 编码器）→ Android 端音视频合并；没有时用 OpenCV 写 mp4v + 独立 wav

---

## 6. 与开发文档的差异说明（必要最小改动）

1. **前台服务实现方式**：改用 python-for-android 原生支持的 `services = sleepwatcher_service:sleepwatcher_service.py` + `android.start_service(..., foreground=True)`，不手写 Java Service / 改 Manifest，打包更稳。启动后系统通知栏显示「SleepWatcher / 睡眠监测运行中」。
2. **新增 3 个辅助文件**：`monitor_controller.py`（总控线程编排）、`config_loader.py`（配置/路径）、`widgets.py`（波形/时间轴/趋势绘制），其余目录结构与文档一致；`buildozer.spec` 中的 `android.add_src = src` 已移除（无 Java 源码）。
3. **视频编码改用 ffmpeg 内置编码器**：`mpeg4 + aac`（不依赖 libvpx/libopus），任何 ffmpeg 静态构建都能用，iOS/Android 原生播放器通用 mp4。
4. **录制预缓存**：事件开始前 `pre_buffer_seconds`（1~5s）的音视频帧从内存环形缓存写入片段头，结束后再录 `post_buffer_seconds` 秒；事件 `offset` 字段记录事件起点在片段中的秒数，回放时自动跳转。

---

## 7. 已知限制与风险

- 手机厂商省电策略可能杀后台进程，无法 100% 保证熄屏整夜运行；需引导加入电池优化白名单。
- Android 端 OpenCV 摄像头采集依赖 p4a `opencv` recipe 的相机支持；若不可用会自动降级为无预览（音频/事件照常）。音频采集依赖 `audiostream` recipe。
- 夜间低光下帧差法/ Pose 准确率下降；无 MediaPipe 时默认帧差法。
- whisper 转写在主监测线程的音频循环里同步执行（仅在人声事件触发时），机型慢时可能滞后 1~3 秒。
- 仅作娱乐参考，非医疗器械。