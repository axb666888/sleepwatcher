# -*- coding: utf-8 -*-
"""事件引擎：把音频/视频识别结果聚合成带时间戳的睡眠事件。"""
import time


class EventEngine:
    """事件类型：snore（打鼾）、talking（梦话）、movement（体动/翻身）。

    tick() 每 0.25~0.5s 调一次：
      - 某类型持续命中 → 保持同一事件并刷新 ts_end
      - 某类型失活超过 min_event_gap_seconds → 关闭事件并回调 on_end
      - 失活时间小于间隔内再次命中 → 自动合并为同一个事件
    """

    def __init__(self, cfg, on_start=None, on_end=None):
        self.cfg = cfg
        self.on_start = on_start
        self.on_end = on_end
        self.gap = float(cfg.get('min_event_gap_seconds', 2))
        self.active = {}
        self.events = []

    # ---------- 对外入口 ----------
    def tick(self, now, audio=None, motion=None):
        audio = audio or {}
        motion = motion or {}
        label = audio.get('label', 'silence')
        conf = float(audio.get('conf', 0.0) or 0.0)
        transcript = str(audio.get('transcript', '') or '').strip()
        thr = float(self.cfg.get('audio_conf_threshold', 0.6))
        transcribe_enabled = bool(self.cfg.get('enable_speech_transcribe', True))
        transcribe_ok = bool(audio.get('transcribe_ok', False))

        # 打鼾
        snore_active = (label == 'snore' and conf >= thr)
        self._update('snore', now, snore_active, conf, '')

        # 梦话：人声置信达标；如果启用了转写且转写器可用，则必须有有效文字
        talk_ok = True
        if transcribe_enabled and transcribe_ok:
            talk_ok = len(transcript) > 0
        talking_active = (label == 'speech' and conf >= thr and talk_ok)
        self._update('talking', now, talking_active, conf, transcript)

        # 体动
        m_active = bool(motion.get('trigger', False))
        m_conf = min(1.0, max(0.0, float(motion.get('level', 0.0) or 0.0) / 100.0))
        self._update('movement', now, m_active, m_conf, '')

    def flush(self, now=None):
        for et in list(self.active.keys()):
            self._close(et, now)

    # ---------- 内部 ----------
    def _update(self, etype, now, active, conf, transcript):
        ev = self.active.get(etype)
        if active:
            if ev is None:
                ev = {
                    'id': '%s-%d' % (etype, int(now * 1000)),
                    'type': etype,
                    'ts_start': now,
                    'ts_end': now,
                    'duration': 0.0,
                    'confidence': round(float(conf), 3),
                    'transcript': transcript,
                    'clip_path': '',
                    'mode': '',
                    'offset': 0.0,
                }
                self.active[etype] = ev
                if self.on_start:
                    try:
                        self.on_start(ev)
                    except Exception:
                        pass
            else:
                ev['ts_end'] = now
                ev['duration'] = round(max(0.0, ev['ts_end'] - ev['ts_start']), 3)
                if conf > ev.get('confidence', 0.0):
                    ev['confidence'] = round(float(conf), 3)
                if transcript and transcript not in ev.get('transcript', ''):
                    old = ev.get('transcript', '')
                    ev['transcript'] = (old + ' ' + transcript).strip() if old else transcript
        elif ev is not None and (now - ev['ts_end']) > self.gap:
            self._close(etype)

    def _close(self, etype, now=None):
        ev = self.active.pop(etype, None)
        if ev is None:
            return
        if now is not None and ev['ts_end'] > now:
            ev['ts_end'] = now
        ev['duration'] = round(max(0.0, ev['ts_end'] - ev['ts_start']), 3)
        ev['ts_start'] = round(ev['ts_start'], 3)
        ev['ts_end'] = round(ev['ts_end'], 3)
        self.events.append(ev)
        if self.on_end:
            try:
                self.on_end(ev)
            except Exception:
                pass