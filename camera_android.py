# -*- coding: utf-8 -*-
"""Android 摄像头采集（系统 Camera1 API + pyjnius）。

原理：
  - Java 层 Camera.open() + setPreviewCallback() 在预览回调里拿到 NV21 字节；
  - 回调线程里只做“保存最新一帧引用”，避免在 UI 线程做重计算；
  - 业务线程调用 get_frame() 时把最新 NV21 转成 BGR numpy 帧（OpenCV 转换，C 速度），
    并按配置旋转 / 镜像，得到竖屏方向正确的画面，供预览显示、录制和姿态识别共用。

仅 Android 使用；桌面端仍走 OpenCV VideoCapture。
"""
import threading
import time

import numpy as np


class AndroidCamera:
    def __init__(self, index=0, width=640, height=480, fps=8, rotate=90, mirror=False):
        self.index = int(index)
        self.req_w = int(width)
        self.req_h = int(height)
        self.fps = int(fps)
        self.rotate = int(rotate) % 360
        self.mirror = bool(mirror)
        self.width = self.req_w
        self.height = self.req_h
        self._cam = None
        self._cb = None
        self._st = None
        self._lock = threading.Lock()
        self._raw = None
        self._seq = 0
        self._consumed = -1
        self._last_ts = 0.0
        self._closed = False
        self.frame_count = 0
        self.error = ''

    # ------------------------------------------------------------------ open
    def open(self):
        try:
            from jnius import autoclass, PythonJavaClass, java_method
        except Exception as e:
            self.error = 'pyjnius unavailable: %r' % (e,)
            return False
        try:
            Camera = autoclass('android.hardware.Camera')
            cam = Camera.open(self.index)
            if cam is None:
                self.error = 'Camera.open returned null'
                return False
            params = cam.getParameters()
            # 选择最接近请求尺寸的预览分辨率（不超过请求值优先）
            best = None
            try:
                sizes = params.getSupportedPreviewSizes()
                cands = []
                for i in range(sizes.size()):
                    s = sizes.get(i)
                    cands.append((int(s.width), int(s.height)))
                target_area = self.req_w * self.req_h
                cands.sort(key=lambda wh: (0 if wh[0] <= self.req_w and wh[1] <= self.req_h else 1,
                                           abs(wh[0] * wh[1] - target_area)))
                if cands:
                    best = cands[0]
            except Exception:
                best = None
            if best:
                w, h = best
                try:
                    params.setPreviewSize(w, h)
                except Exception:
                    w, h = self.req_w, self.req_h
            else:
                w, h = self.req_w, self.req_h
            # NV21（Android 默认预览格式 17）
            try:
                params.setPreviewFormat(17)
            except Exception:
                pass
            # 连续对焦（若支持）
            try:
                modes = params.getSupportedFocusModes()
                if modes is not None and modes.contains('continuous-video'):
                    params.setFocusMode('continuous-video')
            except Exception:
                pass
            try:
                cam.setParameters(params)
            except Exception:
                pass
            self.width, self.height = w, h
            self._cam = cam
            self._closed = False

            owner = self

            class _PreviewCB(PythonJavaClass):
                __javainterfaces__ = ['android/hardware/Camera$PreviewCallback']
                __javacontext__ = 'app'

                @java_method('([BLandroid/hardware/Camera;)V')
                def onPreviewFrame(self, data, camera):
                    # 在回调线程里只存引用，不做任何重计算
                    if owner._closed:
                        return
                    owner._raw = data
                    owner._seq += 1
                    owner._last_ts = time.time()

            self._cb = _PreviewCB()
            cam.setPreviewCallback(self._cb)
            # 没有 SurfaceView 时，用一个不显示的 SurfaceTexture 作为预览目标，回调才会持续出帧
            try:
                SurfaceTexture = autoclass('android.graphics.SurfaceTexture')
                self._st = SurfaceTexture(0)
                cam.setPreviewTexture(self._st)
            except Exception:
                self._st = None
            cam.startPreview()
            return True
        except Exception as e:
            self.error = repr(e)
            try:
                self.close()
            except Exception:
                pass
            return False

    # ------------------------------------------------------------------ frame
    def has_new_frame(self):
        return self._raw is not None and self._seq != self._consumed

    def get_frame(self, wait=0.0):
        """返回最新 BGR 帧（numpy uint8, HxWx3）；没有新帧返回 None。"""
        deadline = time.time() + max(0.0, float(wait))
        while True:
            if self._closed:
                return None
            raw = self._raw
            seq = self._seq
            if raw is not None and seq != self._consumed:
                self._consumed = seq
                try:
                    frame = self._decode(raw)
                    if frame is not None:
                        self.frame_count += 1
                        return frame
                except Exception:
                    pass
            if time.time() >= deadline:
                return None
            time.sleep(0.01)

    def _decode(self, raw):
        w, h = self.width, self.height
        data = bytes(raw)
        arr = np.frombuffer(data, dtype=np.uint8)
        need = w * h * 3 // 2
        if arr.size < need:
            return None
        arr = arr[:need]
        frame = None
        try:
            import cv2
            yuv = arr.reshape((h * 3 // 2, w))
            frame = cv2.cvtColor(yuv, cv2.COLOR_YUV2BGR_NV21)
        except Exception:
            frame = self._nv21_numpy(arr, w, h)
        if frame is None:
            return None
        try:
            import cv2
            rot = self.rotate
            if rot == 90:
                frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
            elif rot == 180:
                frame = cv2.rotate(frame, cv2.ROTATE_180)
            elif rot == 270:
                frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
            if self.mirror:
                frame = cv2.flip(frame, 1)
        except Exception:
            if self.rotate:
                frame = np.ascontiguousarray(np.rot90(frame, k=-(self.rotate // 90)))
            if self.mirror:
                frame = np.ascontiguousarray(frame[:, ::-1])
        return frame

    @staticmethod
    def _nv21_numpy(arr, w, h):
        """纯 numpy 的 NV21 -> BGR 回退实现。"""
        yuv = arr.reshape((h * 3 // 2, w))
        y = yuv[:h].astype(np.float32)
        uv = yuv[h:].reshape((h // 2, w // 2, 2)).astype(np.float32) - 128.0
        v = np.repeat(np.repeat(uv[:, :, 0], 2, axis=0), 2, axis=1)
        u = np.repeat(np.repeat(uv[:, :, 1], 2, axis=0), 2, axis=1)
        c = y - 16.0
        b = np.clip(1.164 * c + 2.017 * u, 0, 255)
        g = np.clip(1.164 * c - 0.392 * u - 0.813 * v, 0, 255)
        r = np.clip(1.164 * c + 1.596 * v, 0, 255)
        return np.dstack((b, g, r)).astype(np.uint8)

    # ------------------------------------------------------------------ close
    def close(self):
        self._closed = True
        cam = self._cam
        self._cam = None
        if cam is not None:
            try:
                cam.setPreviewCallback(None)
            except Exception:
                pass
            try:
                cam.stopPreview()
            except Exception:
                pass
            try:
                cam.release()
            except Exception:
                pass
        try:
            self._st = None
        except Exception:
            pass
        self._cb = None
        self._raw = None