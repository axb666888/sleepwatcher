# -*- coding: utf-8 -*-
"""监测控制器：串起采集 → 识别 → 事件引擎 → 录制 → 存储的整条链路。"""
import time
import threading

from pipeline_audio import AudioPipeline, rms_of
from pipeline_motion import MotionPipeline
from event_engine import EventEngine
from recorder import Recorder
from storage_manager import compute_stats


class MonitorController:
    def __init__(self, cfg, storage):
        self.cfg = cfg
        self.storage = storage
        self.running = False
        self.status = 'idle'          # idle / running
        self.stop_reason = ''
        self.date_str = None
        self.start_ts = None
        self.audio = AudioPipeline(cfg)
        self.motion = MotionPipeline(cfg)
        self.engine = None
        self.recorder = None
        self.events = []              # 已结束并持久化的事件
        self.latest_audio = {}        # {'label','conf','rms','transcript','transcribe_ok','ts'}
        self.latest_motion = {}       # {'level','trigger','ts'}
        self._threads = []
        self._stop_evt = threading.Event()
        self._persist_dirty = False
        self._last_transcribe_ts = 0.0
        self._last_transcript = ''
        self._first_event_notified = False
        self.audio_blocks = 0
        self.motion_frames = 0

    # ---------- 启动 / 停止 ----------
    def start(self):
        if self.running:
            return False
        now = time.time()
        self.date_str = time.strftime('%Y-%m-%d', time.localtime(now))
        self.start_ts = now
        self.stop_reason = ''
        self.latest_audio = {}
        self.latest_motion = {}
        self.audio_blocks = 0
        self.motion_frames = 0
        self._persist_dirty = False
        self._stop_evt.clear()

        self.audio = AudioPipeline(self.cfg)
        self.audio.open()
        self.motion = MotionPipeline(self.cfg)
        self.motion.open()

        self.events = self.storage.load_events(self.date_str)
        self.engine = EventEngine(self.cfg, on_start=self._on_event_start, on_end=self._on_event_end)
        mode = self.cfg.get('default_record_mode', 'event')
        self.recorder = Recorder(
            self.cfg, self.storage, self.date_str, mode=mode,
            fps=self.motion.fps, request_size=(self.motion.width, self.motion.height),
            sample_rate=self.audio.sr)
        self.recorder.start(now)

        self.running = True
        self.status = 'running'
        self._threads = []
        for target in (self._audio_loop, self._motion_loop, self._engine_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return True

    def stop(self):
        if not self.running:
            return
        now = time.time()
        self._stop_evt.set()
        for t in self._threads:
            try:
                t.join(timeout=2.5)
            except Exception:
                pass
        self._threads = []
        try:
            if self.engine is not None:
                self.engine.flush(now)
        except Exception:
            pass
        cont = None
        try:
            if self.recorder is not None:
                cont = self.recorder.stop(now)
        except Exception:
            cont = None
        if cont and cont.get('clip_path'):
            clip_start = float(cont.get('ts_start') or self.start_ts or now)
            for ev in self.events:
                if ev.get('mode') == 'continuous':
                    ev['clip_path'] = cont['clip_path']
                    ev['offset'] = round(max(0.0, float(ev.get('ts_start', 0)) - clip_start), 2)
        try:
            self.audio.close()
        except Exception:
            pass
        try:
            self.motion.close()
        except Exception:
            pass
        self._persist(force=True)
        self.running = False
        self.status = 'idle'

    def request_stop(self, reason):
        if not self.stop_reason:
            self.stop_reason = reason

    # ---------- 线程 ----------
    def _audio_loop(self):
        calib_target = max(0.5, float(self.cfg.get('noise_floor_calibration_seconds', 10)))
        calib_start = time.time()
        calib_rms = []
        audio_thr = float(self.cfg.get('audio_conf_threshold', 0.6))
        calibrated = False
        while not self._stop_evt.is_set():
            block = self.audio.read_block()
            if block is None:
                continue
            self.audio_blocks += 1
            ts = time.time()
            try:
                if self.recorder is not None:
                    self.recorder.push_audio(block, ts)
                self.audio.push(block)
            except Exception:
                pass
            # 底噪校准
            if not calibrated:
                calib_rms.append(rms_of(block))
                if ts - calib_start >= calib_target:
                    vals = sorted(calib_rms) if calib_rms else [0.0]
                    self.audio.noise_floor = vals[len(vals) // 2]
                    calibrated = True
                continue
            try:
                res = self.audio.classify()
                transcript = ''
                if res.get('label') == 'speech' and float(res.get('conf', 0)) >= audio_thr:
                    if (self.cfg.get('enable_speech_transcribe', True) and self.audio.transcribe_ok
                            and ts - self._last_transcribe_ts > 1.2):
                        transcript = self.audio.transcribe(self.audio.rolling)
                        self._last_transcribe_ts = ts
                        self._last_transcript = transcript
                    elif ts - self._last_transcribe_ts <= 1.2:
                        transcript = self._last_transcript
                res['transcript'] = transcript
                res['transcribe_ok'] = bool(self.audio.transcribe_ok)
                res['ts'] = ts
                self.latest_audio = res
            except Exception:
                pass

    def _motion_loop(self):
        interval = 1.0 / max(1, self.motion.fps)
        while not self._stop_evt.is_set():
            t0 = time.time()
            try:
                frame = self.motion.read_frame()
                if frame is not None:
                    self.motion_frames += 1
                    ts = time.time()
                    if self.recorder is not None:
                        self.recorder.push_frame(frame, ts)
                    res = self.motion.analyze(frame)
                    res['ts'] = ts
                    self.latest_motion = res
                else:
                    # 没读到画面（无摄像头/初始化中）按空结果处理
                    self.latest_motion = {'level': 0.0, 'trigger': False, 'ts': time.time()}
            except Exception:
                pass
            dt = time.time() - t0
            if dt < interval:
                time.sleep(interval - dt)
            else:
                time.sleep(0.01)

    def _engine_loop(self):
        while not self._stop_evt.is_set():
            now = time.time()
            try:
                a = self.latest_audio
                if not a or now - float(a.get('ts', 0)) > 1.5:
                    a = None
                m = self.latest_motion
                if not m or now - float(m.get('ts', 0)) > 1.5:
                    m = None
                self.engine.tick(now, a, m)
                if self.recorder is not None:
                    finalized = self.recorder.poll(now)
                    if finalized:
                        self._persist_dirty = True
                self._persist()
                self._check_storage()
            except Exception:
                pass
            time.sleep(0.2)

    # ---------- 事件回调（在引擎线程内执行） ----------
    def _on_event_start(self, ev):
        try:
            if self.recorder is not None:
                self.recorder.begin_event(ev, ev.get('ts_start'))
        except Exception:
            pass

    def _on_event_end(self, ev):
        try:
            if self.recorder is not None:
                self.recorder.end_event(ev, ev.get('ts_end'))
        except Exception:
            pass
        self.events.append(ev)
        self._persist_dirty = True

    def _persist(self, force=False):
        if self._persist_dirty or force:
            try:
                self.storage.save_events(self.date_str, self.events)
                self._persist_dirty = False
            except Exception:
                pass
        # 顺便回收已关闭但还想延迟收尾的片段
        try:
            if self.recorder is not None and not self.running:
                pass
        except Exception:
            pass

    def _check_storage(self):
        if self.stop_reason:
            return
        try:
            min_free_mb = float(self.cfg.get('min_free_mb', 200))
            free = self.storage.disk_free_bytes()
            if free > 0 and free < min_free_mb * 1024 * 1024:
                self.request_stop('存储空间不足（可用 < %d MB），已自动停止监测' % int(min_free_mb))
                return
            max_gb = float(self.cfg.get('max_storage_gb', 0) or 0)
            if max_gb > 0 and self.storage.total_size_bytes() > max_gb * 1024 ** 3:
                self.request_stop('数据目录已达上限 %.1f GB，已自动停止监测' % max_gb)
        except Exception:
            pass

    # ---------- 参数调整 ----------
    def set_audio_threshold(self, v):
        try:
            self.cfg['audio_conf_threshold'] = round(float(v), 3)
        except Exception:
            pass

    def set_motion_threshold(self, v):
        try:
            self.cfg['motion_threshold'] = round(float(v), 2)
            self.motion.threshold = float(v)
        except Exception:
            pass

    def set_save_media(self, enabled):
        self.cfg['save_media'] = bool(enabled)

    # ---------- UI 数据 ----------
    def get_waveform(self, n=128):
        try:
            return self.audio.waveform(n)
        except Exception:
            return [0.0] * n

    def get_motion_curve(self):
        try:
            return self.motion.curve_list(160)
        except Exception:
            return []

    def get_preview(self):
        try:
            return self.motion.latest_frame
        except Exception:
            return None

    def get_all_events(self):
        evs = list(self.events)
        try:
            if self.engine is not None:
                evs.extend(list(self.engine.active.values()))
        except Exception:
            pass
        evs.sort(key=lambda e: float(e.get('ts_start', 0)))
        return evs

    def stats(self):
        return compute_stats(self.get_all_events())

    def diag_text(self):
        """一行运行诊断：后端、实际采集计数、错误信息。"""
        try:
            a = self.audio
            m = self.motion
            parts = ['音频:%s(%d)' % (getattr(a, 'backend', '?'), int(self.audio_blocks)),
                     '相机:%s(%d)' % (getattr(m, 'camera_backend', '?'), int(self.motion_frames))]
            errs = []
            ae = str(getattr(a, 'audio_error', '') or '')
            if ae:
                errs.append('音:' + ae[-50:])
            ce = str(getattr(m, 'camera_error', '') or '')
            cam = getattr(m, '_acam', None)
            if not ce and cam is not None:
                ce = str(getattr(cam, 'error', '') or '')
            if ce:
                errs.append('视:' + ce[-60:])
            s = ' '.join(parts)
            if errs:
                s += ' ' + ' '.join(errs)
            return s
        except Exception:
            return '诊断不可用'