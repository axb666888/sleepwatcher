# -*- coding: utf-8 -*-
"""SleepWatcher 主程序（Kivy）：监测主页 / 报告回放 / 历史记录 / 设置 四个页面。"""
import os
import sys
import time
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault('KIVY_NO_ARGS', '1')

try:
    from kivy.config import Config as KivyConfig
    KivyConfig.set('graphics', 'width', '420')
    KivyConfig.set('graphics', 'height', '860')
    KivyConfig.set('graphics', 'resizable', '1')
except Exception:
    pass

from kivy.clock import Clock
from kivy.core.text import LabelBase
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.app import App
from kivy.metrics import dp
from kivy.graphics.texture import Texture
from kivy.uix.screenmanager import ScreenManager, Screen
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.button import Button
from kivy.uix.popup import Popup

# ---- 全局中文字体：替换默认 Roboto，否则 Android 上中文全部显示为方块 ----
_FONT_CANDIDATES = (
    ROOT / 'assets' / 'fonts' / 'NotoSansSC-Regular.otf',
    ROOT / 'assets' / 'fonts' / 'NotoSansSC-Regular.ttf',
    ROOT / 'assets' / 'fonts' / 'NotoSansSC-VF.ttf',
)
for _fp in _FONT_CANDIDATES:
    if _fp.exists():
        try:
            LabelBase.register(name='Roboto', fn_regular=str(_fp))
        except Exception:
            pass
        break
try:
    Window.clearcolor = (0.04, 0.05, 0.08, 1)
except Exception:
    pass

import config_loader
from storage_manager import StorageManager, compute_stats, fmt_ts, fmt_duration, event_type_name
from monitor_controller import MonitorController
from foreground_service import (IS_ANDROID, request_monitor_permissions, monitor_permissions_granted,
                               start_foreground, stop_foreground, open_battery_settings,
                               set_keep_screen_on)
from widgets import ScopeWidget, TimelineWidget, TrendWidget

# 让 KV 能直接引用自定义组件
from kivy.factory import Factory
Factory.register('ScopeWidget', cls=ScopeWidget)
Factory.register('TimelineWidget', cls=TimelineWidget)
Factory.register('TrendWidget', cls=TrendWidget)


class MonitorScreen(Screen):
    pass


class ReportScreen(Screen):
    pass


class HistoryScreen(Screen):
    pass


class SettingsScreen(Screen):
    pass


def _load_kv():
    for name in ('monitor.kv', 'report.kv', 'history.kv', 'settings.kv'):
        p = ROOT / 'ui' / name
        if p.exists():
            Builder.load_file(str(p))


_load_kv()

EVENT_TEXT_COLORS = {
    'snore': (1.0, 0.55, 0.55, 1),
    'talking': (0.55, 0.8, 1.0, 1),
    'movement': (0.55, 1.0, 0.62, 1),
}


