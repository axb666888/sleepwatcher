# -*- coding: utf-8 -*-
"""Android 原生录音采集（android.media.AudioRecord + pyjnius）。

替代 p4a audiostream（在部分真机上打不开或读不到数据），直接调用系统 AudioRecord：
  - 16kHz / 单声道 / PCM 16bit
  - 业务线程 read_block() 里阻塞读取并累计满一块 int16 数据
"""
import time
import numpy as np


class AndroidAudioRecord:
    def __init__(self, sample_rate=16000, block_samples=8000):
        self.sr = int(sample_rate)
        self.block_samples = int(block_samples)
        self._rec = None
        self._buf = None
        self._opened = False
        self.error = ''

    def open(self):
        try:
            from jnius import autoclass
            AudioRecord = autoclass('android.media.AudioRecord')
            AudioFormat = autoclass('android.media.AudioFormat')
            ch = AudioFormat.CHANNEL_IN_MONO
            enc = AudioFormat.ENCODING_PCM_16BIT
            try:
                min_buf = int(AudioRecord.getMinBufferSize(self.sr, ch, enc))
            except Exception:
                min_buf = 4096
            buf_bytes = max(min_buf, self.block_samples * 2) * 2
            rec = AudioRecord(1, self.sr, ch, enc, buf_bytes)  # 1 = MediaRecorder.AudioSource.MIC
            state = int(rec.getState())
            if state != 1:  # STATE_INITIALIZED
                self.error = 'AudioRecord state=%s' % state
                try:
                    rec.release()
                except Exception:
                    pass
                return False
            rec.startRecording()
            rs = int(rec.getRecordingState())
            if rs != 3:  # RECORDSTATE_RECORDING
                self.error = 'AudioRecord recordingState=%s' % rs
                try:
                    rec.stop()
                    rec.release()
                except Exception:
                    pass
                return False
            self._rec = rec
            self._buf = bytearray(3200)
            self._opened = True
            return True
        except Exception as e:
            self.error = repr(e)
            self._opened = False
            return False

    def read_block(self):
        """阻塞读取 block_samples 个 int16 采样；失败返回 None。"""
        if not self._opened or self._rec is None:
            return None
        need = self.block_samples * 2
        out = bytearray()
        deadline = time.time() + max(0.8, self.block_samples / float(self.sr) * 2.5)
        try:
            while len(out) < need and time.time() < deadline:
                want = min(len(self._buf), need - len(out))
                n = int(self._rec.read(self._buf, 0, want))
                if n > 0:
                    out.extend(self._buf[:n])
                elif n < 0:
                    self.error = 'AudioRecord.read=%s' % n
                    time.sleep(0.05)
                else:
                    time.sleep(0.005)
        except Exception as e:
            self.error = repr(e)
            time.sleep(0.05)
        if len(out) < 2:
            return None
        if len(out) < need:
            out.extend(b'\x00' * (need - len(out)))
        return np.frombuffer(bytes(out[:need]), dtype=np.int16).copy()

    def close(self):
        self._opened = False
        rec = self._rec
        self._rec = None
        if rec is not None:
            try:
                rec.stop()
            except Exception:
                pass
            try:
                rec.release()
            except Exception:
                pass
        self._buf = None