# -*- coding: utf-8 -*-
"""录制模块：事件触发片段录制 + 整夜连续录制，均保存同步音视频（mp4，mpeg4+aac）。

- 有 ffmpeg 可用时：视频经 ffmpeg 管道编码为 mpeg4，音频写 WAV，片段结束时合并为 mp4（aac 音频）。
- 没有 ffmpeg 时：视频退回 OpenCV VideoWriter（mp4v），音频保留独立 wav，不合并。
"""
import os
import time
import wave
import shutil
import threading
import subprocess
from pathlib import Path
from collections import deque

from config_loader import get_asset_path, get_native_lib_dir, is_android


def find_ffmpeg(cfg=None):
    cfg = cfg or {}
    cand = (cfg.get('ffmpeg_path') or '').strip()
    if cand and os.path.exists(cand):
        return cand
    if is_android():
        # 优先使用内置的 libffmpeg.so（打包在 APK lib/arm64-v8a 中，位于只读可执行目录）
        nd = get_native_lib_dir()
        if nd:
            for name in ('libffmpeg.so', 'libffmpeg_cli.so'):
                p = os.path.join(nd, name)
                if os.path.exists(p):
                    try:
                        os.chmod(p, 0o755)
                    except Exception:
                        pass
                    return p
        for name in ('ffmpeg', 'ffmpeg-android'):
            p = get_asset_path('ffmpeg-android', name)
            if os.path.exists(p):
                try:
                    os.chmod(p, 0o755)
                except Exception:
                    pass
                return p
    for name in ('ffmpeg', 'ffmpeg.exe'):
        w = shutil.which(name)
        if w:
            return w
    return None


