# -*- coding: utf-8 -*-
"""音频管线：麦克风采集 → 波形数据 → 音频事件分类（TFLite 模型优先，缺失时用信号特征回退）→ 梦话转写（whisper.cpp 可选）。"""
import os
import time
import wave
import queue
import ssl
import hashlib
import tempfile
import threading
import subprocess
from pathlib import Path

import numpy as np

from config_loader import get_asset_path, get_app_root, get_native_lib_dir, is_android

WHISPER_MODEL_NAME = 'ggml-base-q5_1.bin'
WHISPER_MODEL_SHA256 = '422f1ae452ade6f30a004d7e5c6a43195e4433bc370bf23fac9cc591f01a8898'
WHISPER_MODEL_URLS = (
    'https://hf-mirror.com/ggerganov/whisper.cpp/resolve/main/' + WHISPER_MODEL_NAME,
    'https://huggingface.co/ggerganov/whisper.cpp/resolve/main/' + WHISPER_MODEL_NAME,
)
_DL_LOCK = threading.Lock()
_DL_ACTIVE = [False]


def rms_of(samples):
    if samples is None or len(samples) == 0:
        return 0.0
    x = samples.astype(np.float32) / 32768.0
    return float(np.sqrt(np.mean(x * x)))


class AudioPipeline:
    def __init__(self, cfg, root=None):
        self.cfg = cfg
        self.root = root
        self.sr = int(cfg.get('sample_rate', 16000))
        self.block_sec = float(cfg.get('audio_block_seconds', 0.5))
        self.block_samples = max(256, int(self.sr * self.block_sec))
        self.window_sec = float(cfg.get('audio_window_seconds', 1.5))
        self.window_samples = max(self.block_samples, int(self.sr * self.window_sec))
        self.backend = 'none'
        self.audio_error = ''
        self._closed = False
        self._ar = None
        self._pa = None
        self._pa_stream = None
        self._sd_stream = None
        self._sd_queue = None
        self._an_stream = None
        self.rolling = np.zeros(self.window_samples, dtype=np.int16)
        self.wave_len = int(self.sr * 2)
        self.wave_rolling = np.zeros(self.wave_len, dtype=np.int16)
        self.noise_floor = 0.0
        self.last_transcribe_ts = 0.0
        self.last_transcript = ''
        # TFLite 音频分类模型
        self.interp = None
        self.inp = None
        self.out = None
        self.use_model = False
        self.labels = None
        self._load_model()
        # whisper.cpp
        self.whisper_bin = None
        self.whisper_model = None
        self.transcribe_ok = False
        self._dl_running = False
        self._tr_queue = queue.Queue(maxsize=2)
        self._find_whisper()
        # 后台转写线程：whisper 推理较慢，不能阻塞音频采集/分类主循环
        try:
            self._tr_thread = threading.Thread(target=self._transcribe_worker, name='whisper-tr', daemon=True)
            self._tr_thread.start()
        except Exception:
            self._tr_thread = None

    # ---------- 打开 / 关闭 ----------
    def open(self):
        self._closed = False
        if is_android():
            # 1) 原生 AudioRecord（真机最稳）
            try:
                from audio_android import AndroidAudioRecord
                ar = AndroidAudioRecord(sample_rate=self.sr, block_samples=self.block_samples)
                if ar.open():
                    self._ar = ar
                    self.backend = 'audiorecord'
                    return True
                else:
                    self.audio_error = getattr(ar, 'error', '')
            except Exception as e:
                self.audio_error = repr(e)
            # 2) p4a audiostream 兜底
            if self._open_audiostream():
                self.backend = 'audiostream'
                return True
        if self._open_pyaudio():
            self.backend = 'pyaudio'
            return True
        if self._open_sounddevice():
            self.backend = 'sounddevice'
            return True
        self.backend = 'mock'
        return False

    def close(self):
        self._closed = True
        try:
            if self._ar is not None:
                self._ar.close()
        except Exception:
            pass
        self._ar = None
        try:
            if self._pa_stream is not None:
                self._pa_stream.stop_stream()
                self._pa_stream.close()
        except Exception:
            pass
        try:
            if self._pa is not None:
                self._pa.terminate()
        except Exception:
            pass
        try:
            if self._sd_stream is not None:
                self._sd_stream.stop()
                self._sd_stream.close()
        except Exception:
            pass
        self._pa_stream = None
        self._pa = None
        self._sd_stream = None

    def _open_pyaudio(self):
        try:
            import pyaudio
            pa = pyaudio.PyAudio()
            stream = pa.open(format=pyaudio.paInt16, channels=1, rate=self.sr, input=True,
                             frames_per_buffer=self.block_samples)
            self._pa = pa
            self._pa_stream = stream
            return True
        except Exception:
            self._pa = None
            self._pa_stream = None
            return False

    def _open_sounddevice(self):
        try:
            import sounddevice as sd
            q = queue.Queue(maxsize=64)

            def _cb(indata, frames, t, status):
                try:
                    q.put_nowait(np.frombuffer(bytes(indata), dtype=np.int16).copy())
                except Exception:
                    pass

            stream = sd.InputStream(samplerate=self.sr, channels=1, dtype='int16',
                                    blocksize=self.block_samples, callback=_cb)
            stream.start()
            self._sd_stream = stream
            self._sd_queue = q
            return True
        except Exception:
            self._sd_stream = None
            self._sd_queue = None
            return False

    def _open_audiostream(self):
        try:
            from audiostream import get_input
            try:
                self._an_stream = get_input(sample_rate=self.sr, channels=1, buffersize=self.block_samples * 2)
            except TypeError:
                self._an_stream = get_input()
            return self._an_stream is not None
        except Exception:
            self._an_stream = None
            return False

    # ---------- 采样读取 ----------
    def read_block(self):
        """返回 int16 numpy 数组（block_samples 长度）；无数据返回 None。"""
        if self._closed:
            return None
        try:
            if self.backend == 'audiorecord' and self._ar is not None:
                return self._ar.read_block()
            if self.backend == 'pyaudio':
                data = self._pa_stream.read(self.block_samples, exception_on_overflow=False)
                return np.frombuffer(data, dtype=np.int16)[: self.block_samples].copy()
            if self.backend == 'sounddevice':
                try:
                    return self._sd_queue.get(timeout=max(0.6, self.block_sec * 1.5))
                except queue.Empty:
                    return None
            if self.backend == 'audiostream':
                return self._read_audiostream()
            # mock：无可用麦克风时按真实时长返回静音块，保证主循环节奏
            time.sleep(self.block_sec)
            return np.zeros(self.block_samples, dtype=np.int16)
        except Exception:
            time.sleep(0.05)
            return None

    def _read_audiostream(self):
        need = self.block_samples * 2
        buf = bytearray()
        deadline = time.time() + max(0.7, self.block_sec * 1.4)
        while len(buf) < need and time.time() < deadline and not self._closed:
            if hasattr(self._an_stream, 'poll'):
                try:
                    self._an_stream.poll()
                except Exception:
                    pass
            chunk = None
            try:
                chunk = self._an_stream.read()
            except Exception:
                chunk = None
            if chunk:
                buf.extend(chunk)
            else:
                time.sleep(0.01)
        if not buf:
            return None
        return np.frombuffer(bytes(buf[:need]), dtype=np.int16).copy()

    # ---------- 缓冲更新 ----------
    def push(self, block):
        if block is None or len(block) == 0:
            return
        n = len(block)
        if n >= self.window_samples:
            self.rolling[:] = block[-self.window_samples:]
        else:
            self.rolling = np.concatenate([self.rolling[n:], block])
        if n >= self.wave_len:
            self.wave_rolling[:] = block[-self.wave_len:]
        else:
            self.wave_rolling = np.concatenate([self.wave_rolling[n:], block])

    def waveform(self, n=128):
        """给 UI 的归一化波形（0~1）。"""
        buf = self.wave_rolling
        total = len(buf)
        if total == 0:
            return [0.0] * n
        step = max(1, total // n)
        out = []
        for i in range(n):
            seg = buf[i * step:(i + 1) * step]
            if len(seg) == 0:
                out.append(0.0)
                continue
            v = float(np.max(np.abs(seg.astype(np.int32)))) / 32768.0
            out.append(round(min(1.0, v * 2.2), 3))
        return out

    # ---------- 分类 ----------
    def classify(self, window=None):
        win = self.rolling if window is None else window
        if win is None or len(win) == 0:
            return {'label': 'silence', 'conf': 0.0, 'rms': 0.0}
        rms = rms_of(win)
        thr = max(0.006, self.noise_floor * 1.6)
        if rms < thr:
            return {'label': 'silence', 'conf': 0.95, 'rms': round(rms, 4)}
        if self.use_model:
            try:
                res = self._tflite_classify(win, rms)
                if res:
                    return res
            except Exception:
                pass
        return self._heuristic_classify(win, rms)

    def _heuristic_classify(self, win, rms):
        """无模型时的信号特征回退：低频周期性 → 鼾声候选；中频+过零率 → 人声候选；其余 → 噪音。"""
        f = win.astype(np.float32) / 32768.0
        xc = f - f.mean()
        denom = float(np.dot(xc, xc)) + 1e-9
        # 自相关峰（50~320Hz 周期）
        ac = np.correlate(xc, xc, mode='full')[len(xc) - 1:]
        lo = max(1, int(self.sr / 320))
        hi = min(len(ac) - 1, int(self.sr / 60))
        peak = float(ac[lo:hi].max() / denom) if hi > lo else 0.0
        # 频谱质心
        spec = np.abs(np.fft.rfft(xc * np.hanning(len(xc))))
        freqs = np.fft.rfftfreq(len(xc), 1.0 / self.sr)
        centroid = float((spec * freqs).sum() / (spec.sum() + 1e-9))
        zcr = float(np.mean(np.abs(np.diff(np.sign(xc))) > 0))
        snore_score = max(0.0, (peak - 0.22) / 0.45) * min(1.0, rms / 0.03)
        if snore_score >= 0.45 and rms >= 0.012:
            return {'label': 'snore', 'conf': round(min(0.95, 0.5 + snore_score * 0.45), 3), 'rms': round(rms, 4)}
        if 300 < centroid < 3200 and zcr > 0.03 and rms >= max(0.012, self.noise_floor * 1.8):
            return {'label': 'speech', 'conf': round(min(0.9, 0.5 + min(1.0, rms / 0.08) * 0.35), 3), 'rms': round(rms, 4)}
        return {'label': 'noise', 'conf': 0.5, 'rms': round(rms, 4)}

    # ---------- TFLite 模型 ----------
    def _load_model(self):
        path = None
        for name in ('ced_tiny.tflite', 'yamnet.tflite', 'audio.tflite'):
            p = Path(get_asset_path('tflite', name, root=self.root))
            if p.exists():
                path = p
                break
        if path is None:
            return
        try:
            try:
                from tflite_runtime.interpreter import Interpreter
            except Exception:
                from tensorflow.lite.python.interpreter import Interpreter
            interp = Interpreter(model_path=str(path))
            interp.allocate_tensors()
            inp = interp.get_input_details()[0]
            out = interp.get_output_details()[0]
            out_n = int(np.prod(out['shape'][1:])) if len(out['shape']) > 1 else int(out['shape'][0])
            labels = self._read_labels(path.with_name('audio_labels.txt'))
            # 没标签文件时只接受标准 AudioSet 521 类输出
            if labels is None and out_n != 521:
                return
            self.interp = interp
            self.inp = inp
            self.out = out
            self.labels = labels
            self.use_model = True
        except Exception:
            self.use_model = False

    @staticmethod
    def _read_labels(path):
        try:
            if not Path(path).exists():
                return None
            lines = Path(path).read_text(encoding='utf-8', errors='ignore').splitlines()
            labels = []
            for line in lines:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(' ', 1)
                if len(parts) == 2 and parts[0].replace('#', '').replace('$', '').isdigit():
                    labels.append(parts[1].strip())
                else:
                    labels.append(line)
            return labels or None
        except Exception:
            return None

    def _label_indices(self, n):
        snore_idx, speech_idx = [], []
        if self.labels and len(self.labels) == n:
            for i, l in enumerate(self.labels):
                low = l.lower()
                if 'snor' in low:
                    snore_idx.append(i)
                elif 'speech' in low or 'talk' in low or 'conversation' in low or 'whisper' in low:
                    speech_idx.append(i)
            return snore_idx, speech_idx
        if n == 521:
            return [38], [0, 1, 2, 3, 4]
        return [], []

    @staticmethod
    def _frame_signal(x, frame_len=400, hop=160, frames=96):
        need = frames * hop + frame_len
        if len(x) < need:
            x = np.concatenate([np.zeros(need - len(x), dtype=np.float32), x])
        elif len(x) > need:
            x = x[-need:]
        idx = np.arange(frame_len)[None, :] + (np.arange(frames) * hop)[:, None]
        return x[idx] * np.hanning(frame_len)[None, :].astype(np.float32)

    def _log_mel(self, x, n_mels=64, frames=96):
        framed = self._frame_signal(x.astype(np.float32), 400, 160, frames)
        spec = np.abs(np.fft.rfft(framed, n=512)) ** 2
        freqs = np.fft.rfftfreq(512, 1.0 / self.sr)
        mel = np.zeros((frames, n_mels), dtype=np.float32)
        edges = np.linspace(125.0, min(7500.0, self.sr / 2.0 - 100.0), n_mels + 2)
        for i in range(n_mels):
            lo, ce, hi = edges[i], edges[i + 1], edges[i + 2]
            w = np.maximum(0.0, np.minimum((freqs - lo) / max(ce - lo, 1e-6), (hi - freqs) / max(hi - ce, 1e-6)))
            mel[:, i] = spec.dot(w)
        return np.log(mel + 1e-6).astype(np.float32)

    def _tflite_classify(self, win, rms):
        x = win.astype(np.float32) / 32768.0
        shape = [int(d) for d in self.inp['shape']]
        dtype = self.inp['dtype']
        is_wave = (len(shape) == 2 and shape[1] >= 4000) or (len(shape) == 1 and shape[0] >= 4000)
        if is_wave:
            # 波形输入（如 YAMNet [15600] 或 [1, 15600]）
            n = shape[-1]
            if len(x) >= n:
                xin = x[-n:]
            else:
                xin = np.concatenate([np.zeros(n - len(x), dtype=np.float32), x])
            xin = xin.reshape(shape).astype(dtype)
        elif len(shape) >= 3 and shape[-1] <= 256:
            # 频谱输入（如 [1, 96, 64]）
            frames = shape[1] if len(shape) == 3 else shape[1]
            mels = shape[-1]
            mel = self._log_mel(x, n_mels=mels, frames=min(96, max(8, frames)))
            if mel.shape[0] != frames:
                pad = np.zeros((frames, mels), dtype=np.float32)
                k = min(frames, mel.shape[0])
                pad[:k] = mel[:k]
                mel = pad
            xin = mel.reshape(shape).astype(dtype)
        else:
            return None
        self.interp.set_tensor(self.inp['index'], xin)
        self.interp.invoke()
        scores = np.asarray(self.interp.get_tensor(self.out['index'])).astype(np.float32)
        scores = scores.reshape(-1, scores.shape[-1])
        if scores.shape[0] > 1:
            scores = scores.mean(axis=0)
        else:
            scores = scores[0]
        n = len(scores)
        snore_idx, speech_idx = self._label_indices(n)
        snore = float(scores[snore_idx].max()) if snore_idx else 0.0
        speech = float(scores[speech_idx].max()) if speech_idx else 0.0
        top_score = float(scores.max())
        if snore >= 0.3 and snore >= speech:
            return {'label': 'snore', 'conf': round(min(1.0, snore + 0.1), 3), 'rms': round(rms, 4)}
        if speech >= 0.3:
            return {'label': 'speech', 'conf': round(min(1.0, speech + 0.1), 3), 'rms': round(rms, 4)}
        return {'label': 'noise', 'conf': round(top_score, 3), 'rms': round(rms, 4)}

    # ---------- 梦话转写 ----------
    def _model_dirs(self):
        dirs = []
        if self.root:
            dirs.append(Path(self.root) / 'assets' / 'whisper')
        dirs.append(Path(__file__).resolve().parent / 'assets' / 'whisper')
        try:
            dirs.append(Path(get_app_root()) / 'models' / 'whisper')
            dirs.append(Path(get_app_root()) / 'assets' / 'whisper')
        except Exception:
            pass
        return dirs

    def _find_whisper(self):
        # 1) 二进制：Android 优先使用内置 libwhispercli.so（APK lib/arm64-v8a）
        nd = get_native_lib_dir()
        if nd:
            for name in ('libwhispercli.so', 'libwhisper.so'):
                p = Path(nd) / name
                if p.exists():
                    self.whisper_bin = str(p)
                    try:
                        os.chmod(self.whisper_bin, 0o755)
                    except Exception:
                        pass
                    break
        if not self.whisper_bin:
            names_bin = ('whisper-cli.exe', 'whisper-cli', 'main.exe', 'main')
            for name in names_bin:
                p = Path(get_asset_path('whisper', name, root=self.root))
                if p.exists():
                    self.whisper_bin = str(p)
                    try:
                        os.chmod(self.whisper_bin, 0o755)
                    except Exception:
                        pass
                    break
        # 2) 模型：assets 内置 → 应用可写目录（首次使用自动下载）
        names_model = ('ggml-tiny-q5_1.bin', 'ggml-tiny.en-q5_1.bin', 'ggml-tiny.bin',
                       WHISPER_MODEL_NAME, 'ggml-base.bin')
        for d in self._model_dirs():
            if not d.is_dir():
                continue
            for name in names_model:
                p = d / name
                try:
                    if p.exists() and p.stat().st_size > 10 * 1024 * 1024:
                        self.whisper_model = str(p)
                        break
                except Exception:
                    pass
            if self.whisper_model:
                break
        self.transcribe_ok = bool(self.whisper_bin and self.whisper_model)
        if self.whisper_bin and not self.whisper_model and self.cfg.get('whisper_auto_download', True):
            self._start_model_download()

    def _start_model_download(self):
        # 全局只允许一个下载线程（避免界面构建和点击开始时重复下载同一 .part 文件）
        with _DL_LOCK:
            if _DL_ACTIVE[0]:
                self._dl_running = True
                return
            _DL_ACTIVE[0] = True
            self._dl_running = True
        try:
            t = threading.Thread(target=self._download_model_worker, name='whisper-dl', daemon=True)
            t.start()
        except Exception:
            self._dl_running = False
            with _DL_LOCK:
                _DL_ACTIVE[0] = False

    def _download_model_worker(self):
        tmp = None
        try:
            d = Path(get_app_root()) / 'models' / 'whisper'
            d.mkdir(parents=True, exist_ok=True)
            final = d / WHISPER_MODEL_NAME
            tmp = d / (WHISPER_MODEL_NAME + '.part')
            try:
                import urllib.request
                ctx = ssl._create_unverified_context()  # 下载后校验 SHA256，不依赖系统 CA
                for url in WHISPER_MODEL_URLS:
                    try:
                        req = urllib.request.Request(url, headers={'User-Agent': 'SleepWatcher/0.3'})
                        h = hashlib.sha256()
                        size = 0
                        with urllib.request.urlopen(req, timeout=30, context=ctx) as r, open(str(tmp), 'wb') as f:
                            while True:
                                chunk = r.read(65536)
                                if not chunk:
                                    break
                                f.write(chunk)
                                h.update(chunk)
                                size += len(chunk)
                        if size > 20 * 1024 * 1024 and h.hexdigest().lower() == WHISPER_MODEL_SHA256:
                            os.replace(str(tmp), str(final))
                            self.whisper_model = str(final)
                            self.transcribe_ok = True
                            print('WHISPER model ready:', final)
                            break
                        print('WHISPER model checksum/size mismatch', url, size)
                    except Exception as e:
                        print('WHISPER download failed', url, repr(e))
            except Exception as e:
                print('WHISPER download error', repr(e))
        except Exception as e:
            print('WHISPER download error', repr(e))
        finally:
            try:
                if tmp is not None and os.path.exists(str(tmp)):
                    os.remove(str(tmp))
            except Exception:
                pass
            self._dl_running = False
            with _DL_LOCK:
                _DL_ACTIVE[0] = False

    def _transcribe_worker(self):
        while True:
            win = self._tr_queue.get()
            if win is None:
                break
            if not self.transcribe_ok:
                continue
            try:
                txt = self._run_whisper(win)
            except Exception:
                txt = ''
            self.last_transcribe_ts = time.time()
            self.last_transcript = txt

    def _run_whisper(self, win):
        """同步执行一次 whisper.cpp 转写（只应由后台线程或测试直接调用）。"""
        if win is None or len(win) == 0:
            return ''
        wav_path = None
        txt_path = None
        try:
            fd, wav_path = tempfile.mkstemp(suffix='.wav', prefix='sw_talk_')
            os.close(fd)
            with wave.open(wav_path, 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(self.sr)
                w.writeframes(np.asarray(win, dtype=np.int16).tobytes())
            prefix = wav_path[:-4]
            txt_path = prefix + '.txt'
            cmd = [
                self.whisper_bin, '-m', self.whisper_model, '-f', wav_path,
                '-l', str(self.cfg.get('whisper_language', 'zh')),
                '-t', '4', '-nt', '-np', '-otxt', '-of', prefix,
            ]
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
            txt = ''
            if os.path.exists(txt_path):
                txt = Path(txt_path).read_text(encoding='utf-8', errors='ignore')
            txt = ' '.join(txt.replace('\n', ' ').split()).strip()
            if txt in ('', '.', '。', '谢谢', '谢谢观看', '字幕', '谢谢大家', '[BLANK_AUDIO]'):
                txt = ''
            return txt
        except Exception:
            return ''
        finally:
            for p in (wav_path, txt_path):
                try:
                    if p and os.path.exists(p):
                        os.remove(p)
                except Exception:
                    pass

    def transcribe(self, window=None):
        """提交一段音频到后台 whisper 转写，立即返回上一次的转写结果（不阻塞采集循环）。"""
        if not self.cfg.get('enable_speech_transcribe', True):
            return ''
        if not self.transcribe_ok:
            return ''
        win = self.rolling if window is None else window
        if win is None or len(win) == 0:
            return ''
        now = time.time()
        if now - self.last_transcribe_ts < 1.2:
            return self.last_transcript
        self.last_transcribe_ts = now
        try:
            self._tr_queue.put_nowait(np.array(win, dtype=np.int16, copy=True))
        except Exception:
            pass
        return self.last_transcript