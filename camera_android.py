# -*- coding: utf-8 -*-
"""Android 摄像头采集（系统 Camera1 API + pyjnius）。

真机兼容性关键点：
  - 在 Android UI 线程打开 Camera，并用一个 1x1 像素的隐藏 SurfaceView 的 SurfaceHolder 作为预览目标；
    （很多真机不允许用 SurfaceTexture(0) 这种“无消费端”假 Surface，startPreview 会失败或回调停住）
  - surfaceCreated 回调里调用 setPreviewDisplay(holder) → setPreviewCallback() → startPreview()；
  - onPreviewFrame 回调里只保存 NV21 ByteArray 引用，业务线程 get_frame() 时再转 BGR / 旋转 / 镜像。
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
        self._holder_cb = None
        self._sv = None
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
            activity = autoclass('org.kivy.android.PythonActivity').mActivity

            def _mk_runnable(fn):
                class _R(PythonJavaClass):
                    __javainterfaces__ = ['java/lang/Runnable']
                    __javacontext__ = 'app'

                    @java_method('()V')
                    def run(self):
                        try:
                            fn()
                        except Exception as e:
                            self.error = 'ui task: %r' % (e,)
                return _R()

            holder = {}
            done = threading.Event()
            self.error = ''
            self._closed = False
            owner = self

            def _open_on_ui():
                try:
                    Camera = autoclass('android.hardware.Camera')
                    cam = Camera.open(owner.index)
                    if cam is None:
                        owner.error = 'Camera.open returned null'
                        done.set()
                        return
                    params = cam.getParameters()
                    best = None
                    try:
                        sizes = list(params.getSupportedPreviewSizes())
                        cands = [(int(s.getWidth()), int(s.getHeight())) for s in sizes]
                        target_area = owner.req_w * owner.req_h
                        cands.sort(key=lambda wh: (0 if wh[0] <= owner.req_w and wh[1] <= owner.req_h else 1,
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
                            w, h = owner.req_w, owner.req_h
                    else:
                        w, h = owner.req_w, owner.req_h
                    try:
                        params.setPreviewFormat(17)  # NV21
                    except Exception:
                        pass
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
                    owner.width, owner.height = w, h
                    owner._cam = cam
                    holder['cam'] = cam

                    class _PreviewCB(PythonJavaClass):
                        __javainterfaces__ = ['android/hardware/Camera$PreviewCallback']
                        __javacontext__ = 'app'

                        @java_method('([BLandroid/hardware/Camera;)V')
                        def onPreviewFrame(self, data, camera):
                            if owner._closed:
                                return
                            owner._raw = data
                            owner._seq += 1
                            owner._last_ts = time.time()

                    cb = _PreviewCB()
                    owner._cb = cb
                    holder['cb'] = cb

                    SurfaceView = autoclass('android.view.SurfaceView')
                    SurfaceHolderCallback = autoclass('android.view.SurfaceHolder$Callback')
                    sv = SurfaceView(activity)
                    owner._sv = sv
                    holder['sv'] = sv

                    class _HolderCB(PythonJavaClass):
                        __javainterfaces__ = ['android/view/SurfaceHolder$Callback']
                        __javacontext__ = 'app'

                        @java_method('(Landroid/view/SurfaceHolder;)V')
                        def surfaceCreated(self, hld):
                            try:
                                owner._cam.setPreviewDisplay(hld)
                                owner._cam.setPreviewCallback(owner._cb)
                                owner._cam.startPreview()
                            except Exception as e:
                                owner.error = 'startPreview: %r' % (e,)
                            done.set()

                        @java_method('(Landroid/view/SurfaceHolder;III)V')
                        def surfaceChanged(self, hld, fmt, width, height):
                            pass

                        @java_method('(Landroid/view/SurfaceHolder;)V')
                        def surfaceDestroyed(self, hld):
                            pass

                    hcb = _HolderCB()
                    owner._holder_cb = hcb
                    holder['hcb'] = hcb
                    sv.getHolder().addCallback(hcb)

                    # 1x1 像素放到屏幕左上角，基本不可见，仅用于给相机提供合法 Surface
                    FrameLayout = autoclass('android.widget.FrameLayout')
                    FLParams = autoclass('android.widget.FrameLayout$LayoutParams')
                    Gravity = autoclass('android.view.Gravity')
                    lp = FLParams(1, 1)
                    lp.gravity = Gravity.TOP | Gravity.LEFT
                    activity.addContentView(sv, lp)
                    h = sv.getHolder()
                    if h is not None and h.getSurface() is not None and h.getSurface().isValid():
                        try:
                            cam.setPreviewDisplay(h)
                            cam.setPreviewCallback(cb)
                            cam.startPreview()
                            done.set()
                        except Exception as e:
                            owner.error = 'startPreview(now): %r' % (e,)
                            done.set()
                except Exception as e:
                    owner.error = 'open: %r' % (e,)
                    try:
                        owner.close()
                    except Exception:
                        pass
                    done.set()

            task = _mk_runnable(_open_on_ui)
            holder['task'] = task
            self._ui_holder = holder
            activity.runOnUiThread(task)
            ok = done.wait(6.0)
            if not ok or self.error:
                if not self.error:
                    self.error = 'camera preview timeout'
                try:
                    self.close()
                except Exception:
                    pass
                return False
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
        sv = self._sv
        self._sv = None
        activity = None
        try:
            from jnius import autoclass
            activity = autoclass('org.kivy.android.PythonActivity').mActivity
        except Exception:
            activity = None

        def _release():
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
            if sv is not None:
                try:
                    parent = sv.getParent()
                    if parent is not None:
                        parent.removeView(sv)
                except Exception:
                    pass

        try:
            if activity is not None:
                from jnius import PythonJavaClass, java_method

                class _Rel(PythonJavaClass):
                    __javainterfaces__ = ['java/lang/Runnable']
                    __javacontext__ = 'app'

                    @java_method('()V')
                    def run(self):
                        _release()

                activity.runOnUiThread(_Rel())
            else:
                _release()
        except Exception:
            try:
                _release()
            except Exception:
                pass
        self._holder_cb = None
        self._cb = None
        self._raw = None
        self._ui_holder = None