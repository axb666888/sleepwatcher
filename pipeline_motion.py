# -*- coding: utf-8 -*-
"""视频动作管线：摄像头采集 → 人体关键点/帧差位移 → 体动（翻身）判定 + 曲线数据。

Android 端：
  - 采集：系统 Camera1（pyjnius）→ NV21 预览帧 → BGR，见 camera_android.py
  - 姿态识别：内置 MoveNet Lightning（TFLite，17 个关键点）离线推理，无需联网/无需 mediapipe
  - 模型不可用或推理异常时自动退回帧差算法，保证功能不中断
桌面端：
  - 采集：OpenCV VideoCapture；姿态识别：可选 mediapipe，没有则帧差
"""
import os
import time
from collections import deque

from config_loader import is_android, get_asset_path


class MotionPipeline:
    def __init__(self, cfg):
        self.cfg = cfg
        self.index = int(cfg.get('camera_index', 0))
        self.fps = max(1, int(cfg.get('camera_fps', 8)))
        self.width = int(cfg.get('camera_width', 640))
        self.height = int(cfg.get('camera_height', 480))
        self.mirror = bool(cfg.get('camera_mirror', False))
        self.rotate = int(cfg.get('camera_rotate', 90) or 0)
        self.threshold = float(cfg.get('motion_threshold', 12.0))
        self.consecutive = max(1, int(cfg.get('motion_consecutive_frames', 3)))
        self.curve_len = 240
        self.curve = deque([0.0] * self.curve_len, maxlen=self.curve_len)
        self._cap = None
        self._acam = None
        self._prev_gray = None
        self._prev_kp = None
        self._mp_pose = None
        self._pose_interp = None
        self._pose_inp = None
        self._pose_out = None
        self._pose_size = 192
        self._pose_dtype = None
        self._pose_kind = None
        self._streak = 0
        self.backend = 'none'          # 分析后端：pose / framediff / none
        self.camera_backend = 'none'   # 采集后端：camera_android / opencv / none
        self.camera_error = ''
        self.last_level = 0.0
        self.latest_frame = None
        self.last_frame_ts = 0.0

    # ---------- 打开 / 关闭 ----------
    def open(self):
        try:
            import cv2
        except Exception:
            self.backend = 'none'
            return False
        if is_android():
            if self._open_android_camera():
                self._init_pose(cv2)
                return True
        try:
            if is_android():
                self._cap = cv2.VideoCapture(self.index, cv2.CAP_ANDROID)
            else:
                self._cap = cv2.VideoCapture(self.index)
            if self._cap is None or not self._cap.isOpened():
                self._cap = None
                self.backend = 'none'
                self.camera_backend = 'none'
                return False
            try:
                self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                self._cap.set(cv2.CAP_PROP_FPS, self.fps)
            except Exception:
                pass
            self.camera_backend = 'opencv'
            self.backend = 'framediff'
            self._init_pose(cv2)
            return True
        except Exception as e:
            self.camera_error = repr(e)
            self._cap = None
            self.backend = 'none'
            self.camera_backend = 'none'
            return False

    def _open_android_camera(self):
        # Camera1 + 隐藏 1x1 SurfaceView 预览目标（真机与模拟器通用）
        try:
            from camera_android import AndroidCamera
            cam = AndroidCamera(index=self.index, width=self.width, height=self.height,
                                fps=self.fps, rotate=self.rotate, mirror=self.mirror)
            if cam.open():
                self._acam = cam
                self.camera_backend = 'camera_android'
                self.last_frame_ts = time.time()
                return True
            self.camera_error = cam.error or 'AndroidCamera.open failed'
        except Exception as e:
            self.camera_error = repr(e)
        self._acam = None
        return False

    def _init_pose(self, cv2):
        if not self.cfg.get('enable_pose', True):
            self._pose_kind = None
            return
        # 1) 内置 MoveNet Lightning（TFLite）—— Android 离线可用
        try:
            Interpreter = None
            try:
                from tflite_runtime.interpreter import Interpreter
            except Exception:
                try:
                    from ai_edge_litert.interpreter import Interpreter
                except Exception:
                    Interpreter = None
            if Interpreter is not None:
                model = get_asset_path('tflite', 'movenet_lightning.tflite')
                if os.path.exists(model):
                    try:
                        interp = Interpreter(model_path=model, num_threads=2)
                    except TypeError:
                        interp = Interpreter(model_path=model)
                    interp.allocate_tensors()
                    inp = interp.get_input_details()[0]
                    out = interp.get_output_details()[0]
                    shape = [int(d) for d in inp['shape']]
                    self._pose_interp = interp
                    self._pose_inp = inp
                    self._pose_out = out
                    self._pose_size = int(shape[1]) if len(shape) >= 2 else 192
                    self._pose_dtype = inp['dtype']
                    self._pose_kind = 'tflite'
                    self._prev_kp = None
                    self._prev_gray = None
                    self.backend = 'pose'
                    return
        except Exception:
            self._pose_interp = None
            self._pose_kind = None
        # 2) 桌面端可选 mediapipe
        if not is_android():
            try:
                import mediapipe as mp
                self._mp_pose = mp.solutions.pose.Pose(
                    static_image_mode=False, model_complexity=0,
                    min_detection_confidence=0.4, min_tracking_confidence=0.4)
                self._pose_kind = 'mediapipe'
                self.backend = 'pose'
                return
            except Exception:
                self._mp_pose = None
        self._pose_kind = None

    def close(self):
        try:
            if self._cap is not None:
                self._cap.release()
        except Exception:
            pass
        self._cap = None
        try:
            if self._acam is not None:
                self._acam.close()
        except Exception:
            pass
        self._acam = None
        try:
            if self._mp_pose is not None and hasattr(self._mp_pose, 'close'):
                self._mp_pose.close()
        except Exception:
            pass
        self._mp_pose = None
        self._pose_interp = None
        self._pose_kind = None
        self._prev_kp = None
        self._prev_gray = None
        self.backend = 'none'
        self.camera_backend = 'none'

    # ---------- 读取与分析 ----------
    def read_frame(self):
        if self._acam is not None:
            try:
                frame = self._acam.get_frame(wait=0.0)
            except Exception:
                frame = None
            if frame is not None:
                self.latest_frame = frame
                self.last_frame_ts = time.time()
                return frame
            return None
        if self._cap is None:
            return None
        try:
            ok, frame = self._cap.read()
        except Exception:
            return None
        if not ok or frame is None:
            return None
        if self.mirror:
            try:
                import cv2
                frame = cv2.flip(frame, 1)
            except Exception:
                pass
        self.latest_frame = frame
        self.last_frame_ts = time.time()
        return frame

    def analyze(self, frame):
        """返回 {'level': 0~100, 'trigger': bool}；level 为体动强度。"""
        level = 0.0
        if frame is not None:
            try:
                if self._pose_kind == 'tflite' and self._pose_interp is not None:
                    level = self._pose_level_tflite(frame)
                elif self._mp_pose is not None:
                    level = self._pose_level(frame)
                else:
                    level = self._framediff_level(frame)
            except Exception:
                try:
                    level = self._framediff_level(frame)
                except Exception:
                    level = 0.0
        level = float(max(0.0, min(100.0, level)))
        if level >= self.threshold:
            self._streak += 1
        else:
            self._streak = 0
        trigger = self._streak >= self.consecutive
        self.last_level = level
        self.curve.append(round(level, 2))
        return {'level': round(level, 2), 'trigger': trigger}

    def _framediff_level(self, frame):
        import cv2
        small = cv2.resize(frame, (160, 120), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (5, 5), 0)
        prev = self._prev_gray
        self._prev_gray = gray
        if prev is None:
            return 0.0
        diff = cv2.absdiff(prev, gray)
        changed = float((diff > 18).mean()) * 100.0
        mean_diff = float(diff.mean())
        return min(100.0, max(changed * 4.0, mean_diff * 9.0))

    def _pose_level_tflite(self, frame):
        """MoveNet Lightning 单姿态模型：输入 192x192 RGB，输出 17 个关键点 (y,x,score)。"""
        import cv2
        import numpy as np
        h, w = frame.shape[:2]
        size = self._pose_size
        img = cv2.resize(frame, (size, size), interpolation=cv2.INTER_LINEAR)
        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        dtype = self._pose_dtype
        if dtype == np.uint8:
            xin = rgb.reshape(1, size, size, 3).astype(np.uint8)
        elif dtype == np.int8:
            xin = (rgb.astype(np.int16) - 128).clip(-128, 127).astype(np.int8).reshape(1, size, size, 3)
        else:
            xin = (rgb.astype(np.float32) / 255.0).reshape(1, size, size, 3)
        self._pose_interp.set_tensor(self._pose_inp['index'], xin)
        self._pose_interp.invoke()
        out = np.asarray(self._pose_interp.get_tensor(self._pose_out['index']), dtype=np.float32)
        kp = out.reshape(-1, 3)  # 17 x (y, x, score)
        prev = self._prev_kp
        self._prev_kp = kp
        if prev is None or prev.shape != kp.shape:
            return 0.0
        valid = (kp[:, 2] > 0.25) & (prev[:, 2] > 0.25)
        if int(valid.sum()) < 3:
            return 0.0
        dy = (kp[valid, 0] - prev[valid, 0]) * h
        dx = (kp[valid, 1] - prev[valid, 1]) * w
        dist = float(np.mean(np.sqrt(dx * dx + dy * dy)))
        scale = max(w, h) / 640.0
        dist = dist / max(scale, 0.2)
        return min(100.0, dist * 100.0 / 60.0)

    def _pose_level(self, frame):
        import cv2
        import numpy as np
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        res = self._mp_pose.process(rgb)
        lms = getattr(res, 'pose_landmarks', None)
        if not lms:
            self._prev_kp = None
            return 0.0
        h, w = frame.shape[:2]
        pts = np.array([[lm.x * w, lm.y * h] for lm in lms.landmark if lm.visibility > 0.5],
                       dtype=np.float32)
        prev = self._prev_kp
        self._prev_kp = pts
        if prev is None or len(pts) == 0 or prev.shape != pts.shape:
            return 0.0
        dist = float(np.mean(np.linalg.norm(pts - prev, axis=1)))
        return min(100.0, dist * 100.0 / 60.0)

    def curve_list(self, n=160):
        try:
            return list(self.curve)[-int(n):]
        except Exception:
            return []