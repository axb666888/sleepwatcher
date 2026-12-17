# SleepWatcher 资源目录说明

程序会在此目录下按需加载可选资源；**缺少任何资源时程序都不会崩溃**，会自动降级（见下）。

## assets/tflite/  音频事件分类模型（可选，强烈建议）

- 支持文件名：`ced_tiny.tflite`、`yamnet.tflite`、`audio.tflite`（按顺序查找）
- 输入支持两种形态（自动识别）：
  - 波形输入：`[1, N]`，N ≥ 4000（如 YAMNet TFLite：`[1, 15600]`，16kHz 单声道波形）
  - 频谱输入：`[1, 96, 64]`（log-mel，程序内置计算）
- 输出：`[1, 521]`（AudioSet 521 类，默认 `38=Snoring`、`0~4=Speech`）
- 若模型是其它类别数，请在**同目录**放 `audio_labels.txt`：每行一个类别名（可带 `0 ` 这样的下标前缀），程序按名称匹配
  - 含 `snor` → 打鼾
  - 含 `speech` / `talk` / `conversation` → 人声（梦话候选）
- 推荐来源：TensorFlow Hub 的 `yamnet` TFLite 版（或自行导出的 CED-tiny TFLite）

**降级逻辑**：没有模型时使用 `pipeline_audio.py` 内的信号特征分类（低频自相关峰→鼾声；过零率+频谱质心→人声；其余→噪音）。可用，但准确率低于模型。

## assets/whisper/  梦话本地转写（可选）

- 可执行文件：`whisper-cli` 或 `main`（Android 需 arm64 静态构建；桌面端 `whisper-cli.exe` / `main.exe`）
- 模型文件（任一）：`ggml-tiny-q5_1.bin`、`ggml-tiny.en-q5_1.bin`、`ggml-tiny.bin`、`ggml-base-q5_1.bin`、`ggml-base.bin`
- 调用方式：`whisper-cli -m <model> -f <wav> -l zh -nt -np -otxt -of <prefix>`

**降级逻辑**：缺失时不转写；梦话事件仍可由人声分类直接标记（`transcript` 为空）。若二者都有，必须转写出有效文字才记为梦话（符合需求文档）。

## assets/ffmpeg-android/ffmpeg  Android 录制编码（可选）

- 放置 arm64 静态编译的 `ffmpeg` 可执行文件（含内置编码器 `mpeg4`、`aac` 即可，无需 libvpx/libopus）。
- 也可在 `config.yaml` 的 `ffmpeg_path` 指定任意可执行路径；桌面端会自动查找 PATH 里的 `ffmpeg`。

**降级逻辑**：找不到 ffmpeg 时，视频用 OpenCV `VideoWriter(mp4v)` 写入 `.mp4`，音频单独写 `.wav`，不合并。