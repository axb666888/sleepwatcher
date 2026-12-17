# -*- coding: utf-8 -*-
"""视频动作管线：摄像头采集 → 人体关键点/帧差位移 → 体动（翻身）判定 + 曲线数据。"""
import time
from collections import deque

from config_loader import is_android


class MotionPipeline:
    def __init__(self, cfg):
        self.cfg = cfg
        self.index = int(cfg.get('camera_index', 0))
        self.fps = max(1, int(cfg.get('camera_fps', 8)))
        self.width = int(cfg.get('camera_width', 640))
        self.height = int(cfg.get('camera_height', 480))
        self.mirror = bool(cfg.get('camera_mirror', False))
        self.threshold = float(cfg.get('motion_threshold', 12.0))
        self.consecutive = max(1, int(cfg.get('motion_consecutive_frames', 3)))
        self.curve_len = 240
        self.curve = deque([0.0] * self.curve_len, maxlen=self.curve_len)
        self._cap = None
        self._prev_gray = None
        self._prev_kp = None
        self._mp_pose = None
        self._streak = 0
        self.backend = 'none'
        self.last_level = 0.0
        self.latest_frame = None

    # ---------- 打开 / 关闭 ----------
    def open(self):
        try:
            import cv2
        except Exception:
            self.backend = 'none'
            return False
        try:
            if is_android():
                self._cap = cv2.VideoCapture(self.index, cv2.CAP_ANDROID)
            else:
                self._cap = cv2.VideoCapture(self.index)
            if self._cap is None or not self._cap.isOpened():
                self._cap = None
                self.backend = 'none'
                return False
            try:
                self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
                self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
                self._cap.set(cv2.CAP_PROP_FPS, self.fps)
            except Exception:
                pass
            self.backend = 'framediff'
            self._init_pose(cv2)
            return True
        except Exception:
            self._cap = None
            self.backend = 'none'
            return False

    def _init_pose(self, cv2):
        if not self.cfg.get('enable_pose', True):
            return
        try:
            import mediapipe as mp
            self._mp_pose = mp.solutions.pose.Pose(
                static_image_mode=False, model_complexity=0,
                min_detection_confidence=0.4, min_tracking_confidence=0.4)
            self.backend = 'pose'
        except Exception:
            self._mp_pose = None

    def close(self):
        try:
            if self._cap is not None:
                self._cap.release()
        except Exception:
            pass
        self._cap = None
        try:
            if self._mp_pose is not None and hasattr(self._mp_pose, 'close'):
                self._mp_pose.close()
        except Exception:
            pass
        self._mp_pose = None
        self.backend = 'none'

    # ---------- 读取与分析 ----------
    def read_frame(self):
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
        return frame

    def analyze(self, frame):
        """返回 {'level': 0~100, 'trigger': bool}；level 为体动强度。"""
        level = 0.0
        if frame is not None:
            try:
                if self._mp_pose is not None:
                    level = self._pose_level(frame)
                else:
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
        import numpy as np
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