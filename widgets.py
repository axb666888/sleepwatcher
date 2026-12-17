# -*- coding: utf-8 -*-
"""Kivy 自定义绘制组件：实时波形+体动曲线、事件时间轴、历史趋势图。"""
from kivy.uix.widget import Widget
from kivy.properties import ListProperty, NumericProperty
from kivy.graphics import Color, Line, Rectangle

EVENT_COLORS = {
    'snore': (1.0, 0.35, 0.35, 1.0),
    'talking': (0.40, 0.70, 1.0, 1.0),
    'movement': (0.40, 1.0, 0.50, 1.0),
}


class ScopeWidget(Widget):
    """上半：音频波形（青色，对称振幅）；叠加绿色体动位移曲线（0~100）。"""
    wave = ListProperty([])
    motion = ListProperty([])

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.bind(wave=self._redraw, motion=self._redraw, size=self._redraw, pos=self._redraw)
        self._redraw()

    def _redraw(self, *args):
        self.canvas.clear()
        w, h = float(self.width), float(self.height)
        x0, y0 = float(self.x), float(self.y)
        if w <= 0 or h <= 0:
            return
        with self.canvas:
            Color(0.08, 0.09, 0.13, 1)
            Rectangle(pos=(x0, y0), size=(w, h))
            # 中线和 50% 参考线
            Color(0.20, 0.24, 0.30, 1)
            Line(points=[x0, y0 + h / 2.0, x0 + w, y0 + h / 2.0], width=1)
            Color(0.14, 0.17, 0.22, 1)
            Line(points=[x0, y0 + h * 0.75, x0 + w, y0 + h * 0.75], width=0.8)
            # 音频波形
            wave = list(self.wave or [])
            n = len(wave)
            if n > 1:
                Color(0.20, 0.85, 0.95, 1)
                pts = []
                for i, v in enumerate(wave):
                    px = x0 + w * i / float(n - 1)
                    amp = min(1.0, max(0.0, float(v))) * 0.45 * h
                    pts.extend([px, y0 + h / 2.0 + amp, px, y0 + h / 2.0 - amp])
                try:
                    Line(points=pts, width=1.0)
                except Exception:
                    pass
            # 体动曲线
            motion = list(self.motion or [])
            m = len(motion)
            if m > 1:
                Color(0.40, 1.0, 0.50, 0.95)
                pts = []
                for i, v in enumerate(motion):
                    px = x0 + w * i / float(m - 1)
                    py = y0 + min(1.0, max(0.0, float(v) / 100.0)) * h * 0.95
                    pts.extend([px, py])
                try:
                    Line(points=pts, width=1.2)
                except Exception:
                    pass


class TimelineWidget(Widget):
    """整夜事件时间轴色块：红=打鼾 蓝=梦话 绿=翻身；点击色块触发 on_select(event)。"""
    events = ListProperty([])
    start_ts = NumericProperty(0)
    end_ts = NumericProperty(0)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.on_select = None
        self.bind(events=self._redraw, start_ts=self._redraw, end_ts=self._redraw,
                  size=self._redraw, pos=self._redraw)
        self._redraw()

    def _redraw(self, *args):
        self.canvas.clear()
        w, h = float(self.width), float(self.height)
        x0, y0 = float(self.x), float(self.y)
        if w <= 0 or h <= 0:
            return
        t0 = float(self.start_ts)
        t1 = float(self.end_ts)
        with self.canvas:
            Color(0.08, 0.09, 0.13, 1)
            Rectangle(pos=(x0, y0), size=(w, h))
            if t1 <= t0:
                return
            span = t1 - t0
            for ev in (self.events or []):
                try:
                    s = max(t0, float(ev.get('ts_start', 0)))
                    e = min(t1, float(ev.get('ts_end', s)))
                    if e < s:
                        e = s
                    ew = max(2.0, (e - s) / span * w)
                    ex = x0 + (s - t0) / span * w
                    if ex > x0 + w:
                        continue
                    r, g, b, a = EVENT_COLORS.get(ev.get('type'), (0.7, 0.7, 0.7, 1))
                    Color(r, g, b, 0.95)
                    Rectangle(pos=(ex, y0 + 2), size=(min(ew, x0 + w - ex), h - 4))
                except Exception:
                    continue

    def on_touch_down(self, touch):
        if not self.collide_point(*touch.pos):
            return False
        t0 = float(self.start_ts)
        t1 = float(self.end_ts)
        if t1 <= t0 or self.width <= 0:
            return False
        frac = (touch.x - self.x) / float(self.width)
        click_t = t0 + frac * (t1 - t0)
        pad = (t1 - t0) * 0.008
        best = None
        best_dist = None
        for ev in (self.events or []):
            s = float(ev.get('ts_start', 0))
            e = float(ev.get('ts_end', s))
            if s - pad <= click_t <= e + pad:
                if best is None:
                    best = ev
                break
            d = min(abs(click_t - s), abs(click_t - e))
            if best_dist is None or d < best_dist:
                best_dist = d
                best = ev
        if best is not None and best_dist is not None and best_dist > (t1 - t0) * 0.03:
            # 离事件太远不触发
            if not (float(best.get('ts_start', 0)) - pad <= click_t <= float(best.get('ts_end', 0)) + pad):
                best = None
        if best is not None and callable(self.on_select):
            try:
                self.on_select(best)
            except Exception:
                pass
            return True
        return super().on_touch_down(touch)


class TrendWidget(Widget):
    """历史趋势：最近 7 天打鼾时长（红柱）+ 翻身次数（绿柱，半透明）。"""
    data = ListProperty([])

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.bind(data=self._redraw, size=self._redraw, pos=self._redraw)
        self._redraw()

    def _redraw(self, *args):
        self.canvas.clear()
        w, h = float(self.width), float(self.height)
        x0, y0 = float(self.x), float(self.y)
        if w <= 0 or h <= 0:
            return
        items = list(self.data or [])
        with self.canvas:
            Color(0.08, 0.09, 0.13, 1)
            Rectangle(pos=(x0, y0), size=(w, h))
            if not items:
                return
            n = len(items)
            slot = w / float(n)
            bar_w = max(4.0, slot * 0.28)
            max_snore = max([float(d.get('snore', 0) or 0) for d in items] + [1.0])
            max_move = max([float(d.get('movement', 0) or 0) for d in items] + [1.0])
            for i, d in enumerate(items):
                cx = x0 + slot * (i + 0.5)
                # 打鼾柱（红）
                sn = float(d.get('snore', 0) or 0)
                bh = (sn / max_snore) * (h - 8)
                Color(1.0, 0.35, 0.35, 0.9)
                Rectangle(pos=(cx - bar_w - 1, y0 + 2), size=(bar_w, max(1.0, bh)))
                # 翻身柱（绿）
                mv = float(d.get('movement', 0) or 0)
                bh2 = (mv / max_move) * (h - 8)
                Color(0.40, 1.0, 0.50, 0.7)
                Rectangle(pos=(cx + 1, y0 + 2), size=(bar_w, max(1.0, bh2)))