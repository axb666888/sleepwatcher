# -*- coding: utf-8 -*-
"""Android 前台常驻服务（独立进程）。

由 buildozer.spec 的 services 声明为 sleepwatcher_service，主程序在开始监测时通过
android.start_service(..., foreground=True) 启动。本文件只负责让服务进程常驻并保持
系统通知，真正的采集与识别仍在主进程（Kivy UI 进程）内进行。
"""
import time


def main():
    try:
        while True:
            time.sleep(1.0)
    except Exception:
        pass


main()