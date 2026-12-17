# -*- coding: utf-8 -*-
"""Android 前台服务、权限与电池优化引导封装；桌面端全部为空实现。

Android 端使用 python-for-android 自带的 PythonService（buildozer.spec 里通过
services = sleepwatcher_service:sleepwatcher_service.py 声明），启动后系统通知栏常驻
「睡眠监测运行中」，用于降低主进程被系统回收的概率。
"""
import os

try:
    from kivy.utils import platform
except Exception:
    platform = 'linux'

IS_ANDROID = (platform == 'android')

RECORD_AUDIO = 'android.permission.RECORD_AUDIO'
CAMERA = 'android.permission.CAMERA'
POST_NOTIFICATIONS = 'android.permission.POST_NOTIFICATIONS'
SERVICE_NAME = 'sleepwatcher_service'


def has_permission(perm):
    if not IS_ANDROID:
        return True
    try:
        from android.permissions import check_permission
        return bool(check_permission(perm))
    except Exception:
        return True


def request_permissions(perms):
    if not IS_ANDROID:
        return
    try:
        from android.permissions import request_permissions as _rp
        _rp(list(perms))
    except Exception:
        pass


def request_monitor_permissions():
    if not IS_ANDROID:
        return
    request_permissions([RECORD_AUDIO, CAMERA, POST_NOTIFICATIONS])


def monitor_permissions_granted():
    if not IS_ANDROID:
        return True
    return has_permission(RECORD_AUDIO) and has_permission(CAMERA)


def start_foreground(title='SleepWatcher', text='睡眠监测运行中'):
    """启动前台常驻服务；返回是否成功。"""
    if not IS_ANDROID:
        return False
    try:
        from android import start_service
    except Exception:
        return False
    try:
        import inspect
        params = inspect.signature(start_service).parameters
        kwargs = {}
        if 'python_service' in params:
            kwargs['python_service'] = SERVICE_NAME
        if 'foreground' in params:
            kwargs['foreground'] = True
        if 'sticky' in params:
            kwargs['sticky'] = True
        start_service(title, text, **kwargs)
        return True
    except Exception:
        try:
            start_service(title, text, SERVICE_NAME)
            return True
        except Exception:
            return False


def stop_foreground():
    if not IS_ANDROID:
        return
    try:
        from android import stop_service
        stop_service()
    except Exception:
        pass


def set_keep_screen_on(on=True):
    """监测期间保持屏幕常亮：应用处于前台时系统不会限制麦克风/相机使用（Android 14 后台限制）。"""
    if not IS_ANDROID:
        return
    try:
        from android import mActivity
        win = mActivity.getWindow()
        if on:
            win.addFlags(128)  # WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        else:
            win.clearFlags(128)
    except Exception:
        pass


def open_battery_settings():
    """跳转系统电池优化白名单设置，引导用户允许后台常驻。"""
    if not IS_ANDROID:
        return False
    try:
        from jnius import autoclass
        from android import mActivity
        activity = mActivity
        Intent = autoclass('android.content.Intent')
        Settings = autoclass('android.provider.Settings')
        Uri = autoclass('android.net.Uri')
        try:
            intent = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
            intent.setData(Uri.parse('package:' + str(activity.getPackageName())))
        except Exception:
            intent = Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
        activity.startActivity(intent)
        return True
    except Exception:
        return False