class ClipWriter:
    """单个媒体片段写入器。"""

    def __init__(self, out_dir, base_name, fps=8, width=640, height=480, sample_rate=16000, ffmpeg_bin=None):
        self.out_dir = Path(out_dir)
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.base_name = base_name
        self.fps = max(1, int(fps))
        self.width = int(width)
        self.height = int(height)
        self.sr = int(sample_rate)
        self.ffmpeg_bin = ffmpeg_bin
        self.final_path = self.out_dir / (base_name + '.mp4')
        self.video_part = self.out_dir / ('_part_' + base_name + '.video.mp4')
        self.audio_part = self.out_dir / ('_part_' + base_name + '.audio.wav')
        self.lock = threading.RLock()
        self.mode = 'none'
        self.frame_count = 0
        self.audio_frames = 0
        self._proc = None
        self._writer = None
        self._wav = None
        self._closed = False
        self._start_video()
        self._start_audio()

    # ---------- 初始化 ----------
    def _start_video(self):
        if self.ffmpeg_bin:
            try:
                cmd = [
                    self.ffmpeg_bin, '-y', '-loglevel', 'error',
                    '-f', 'rawvideo', '-pix_fmt', 'bgr24',
                    '-s', '%dx%d' % (self.width, self.height),
                    '-r', str(self.fps), '-i', 'pipe:0',
                    '-an', '-c:v', 'mpeg4', '-q:v', '6',
                    str(self.video_part),
                ]
                self._proc = subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.mode = 'ffmpeg'
                return
            except Exception:
                self._proc = None
        try:
            import cv2
            self._writer = cv2.VideoWriter(
                str(self.video_part), cv2.VideoWriter_fourcc(*'mp4v'), float(self.fps),
                (self.width, self.height))
            if not self._writer.isOpened():
                # 当前 OpenCV 构建不带视频编码器，直接放弃，避免写出 0 字节文件
                try:
                    self._writer.release()
                except Exception:
                    pass
                self._writer = None
                self.mode = 'none'
                return
            self.mode = 'opencv'
        except Exception:
            self._writer = None
            self.mode = 'none'

    def _start_audio(self):
        try:
            self._wav = wave.open(str(self.audio_part), 'wb')
            self._wav.setnchannels(1)
            self._wav.setsampwidth(2)
            self._wav.setframerate(self.sr)
        except Exception:
            self._wav = None

    # ---------- 写入 ----------
    def write_frame(self, frame_bgr, ts=None):
        if frame_bgr is None or self._closed:
            return
        with self.lock:
            try:
                import numpy as np
                h, w = frame_bgr.shape[:2]
                if w != self.width or h != self.height:
                    try:
                        import cv2
                        frame_bgr = cv2.resize(frame_bgr, (self.width, self.height), interpolation=cv2.INTER_AREA)
                    except Exception:
                        return
                if self.mode == 'ffmpeg' and self._proc is not None and self._proc.stdin is not None:
                    try:
                        self._proc.stdin.write(frame_bgr.tobytes())
                        self.frame_count += 1
                    except Exception:
                        pass
                elif self.mode == 'opencv' and self._writer is not None:
                    try:
                        self._writer.write(frame_bgr)
                        self.frame_count += 1
                    except Exception:
                        pass
            except Exception:
                pass

    def write_audio(self, samples_int16, ts=None):
        if samples_int16 is None or len(samples_int16) == 0 or self._closed:
            return
        with self.lock:
            if self._wav is None:
                return
            try:
                self._wav.writeframes(samples_int16.astype('<i2').tobytes())
                self.audio_frames += len(samples_int16)
            except Exception:
                pass

    # ---------- 收尾 ----------
    def close(self):
        """停止写入并合并文件，返回 (clip_path, audio_path)。"""
        with self.lock:
            if self._closed:
                return str(self.final_path) if self.final_path.exists() else '', ''
            self._closed = True
            # 1) 视频编码器收尾
            if self._proc is not None:
                try:
                    if self._proc.stdin:
                        self._proc.stdin.close()
                except Exception:
                    pass
                try:
                    self._proc.wait(timeout=15)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
                self._proc = None
            if self._writer is not None:
                try:
                    self._writer.release()
                except Exception:
                    pass
                self._writer = None
            # 2) 音频收尾
            if self._wav is not None:
                try:
                    self._wav.close()
                except Exception:
                    pass
                self._wav = None

            has_video = self.video_part.exists() and self.video_part.stat().st_size > 0
            has_audio = self.audio_part.exists() and self.audio_frames > 0

            # 3) 合并为最终 mp4
            if self.ffmpeg_bin and (has_video or has_audio):
                try:
                    ok = self._mux(has_video, has_audio)
                    if ok:
                        self._cleanup_parts()
                        return str(self.final_path), ''
                except Exception:
                    pass

            # 4) 不能合并：返回现有文件
            if has_video:
                try:
                    os.replace(str(self.video_part), str(self.final_path))
                except Exception:
                    pass
                self._cleanup_audio()
                return str(self.final_path), ''
            if has_audio:
                audio_out = self.out_dir / (self.base_name + '.wav')
                try:
                    os.replace(str(self.audio_part), str(audio_out))
                except Exception:
                    pass
                return '', str(audio_out)
            self._cleanup_parts()
            return '', ''

    def _mux(self, has_video, has_audio):
        cmd = [self.ffmpeg_bin, '-y', '-loglevel', 'error']
        if has_video:
            cmd += ['-i', str(self.video_part)]
        if has_audio:
            cmd += ['-i', str(self.audio_part)]
        if has_video:
            cmd += ['-c:v', 'copy']
        if has_audio:
            cmd += ['-c:a', 'aac', '-b:a', '64k']
        if has_video and has_audio:
            cmd += ['-shortest']
        cmd += [str(self.final_path)]
        try:
            r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180)
            return r.returncode == 0 and self.final_path.exists() and self.final_path.stat().st_size > 0
        except Exception:
            return False

    def _cleanup_parts(self):
        for p in (self.video_part, self.audio_part):
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass

    def _cleanup_audio(self):
        try:
            if self.audio_part.exists():
                self.audio_part.unlink()
        except Exception:
            pass