class SleepWatcherApp(App):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.title = 'SleepWatcher'
        self._loading_settings = True
        self._pending_seek = None
        self._toast_popup = None
        self._last_preview_ts = 0.0
        self._report_date = None
        self._report_days = []
        self._report_events = []
        self.sm = None
        self.cfg = None
        self.root_dir = None
        self.storage = None
        self.controller = None

    # ------------------------------------------------------------------ build
    def build(self):
        self.root_dir = config_loader.get_app_root()
        self.cfg = config_loader.load_config()
        self.storage = StorageManager(self.root_dir)
        self.controller = MonitorController(self.cfg, self.storage)

        self.sm = ScreenManager()
        self.sm.add_widget(MonitorScreen())
        self.sm.add_widget(ReportScreen())
        self.sm.add_widget(HistoryScreen())
        self.sm.add_widget(SettingsScreen())

        try:
            ms = self.sm.get_screen('monitor')
            ms.ids.timeline.on_select = self._on_timeline_select
            ms.ids.slider_audio.value = self._thr_to_audio_sens(float(self.cfg.get('audio_conf_threshold', 0.6)))
            ms.ids.slider_motion.value = self._thr_to_motion_sens(float(self.cfg.get('motion_threshold', 12.0)))
        except Exception:
            pass

        self._loading_settings = False
        self.refresh_settings()
        self._update_monitor_static()
        self._update_storage_label()

        # 启动时清理一次旧数据
        try:
            self.storage.cleanup(int(self.cfg.get('auto_clean_days', 14) or 0))
        except Exception:
            pass

        if IS_ANDROID:
            try:
                request_monitor_permissions()
            except Exception:
                pass

        Clock.schedule_interval(self._ui_tick, 0.25)
        return self.sm

    def on_stop(self):
        try:
            if config_loader.is_android():
                import android_video
                android_video.close_video()
        except Exception:
            pass
        try:
            if self.controller and self.controller.running:
                self.stop_monitor()
        except Exception:
            pass

    # ------------------------------------------------------------ 灵敏度换算
    @staticmethod
    def _audio_sens_to_thr(sens):
        # 灵敏度 1 → 阈值 0.30；灵敏度 0 → 阈值 0.90；0.5 → 0.60
        return round(0.90 - 0.60 * max(0.0, min(1.0, float(sens))), 3)

    @staticmethod
    def _thr_to_audio_sens(thr):
        return max(0.0, min(1.0, (0.90 - float(thr)) / 0.60))

    @staticmethod
    def _motion_sens_to_thr(sens):
        # 灵敏度 1 → 阈值 3；灵敏度 0 → 阈值 43；0.5 → 约 13
        s = max(0.0, min(1.0, float(sens)))
        return round(3.0 + 40.0 * (1.0 - s) ** 2, 2)

    @staticmethod
    def _thr_to_motion_sens(thr):
        v = max(0.0, (float(thr) - 3.0) / 40.0)
        return max(0.0, min(1.0, 1.0 - math.sqrt(v)))

    def on_audio_sens(self, value):
        try:
            thr = self._audio_sens_to_thr(value)
            if self.controller is not None:
                self.controller.set_audio_threshold(thr)
            else:
                self.cfg['audio_conf_threshold'] = thr
            ms = self.sm.get_screen('monitor')
            ms.ids.lbl_audio_sens.text = '%.2f' % float(value)
        except Exception:
            pass

    def on_motion_sens(self, value):
        try:
            thr = self._motion_sens_to_thr(value)
            if self.controller is not None:
                self.controller.set_motion_threshold(thr)
            else:
                self.cfg['motion_threshold'] = thr
            ms = self.sm.get_screen('monitor')
            ms.ids.lbl_motion_sens.text = '%.2f' % float(value)
            ms.ids.lbl_mode.text = self._mode_label()
        except Exception:
            pass

    # ------------------------------------------------------------ 监测控制
    def _mode_label(self):
        mode = self.cfg.get('default_record_mode', 'event')
        if mode == 'continuous':
            return '模式：整夜连续录制'
        return '模式：事件触发片段'

    def _update_monitor_static(self):
        try:
            ms = self.sm.get_screen('monitor')
            ms.ids.lbl_mode.text = self._mode_label()
        except Exception:
            pass

    def _set_toggle_button(self, running):
        try:
            btn = self.sm.get_screen('monitor').ids.btn_toggle
            if running:
                btn.text = '停止监测'
                btn.background_color = (0.72, 0.25, 0.25, 1)
            else:
                btn.text = '开始监测'
                btn.background_color = (0.16, 0.62, 0.52, 1)
        except Exception:
            pass

    def toggle_monitor(self):
        if self.controller is not None and self.controller.running:
            self.stop_monitor()
        else:
            self.start_monitor()

    def start_monitor(self):
        if self.controller is None or self.controller.running:
            return
        if IS_ANDROID and not monitor_permissions_granted():
            request_monitor_permissions()
            self.toast('请先在系统弹窗中授予麦克风与相机权限，授权后再点“开始监测”')
            return
        # 把滑块当前值同步到配置
        try:
            ms = self.sm.get_screen('monitor')
            self.cfg['audio_conf_threshold'] = self._audio_sens_to_thr(ms.ids.slider_audio.value)
            self.cfg['motion_threshold'] = self._motion_sens_to_thr(ms.ids.slider_motion.value)
        except Exception:
            pass
        try:
            ok = self.controller.start()
        except Exception as e:
            ok = False
            self.toast('启动失败：%s' % str(e)[:70])
            return
        if not ok:
            self.toast('启动失败：当前已在监测中')
            return
        self._set_toggle_button(True)
        try:
            self.sm.get_screen('monitor').ids.lbl_status.text = '状态：监测中'
        except Exception:
            pass
        if IS_ANDROID:
            try:
                set_keep_screen_on(True)
                start_foreground('SleepWatcher', '睡眠监测运行中（本地离线）')
            except Exception:
                pass
        self._update_storage_label()

    def stop_monitor(self):
        if self.controller is None:
            return
        n_events = 0
        try:
            n_events = len(self.controller.get_all_events())
        except Exception:
            pass
        try:
            self.controller.stop()
        except Exception:
            pass
        self._set_toggle_button(False)
        try:
            self.sm.get_screen('monitor').ids.lbl_status.text = '状态：已停止'
            self.sm.get_screen('monitor').ids.preview_placeholder.opacity = 1
            self.sm.get_screen('monitor').ids.preview_img.texture = None
            self.sm.get_screen('monitor').ids.lbl_diag.text = '诊断：已停止，本次记录 %d 条事件' % n_events
        except Exception:
            pass
        if n_events:
            self.toast('监测已停止，本次记录 %d 条事件（可到“报告/回放”查看）' % n_events)
        else:
            self.toast('监测已停止，本次未检测到事件')
        if IS_ANDROID:
            try:
                set_keep_screen_on(False)
                stop_foreground()
            except Exception:
                pass
        self._update_storage_label()
        try:
            config_loader.save_config(self.cfg)
        except Exception:
            pass

    # ------------------------------------------------------------ 界面刷新
    def _ui_tick(self, dt):
        try:
            self._update_report_seek()
            if self.controller is not None and self.controller.running:
                self._update_running_ui()
        except Exception:
            pass

    def _update_running_ui(self):
        c = self.controller
        ms = self.sm.get_screen('monitor')
        ids = ms.ids
        if c.stop_reason:
            reason = c.stop_reason
            self.stop_monitor()
            self.toast(reason)
            return
        st = c.stats()
        ids.lbl_snore.text = '打鼾 ' + fmt_duration(st['snore_sec'])
        ids.lbl_talk.text = '梦话 %d' % st['talking']
        ids.lbl_move.text = '翻身 %d' % st['movement']
        try:
            ids.scope.wave = c.get_waveform(128)
            ids.scope.motion = c.get_motion_curve()
            ids.timeline.events = c.get_all_events()
            ids.timeline.start_ts = float(c.start_ts or (time.time() - 60))
            ids.timeline.end_ts = time.time()
        except Exception:
            pass
        frame = c.get_preview()
        if frame is not None:
            self._update_preview(frame)
        try:
            ids.lbl_diag.text = '诊断：' + c.diag_text()
        except Exception:
            pass
        self._update_storage_label()

    def _update_preview(self, frame):
        try:
            import cv2
            small = cv2.resize(frame, (320, 240))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            tex = Texture.create(size=(rgb.shape[1], rgb.shape[0]), colorfmt='rgb')
            tex.blit_buffer(rgb.tobytes(), colorfmt='rgb', bufferfmt='ubyte')
            tex.flip_vertical()
            ms = self.sm.get_screen('monitor')
            ms.ids.preview_img.texture = tex
            ms.ids.preview_placeholder.opacity = 0
            self._last_preview_ts = time.time()
        except Exception:
            pass

    def _update_storage_label(self):
        try:
            free = self.storage.disk_free_bytes()
            free_gb = free / (1024 ** 3) if free else 0.0
            ms = self.sm.get_screen('monitor')
            ms.ids.lbl_storage.text = '剩余 %.1fG' % free_gb
        except Exception:
            pass

    def _on_timeline_select(self, ev):
        try:
            self.refresh_report(self.controller.date_str or time.strftime('%Y-%m-%d'))
            self.sm.current = 'report'
            self.play_event(ev)
        except Exception:
            pass

    # ------------------------------------------------------------ 报告 / 回放
    def show_screen(self, name):
        if name != 'report' and config_loader.is_android():
            try:
                import android_video
                android_video.close_video()
            except Exception:
                pass
        if name == 'report':
            date = self.controller.date_str or time.strftime('%Y-%m-%d')
            self.refresh_report(date)
        elif name == 'history':
            self.refresh_history()
        elif name == 'settings':
            self.refresh_settings()
        self.sm.current = name

    def refresh_report(self, date_str=None):
        if not date_str:
            date_str = self.controller.date_str or time.strftime('%Y-%m-%d')
        self._report_date = date_str
        events = self.storage.load_events(date_str)
        events.sort(key=lambda e: float(e.get('ts_start', 0)))
        self._report_events = events
        days = [d['date'] for d in self.storage.list_days()]
        if date_str not in days:
            days.insert(0, date_str)
        self._report_days = sorted(set(days), reverse=True)
        self._render_report()

    def _render_report(self):
        rs = self.sm.get_screen('report')
        ids = rs.ids
        date_str = self._report_date or time.strftime('%Y-%m-%d')
        events = self._report_events
        st = compute_stats(events)
        ids.lbl_date.text = '睡眠报告 %s' % date_str
        ids.lbl_sum_snore.text = '打鼾 ' + fmt_duration(st['snore_sec'])
        ids.lbl_sum_talk.text = '梦话 %d' % st['talking']
        ids.lbl_sum_move.text = '翻身 %d' % st['movement']
        # 睡眠时长：最早事件开始 ~ 最晚事件结束（无事件显示 0s）
        if events:
            t0 = min(float(e.get('ts_start', 0)) for e in events)
            t1 = max(float(e.get('ts_end', 0)) for e in events)
            ids.lbl_sum_dur.text = '跨度 ' + fmt_duration(max(0.0, t1 - t0))
        else:
            ids.lbl_sum_dur.text = '跨度 0s'
        # 事件列表
        try:
            ids.ev_list.clear_widgets()
        except Exception:
            pass
        if not events:
            lbl = Label(text='当日暂无事件记录', color=(0.6, 0.65, 0.75, 1), font_size='13sp',
                        size_hint_y=None, height=dp(40))
            ids.ev_list.add_widget(lbl)
            return
        for ev in events:
            row = BoxLayout(orientation='horizontal', size_hint_y=None, height=dp(40), spacing=dp(4))
            tname = event_type_name(ev.get('type', ''))
            dur = float(ev.get('duration', 0) or 0)
            text = '%s  %s  %ds' % (fmt_ts(ev.get('ts_start', 0)), tname, int(round(dur)))
            tr = str(ev.get('transcript', '') or '').strip()
            if tr:
                text += '  “%s”' % tr[:18]
            lbl = Label(text=text, color=EVENT_TEXT_COLORS.get(ev.get('type'), (0.85, 0.88, 0.95, 1)),
                        font_size='12sp', halign='left', valign='middle', text_size=(dp(250), dp(40)))
            row.add_widget(lbl)
            has_clip = bool(ev.get('clip_path')) and os.path.exists(str(ev.get('clip_path')))
            btn = Button(text='回放' if has_clip else '无片段', size_hint_x=None, width=dp(66),
                         font_size='12sp', background_normal='',
                         background_color=(0.16, 0.62, 0.52, 1) if has_clip else (0.22, 0.25, 0.32, 1))
            btn.bind(on_release=lambda inst, e=ev: self.play_event(e))
            row.add_widget(btn)
            ids.ev_list.add_widget(row)

    def report_pick_prev_day(self):
        if not self._report_days:
            self._report_days = [self._report_date or time.strftime('%Y-%m-%d')]
        try:
            idx = self._report_days.index(self._report_date)
        except Exception:
            idx = 0
        nxt = self._report_days[(idx + 1) % len(self._report_days)]
        self.refresh_report(nxt)

    def play_event(self, ev):
        if ev is None:
            return
        clip = str(ev.get('clip_path', '') or '')
        if not clip or not os.path.exists(clip):
            self.toast('该事件没有可用的媒体片段')
            return
        if config_loader.is_android():
            # Android 用原生 VideoView 浮层回放（Kivy VideoPlayer 缺 ffpyplayer 后端不可用）
            try:
                import android_video
                rs = self.sm.get_screen('report')
                rs.ids.lbl_video.text = '回放：%s  %s' % (
                    fmt_ts(ev.get('ts_start', 0)), event_type_name(ev.get('type', '')))
                ok = android_video.play_video(clip, float(ev.get('offset', 0.0) or 0.0))
                if not ok:
                    self.toast('播放器打开失败')
            except Exception:
                self.toast('播放器打开失败')
            return
        try:
            rs = self.sm.get_screen('report')
            video = rs.ids.video
            video.state = 'stop'
            video.source = clip
            self._pending_seek = float(ev.get('offset', 0.0) or 0.0)
            rs.ids.lbl_video.text = '回放：%s  %s' % (fmt_ts(ev.get('ts_start', 0)), event_type_name(ev.get('type', '')))
        except Exception:
            self.toast('播放器打开失败')

    def _update_report_seek(self):
        """视频加载完成后跳到事件偏移位置并开始播放。"""
        if self._pending_seek is None:
            return
        try:
            rs = self.sm.get_screen('report')
            video = rs.ids.video
            dur = float(video.duration or 0)
            if dur > 0.1:
                pct = max(0.0, min(0.99, float(self._pending_seek) / dur))
                video.seek(pct)
                video.state = 'play'
                self._pending_seek = None
            elif time.time() - self._last_preview_ts > 4.0 and video.source:
                self._pending_seek = None
        except Exception:
            self._pending_seek = None

    def export_csv(self):
        try:
            path = self.storage.export_csv(self._report_date or time.strftime('%Y-%m-%d'))
            self.toast('已导出：%s' % path)
        except Exception:
            self.toast('导出失败')

    def export_media(self):
        try:
            res = self.storage.export_media(self._report_date or time.strftime('%Y-%m-%d'))
            self.toast('已导出 %d 个文件到：%s' % (res.get('copied', 0), res.get('dest', '')))
        except Exception:
            self.toast('导出失败')

    # ------------------------------------------------------------ 历史记录
    def refresh_history(self):
        hs = self.sm.get_screen('history')
        ids = hs.ids
        days = self.storage.list_days()
        try:
            ids.days_list.clear_widgets()
        except Exception:
            pass
        if not days:
            lbl = Label(text='暂无历史记录', color=(0.6, 0.65, 0.75, 1), font_size='13sp',
                        size_hint_y=None, height=dp(40))
            ids.days_list.add_widget(lbl)
        for d in days:
            btn = Button(size_hint_y=None, height=dp(56), font_size='11sp',
                         background_normal='', background_color=(0.12, 0.15, 0.22, 1),
                         text='%s\n打鼾 %s · 梦话 %d · 翻身 %d · %.1fMB' % (
                             d['date'], fmt_duration(d['snore']), d['talking'], d['movement'],
                             d['size'] / (1024.0 * 1024.0)))
            btn.bind(on_release=lambda inst, date=d['date']: self._open_day(date))
            ids.days_list.add_widget(btn)
        # 最近 7 天趋势（按日期升序）
        week = sorted(days, key=lambda x: x['date'])[-7:]
        try:
            ids.trend.data = [{'date': d['date'], 'snore': d['snore'], 'movement': d['movement']} for d in week]
        except Exception:
            pass

    def _open_day(self, date_str):
        self.refresh_report(date_str)
        self.sm.current = 'report'

    # ------------------------------------------------------------ 设置
    def refresh_settings(self):
        self._loading_settings = True
        try:
            ss = self.sm.get_screen('settings')
            ids = ss.ids
            mode = self.cfg.get('default_record_mode', 'event')
            ids.sp_mode.text = '整夜连续' if mode == 'continuous' else '事件触发'
            ids.sl_pre.value = max(1, min(5, int(float(self.cfg.get('pre_buffer_seconds', 3)))))
            ids.lbl_pre.text = '%d s' % int(ids.sl_pre.value)
            ids.sl_gap.value = max(1, min(6, int(float(self.cfg.get('min_event_gap_seconds', 2)))))
            ids.lbl_gap.text = '%d s' % int(ids.sl_gap.value)
            days = int(self.cfg.get('auto_clean_days', 14) or 0)
            ids.sp_clean.text = '关闭' if days <= 0 else ('%d 天' % days)
            if ids.sp_clean.text not in ids.sp_clean.values:
                ids.sp_clean.text = '14 天'
            ids.sw_transcribe.active = bool(self.cfg.get('enable_speech_transcribe', True))
            ids.sw_media.active = bool(self.cfg.get('save_media', True))
            total_mb = self.storage.total_size_bytes() / (1024.0 * 1024.0)
            free_gb = self.storage.disk_free_bytes() / (1024.0 ** 3)
            ids.lbl_usage.text = '存储占用：%.1f MB    可用空间：%.1f GB' % (total_mb, free_gb)
        except Exception:
            pass
        self._loading_settings = False

    def on_mode_spinner(self, text):
        if self._loading_settings:
            return
        mode = 'continuous' if text == '整夜连续' else 'event'
        if mode == self.cfg.get('default_record_mode'):
            return
        self.cfg['default_record_mode'] = mode
        self._update_monitor_static()
        if self.controller is not None and self.controller.running:
            self.stop_monitor()
            self.start_monitor()
        self.toast('录制模式已切换为：%s' % text)

    def on_pre_change(self, value):
        if self._loading_settings:
            return
        try:
            self.cfg['pre_buffer_seconds'] = int(round(float(value)))
            self.sm.get_screen('settings').ids.lbl_pre.text = '%d s' % int(round(float(value)))
        except Exception:
            pass

    def on_gap_change(self, value):
        if self._loading_settings:
            return
        try:
            v = int(round(float(value)))
            self.cfg['min_event_gap_seconds'] = v
            self.sm.get_screen('settings').ids.lbl_gap.text = '%d s' % v
            if self.controller is not None and self.controller.engine is not None:
                self.controller.engine.gap = float(v)
        except Exception:
            pass

    def on_clean_change(self, text):
        if self._loading_settings:
            return
        try:
            if text == '关闭':
                self.cfg['auto_clean_days'] = 0
            else:
                self.cfg['auto_clean_days'] = int(str(text).replace('天', '').strip())
        except Exception:
            pass

    def on_switch_change(self, key, active):
        if self._loading_settings:
            return
        self.cfg[key] = bool(active)
        if key == 'save_media' and self.controller is not None:
            self.controller.set_save_media(bool(active))

    def save_settings(self):
        try:
            config_loader.save_config(self.cfg)
        except Exception:
            pass
        self.close_settings()

    def close_settings(self):
        try:
            config_loader.save_config(self.cfg)
        except Exception:
            pass
        self._update_monitor_static()
        self.sm.current = 'monitor'

    def request_permissions_ui(self):
        if IS_ANDROID:
            request_monitor_permissions()
            self.toast('已发起权限申请，请在系统弹窗中允许')
        else:
            self.toast('桌面端无需申请权限')

    def open_battery_ui(self):
        if IS_ANDROID:
            ok = open_battery_settings()
            if not ok:
                self.toast('无法自动跳转，请在系统设置 → 电池 → 应用中允许后台运行')
        else:
            self.toast('桌面端无需设置')

    def cleanup_now(self):
        try:
            removed = self.storage.cleanup(int(self.cfg.get('auto_clean_days', 14) or 0))
            self.refresh_settings()
            if removed:
                self.toast('已清理：%s' % ', '.join(removed))
            else:
                self.toast('没有需要清理的数据')
        except Exception:
            self.toast('清理失败')

    def show_disclaimer(self):
        content = Label(
            text='本软件仅用于个人睡眠声音与动作的娱乐性记录与分析，\n'
                 '不是医疗器械，不能用于任何疾病诊断或治疗。\n'
                 '全部音视频与数据仅保存在本机，不上传云端；\n'
                 '请勿用于未经他人同意的录制。',
            font_size='13sp', halign='center', valign='middle')
        content.bind(size=lambda inst, val: setattr(inst, 'text_size', (val[0] - dp(16), None)))
        pop = Popup(title='免责声明', content=content, size_hint=(0.86, 0.4))
        content.bind(on_touch_down=lambda inst, t: (pop.dismiss(), True)[1] if pop.collide_point(*t.pos) else False)
        btn = Button(text='知道了', size_hint_y=None, height=dp(40), on_release=lambda *a: pop.dismiss())
        box = BoxLayout(orientation='vertical')
        box.add_widget(content)
        box.add_widget(btn)
        pop.content = box
        pop.open()

    # ------------------------------------------------------------ 提示
    def toast(self, msg, duration=1.8):
        try:
            if self._toast_popup is not None:
                try:
                    self._toast_popup.dismiss()
                except Exception:
                    pass
            lbl = Label(text=str(msg), font_size='12sp', halign='center', valign='middle')
            lbl.bind(size=lambda inst, val: setattr(inst, 'text_size', (val[0] - dp(16), val[1] - dp(8))))
            pop = Popup(title='', content=lbl, size_hint=(0.88, 0.22), separator_height=0,
                        background='', background_color=(0.1, 0.12, 0.18, 0.92))
            self._toast_popup = pop
            pop.open()
            Clock.schedule_once(lambda dt: self._dismiss_toast(pop), duration)
        except Exception:
            pass

    def _dismiss_toast(self, pop):
        try:
            pop.dismiss()
        except Exception:
            pass
        if self._toast_popup is pop:
            self._toast_popup = None


if __name__ == '__main__':
    SleepWatcherApp().run()