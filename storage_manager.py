# -*- coding: utf-8 -*-
"""存储管理：按日期保存事件 JSON、媒体片段，负责清理、导出与空间统计。"""
import os
import csv
import time
import json
import shutil
from pathlib import Path
from datetime import datetime, timedelta


def fmt_ts(ts):
    try:
        return time.strftime('%H:%M:%S', time.localtime(float(ts)))
    except Exception:
        return '--:--:--'


def fmt_duration(sec):
    sec = int(round(float(sec or 0)))
    if sec < 60:
        return '%ds' % sec
    m, s = divmod(sec, 60)
    if m < 60:
        return '%dm%02ds' % (m, s)
    h, m = divmod(m, 60)
    return '%dh%02dm' % (h, m)


def event_type_name(t):
    return {'snore': '打鼾', 'talking': '梦话', 'movement': '翻身'}.get(t, t)


def compute_stats(events):
    snore_sec = 0.0
    talking = 0
    movement = 0
    for e in events or []:
        t = e.get('type')
        if t == 'snore':
            snore_sec += float(e.get('duration', 0) or 0)
        elif t == 'talking':
            talking += 1
        elif t == 'movement':
            movement += 1
    return {
        'snore_sec': round(snore_sec, 1),
        'talking': talking,
        'movement': movement,
        'events': len(events or []),
    }


def _dir_size(path):
    total = 0
    try:
        for root, _dirs, files in os.walk(str(path)):
            for f in files:
                try:
                    total += os.path.getsize(os.path.join(root, f))
                except Exception:
                    pass
    except Exception:
        pass
    return total


class StorageManager:
    def __init__(self, root):
        self.root = Path(root)
        self.data_dir = self.root / 'data'
        self.data_dir.mkdir(parents=True, exist_ok=True)

    # ---------- 路径 ----------
    def day_dir(self, date_str, create=True):
        d = self.data_dir / str(date_str)
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def clips_dir(self, date_str, create=True):
        d = self.day_dir(date_str, create) / 'clips'
        if create:
            d.mkdir(parents=True, exist_ok=True)
        return d

    def events_path(self, date_str):
        return self.day_dir(date_str) / 'events.json'

    # ---------- 事件读写 ----------
    def load_events(self, date_str):
        p = self.events_path(date_str)
        if not p.exists():
            return []
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
            if isinstance(data, dict):
                return list(data.get('events', []))
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return []

    def save_events(self, date_str, events):
        p = self.events_path(date_str)
        payload = {'date': str(date_str), 'updated': time.time(), 'events': list(events or [])}
        try:
            tmp = p.with_name(p.name + '.tmp')
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
            os.replace(str(tmp), str(p))
            return True
        except Exception:
            return False

    def append_event(self, date_str, event):
        events = self.load_events(date_str)
        events.append(event)
        return self.save_events(date_str, events)

    # ---------- 汇总 ----------
    def list_days(self):
        days = []
        if not self.data_dir.exists():
            return days
        for d in sorted(self.data_dir.iterdir(), reverse=True):
            if not d.is_dir():
                continue
            name = d.name
            if len(name) != 10:
                continue
            ev = self.load_events(name)
            st = compute_stats(ev)
            days.append({
                'date': name,
                'snore': st['snore_sec'],
                'talking': st['talking'],
                'movement': st['movement'],
                'events': st['events'],
                'size': _dir_size(d),
            })
        return days

    def day_size_bytes(self, date_str):
        return _dir_size(self.day_dir(date_str, create=False))

    def total_size_bytes(self):
        return _dir_size(self.data_dir)

    # ---------- 自动清理 ----------
    def cleanup(self, keep_days):
        removed = []
        try:
            keep_days = int(keep_days or 0)
        except Exception:
            keep_days = 0
        if keep_days <= 0:
            return removed
        cutoff = datetime.now() - timedelta(days=keep_days)
        if not self.data_dir.exists():
            return removed
        for d in list(self.data_dir.iterdir()):
            if not d.is_dir():
                continue
            try:
                day = datetime.strptime(d.name, '%Y-%m-%d')
            except Exception:
                continue
            if day < cutoff:
                try:
                    shutil.rmtree(str(d))
                    removed.append(d.name)
                except Exception:
                    pass
        return removed

    # ---------- 导出 ----------
    def export_csv(self, date_str):
        events = self.load_events(date_str)
        out_dir = self.day_dir(date_str) / 'export'
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / ('events_%s.csv' % date_str)
        with open(str(out_path), 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.writer(f)
            w.writerow(['日期', '开始时间', '结束时间', '持续秒数', '类型', '置信度', '梦话文本', '录制模式', '媒体文件'])
            for e in events:
                w.writerow([
                    date_str,
                    fmt_ts(e.get('ts_start', 0)),
                    fmt_ts(e.get('ts_end', 0)),
                    round(float(e.get('duration', 0) or 0), 1),
                    event_type_name(e.get('type', '')),
                    e.get('confidence', ''),
                    e.get('transcript', ''),
                    e.get('mode', ''),
                    e.get('clip_path', ''),
                ])
        return str(out_path)

    def export_dest_dir(self):
        """导出媒体目标目录：Android 放公共 Download 目录，桌面放 data/export。"""
        dest = None
        if 'ANDROID_ROOT' in os.environ or 'ANDROID_PRIVATE' in os.environ:
            try:
                dest = Path('/storage/emulated/0/Download/SleepWatcher')
            except Exception:
                dest = None
        if dest is None:
            dest = self.root / 'export'
        return dest

    def export_media(self, date_str):
        clips = self.clips_dir(date_str, create=False)
        dest = self.export_dest_dir() / str(date_str)
        copied = 0
        if clips.exists():
            dest.mkdir(parents=True, exist_ok=True)
            for f in clips.iterdir():
                if f.is_file():
                    try:
                        shutil.copy2(str(f), str(dest / f.name))
                        copied += 1
                    except Exception:
                        pass
        return {'dest': str(dest), 'copied': copied}

    # ---------- 空间 ----------
    def disk_free_bytes(self):
        try:
            return int(shutil.disk_usage(str(self.root)).free)
        except Exception:
            return 0