class Recorder:
    """根据录制模式管理片段：event=事件触发片段 / continuous=整夜连续单文件。"""

    def __init__(self, cfg, storage, date_str, mode=None, fps=8, request_size=(640, 480), sample_rate=16000):
        self.cfg = cfg
        self.storage = storage
        self.date_str = str(date_str)
        self.mode = mode or cfg.get('default_record_mode', 'event')
        if self.mode not in ('event', 'continuous'):
            self.mode = 'event'
        self.enabled = bool(cfg.get('save_media', True))
        self.pre = max(0.5, float(cfg.get('pre_buffer_seconds', 3)))
        self.post = max(0.0, float(cfg.get('post_buffer_seconds', 3)))
        self.fps = max(1, int(fps))
        self.width = int(request_size[0])
        self.height = int(request_size[1])
        self.sr = int(sample_rate)
        self.ffmpeg_bin = find_ffmpeg(cfg)
        self.clips_dir = storage.clips_dir(self.date_str) if self.enabled else None
        self._lock = threading.RLock()
        self._pvideo = deque()   # (ts, frame)
        self._paudio = deque()   # (ts, bytes/samples)
        self._active = {}        # event_id -> ClipWriter
        self._pending = []       # [close_ts, event, writer]
        self._continuous = None
        self._cont_start = None
        self._seq = 0

    # ---------- 生命周期 ----------
    def start(self, ts=None):
        ts = time.time() if ts is None else ts
        if not self.enabled:
            return
        if self.mode == 'continuous' and self._continuous is None:
            try:
                self._cont_start = ts
                name = 'night_%s_%d' % (self.date_str.replace('-', ''), int(ts))
                w = ClipWriter(self.clips_dir, name, self.fps, self.width, self.height, self.sr, self.ffmpeg_bin)
                self._continuous = w
            except Exception:
                self._continuous = None

    def stop(self, ts=None):
        """结束录制。返回连续模式信息 {'clip_path':..., 'ts_start':...} 或 None。"""
        ts = time.time() if ts is None else ts
        with self._lock:
            # 未结束的事件片段直接收尾
            pending = self._pending
            self._pending = []
            for _close_ts, event, writer in pending:
                self._finalize_event(event, writer)
            for eid, writer in list(self._active.items()):
                self._active.pop(eid, None)
                try:
                    writer.close()
                except Exception:
                    pass
            cont = self._continuous
            self._continuous = None
            cont_start = self._cont_start
            self._cont_start = None
        if cont is not None:
            clip_path, _audio = cont.close()
            return {'clip_path': clip_path, 'ts_start': cont_start, 'ts_end': ts}
        return None

    # ---------- 数据写入 ----------
    def push_frame(self, frame_bgr, ts):
        if not self.enabled or frame_bgr is None:
            return
        with self._lock:
            # 预缓存
            self._pvideo.append((ts, frame_bgr))
            limit = ts - self.pre - 0.5
            while self._pvideo and self._pvideo[0][0] < limit:
                self._pvideo.popleft()
            if self._continuous is not None:
                self._continuous.write_frame(frame_bgr, ts)
            for w in self._active.values():
                w.write_frame(frame_bgr, ts)

    def push_audio(self, samples_int16, ts):
        if not self.enabled or samples_int16 is None or len(samples_int16) == 0:
            return
        with self._lock:
            self._paudio.append((ts, samples_int16))
            limit = ts - self.pre - 0.5
            while self._paudio and self._paudio[0][0] < limit:
                self._paudio.popleft()
            if self._continuous is not None:
                self._continuous.write_audio(samples_int16, ts)
            for w in self._active.values():
                w.write_audio(samples_int16, ts)

    # ---------- 事件片段 ----------
    def begin_event(self, event, ts=None):
        if not self.enabled or event is None:
            return
        ts = float(ts if ts is not None else event.get('ts_start', time.time()))
        with self._lock:
            if self.mode == 'continuous':
                event['mode'] = 'continuous'
                return
            try:
                self._seq += 1
                name = 'clip_%s_%s_%d' % (event.get('type', 'ev'), self.date_str.replace('-', ''), int(ts * 1000) + self._seq)
                w = ClipWriter(self.clips_dir, name, self.fps, self.width, self.height, self.sr, self.ffmpeg_bin)
                # 回放预缓存（事件开始前的音视频）
                for fts, frame in list(self._pvideo):
                    w.write_frame(frame, fts)
                for ats, samples in list(self._paudio):
                    w.write_audio(samples, ats)
                self._active[event.get('id')] = w
                event['mode'] = 'event'
                event['offset'] = round(max(0.0, ts - float(self._pvideo[0][0])) if self._pvideo else 0.0, 2)
            except Exception:
                event['mode'] = 'event'

    def end_event(self, event, ts=None):
        if not self.enabled or event is None:
            return
        ts = float(ts if ts is not None else event.get('ts_end', time.time()))
        with self._lock:
            eid = event.get('id')
            writer = self._active.pop(eid, None)
            if writer is not None:
                self._pending.append([ts + self.post, event, writer])

    def poll(self, now):
        """检查延时收尾的片段。返回本次已落盘的事件列表（调用方负责持久化）。"""
        finalized = []
        if not self.enabled:
            return finalized
        with self._lock:
            still = []
            for close_ts, event, writer in self._pending:
                if now >= close_ts:
                    self._finalize_event(event, writer)
                    finalized.append(event)
                else:
                    still.append([close_ts, event, writer])
            self._pending = still
        return finalized

    def _finalize_event(self, event, writer):
        try:
            clip_path, audio_path = writer.close()
            if clip_path:
                event['clip_path'] = clip_path
            if audio_path:
                event['audio_path'] = audio_path
        except Exception:
            pass

    def flush_pending(self):
        """强制收尾所有待关闭片段。"""
        with self._lock:
            pending = self._pending
            self._pending = []
        for _close_ts, event, writer in pending:
            self._finalize_event(event, writer)