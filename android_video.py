# -*- coding: utf-8 -*-
"""Android 原生视频回放浮层（VideoView + MediaController），绕开 Kivy VideoPlayer 在 Android 上缺少
ffpyplayer 播放后端的问题。桌面端仍走 Kivy VideoPlayer。"""
import os
import threading

from config_loader import is_android

_lock = threading.RLock()
_state = {'activity': None, 'container': None, 'video': None, 'refs': []}


def _make_runnable(fn):
    from jnius import PythonJavaClass, java_method

    class _R(PythonJavaClass):
        __javainterfaces__ = ['java/lang/Runnable']
        __javacontext__ = 'app'

        @java_method('()V')
        def run(self):
            try:
                fn()
            except Exception as e:
                print('ANDROID_VIDEO runnable error', repr(e))

    return _R()


def close_video():
    if not is_android():
        return
    with _lock:
        act = _state.get('activity')
        cont = _state.get('container')
        vv = _state.get('video')
        _state['activity'] = None
        _state['container'] = None
        _state['video'] = None
        _state['refs'] = []
    if not act or not cont:
        return
    try:
        def _remove():
            try:
                if vv is not None:
                    vv.stopPlayback()
            except Exception:
                pass
            try:
                cont.setVisibility(8)
            except Exception:
                pass
            try:
                cont.removeAllViews()
            except Exception:
                pass
            try:
                parent = cont.getParent()
                if parent is not None:
                    parent.removeView(cont)
            except Exception:
                pass

        act.runOnUiThread(_make_runnable(_remove))
    except Exception:
        pass


def play_video(path, offset_sec=0.0, on_closed=None):
    """在应用界面之上弹出原生视频播放浮层。成功返回 True。"""
    if not is_android() or not path or not os.path.exists(path):
        return False
    try:
        close_video()
        from jnius import autoclass, PythonJavaClass, java_method

        activity = autoclass('org.kivy.android.PythonActivity').mActivity
        FrameLayout = autoclass('android.widget.FrameLayout')
        FLParams = autoclass('android.widget.FrameLayout$LayoutParams')
        VideoView = autoclass('android.widget.VideoView')
        MediaController = autoclass('android.widget.MediaController')
        Button = autoclass('android.widget.Button')
        Gravity = autoclass('android.view.Gravity')
        Color = autoclass('android.graphics.Color')
        JString = autoclass('java.lang.String')

        vv_ref = [None]
        container_ref = [None]
        refs = []

        class _Prepared(PythonJavaClass):
            __javainterfaces__ = ['android/media/MediaPlayer$OnPreparedListener']
            __javacontext__ = 'app'

            @java_method('(Landroid/media/MediaPlayer;)V')
            def onPrepared(self, mp):
                try:
                    vv = vv_ref[0]
                    if vv is None:
                        return
                    off = float(offset_sec or 0.0)
                    if off > 0.2:
                        vv.seekTo(int(off * 1000))
                    vv.start()
                except Exception as e:
                    print('ANDROID_VIDEO prepared error', repr(e))

        class _Error(PythonJavaClass):
            __javainterfaces__ = ['android/media/MediaPlayer$OnErrorListener']
            __javacontext__ = 'app'

            @java_method('(Landroid/media/MediaPlayer;II)Z')
            def onError(self, mp, what, extra):
                print('ANDROID_VIDEO player error', what, extra)
                return True

        class _Click(PythonJavaClass):
            __javainterfaces__ = ['android/view/View$OnClickListener']
            __javacontext__ = 'app'

            @java_method('(Landroid/view/View;)V')
            def onClick(self, v):
                try:
                    close_video()
                except Exception:
                    pass
                try:
                    if on_closed:
                        on_closed()
                except Exception:
                    pass

        prepared = _Prepared()
        err_listener = _Error()
        click = _Click()
        refs.extend([prepared, err_listener, click])

        def _build():
            try:
                container = FrameLayout(activity)
                container.setBackgroundColor(Color.BLACK)
                vv = VideoView(activity)
                vv.setBackgroundColor(Color.BLACK)
                vv.setOnPreparedListener(prepared)
                vv.setOnErrorListener(err_listener)
                mc = MediaController(activity)
                mc.setAnchorView(vv)
                vv.setMediaController(mc)
                vparams = FLParams(-1, -1)
                vparams.gravity = Gravity.CENTER
                container.addView(vv, vparams)
                vv_ref[0] = vv
                container_ref[0] = container

                btn = Button(activity)
                btn.setText(JString('关闭回放'))
                btn.setTextSize(14.0)
                btn.setTextColor(Color.WHITE)
                btn.setBackgroundColor(Color.parseColor('#CC334155'))
                bparams = FLParams(-2, -2)
                bparams.gravity = Gravity.TOP | Gravity.END
                bparams.topMargin = 60
                bparams.rightMargin = 40
                container.addView(btn, bparams)
                btn.setOnClickListener(click)

                vv.setVideoPath(str(path))
                vv.requestFocus()
                activity.addContentView(container, FLParams(-1, -1))
                with _lock:
                    _state['activity'] = activity
                    _state['container'] = container
                    _state['video'] = vv
                    _state['refs'] = refs
            except Exception as e:
                print('ANDROID_VIDEO build error', repr(e))

        build = _make_runnable(_build)
        refs.append(build)
        activity.runOnUiThread(build)
        return True
    except Exception as e:
        print('ANDROID_VIDEO play error', repr(e))
        return False