# -*- coding: utf-8 -*-
"""配置加载与路径解析（桌面 / Android 通用）。"""
import os
import copy
import json
from pathlib import Path

DEFAULT_CONFIG = {
    'audio_conf_threshold': 0.6,
    'motion_threshold': 12.0,
    'pre_buffer_seconds': 3,
    'post_buffer_seconds': 3,
    'min_event_gap_seconds': 2,
    'auto_clean_days': 14,
    'enable_speech_transcribe': True,
    'save_media': True,
    'default_record_mode': 'event',
    'audio_block_seconds': 0.5,
    'audio_window_seconds': 1.5,
    'sample_rate': 16000,
    'camera_index': 0,
    'camera_fps': 8,
    'camera_width': 640,
    'camera_height': 480,
    'camera_rotate': 90,
    'camera_mirror': False,
    'motion_consecutive_frames': 3,
    'noise_floor_calibration_seconds': 10,
    'max_storage_gb': 0,
    'min_free_mb': 200,
    'enable_pose': True,
    'whisper_language': 'zh',
    'whisper_auto_download': True,
    'ffmpeg_path': '',
}

_NATIVE_LIB_DIR = None


def get_native_lib_dir():
    """Android 应用 native 库目录（lib/arm64-v8a，APK 安装后解压的 .so 所在只读可执行目录）。"""
    global _NATIVE_LIB_DIR
    if _NATIVE_LIB_DIR:
        return _NATIVE_LIB_DIR
    if not is_android():
        return ''
    try:
        from jnius import autoclass
        act = autoclass('org.kivy.android.PythonActivity').mActivity
        d = act.getApplicationInfo().nativeLibraryDir
        if d:
            _NATIVE_LIB_DIR = str(d)
        return _NATIVE_LIB_DIR or ''
    except Exception:
        return ''


def is_android():
    try:
        from kivy.utils import platform
        if platform:
            return platform == 'android'
    except Exception:
        pass
    return 'ANDROID_PRIVATE' in os.environ or 'ANDROID_ROOT' in os.environ


def get_app_dir():
    """代码与 assets 所在目录（打包后在 Android 的私有 app 目录）。"""
    return Path(__file__).resolve().parent


def get_app_root():
    """可写数据目录：Android 用 App 私有可写目录，桌面用项目目录。"""
    if is_android():
        try:
            from kivy.app import App
            app = App.get_running_app()
            if app is not None and getattr(app, 'user_data_dir', None):
                return Path(app.user_data_dir)
        except Exception:
            pass
        for env in ('ANDROID_PRIVATE', 'ANDROID_APP_PATH'):
            p = os.environ.get(env)
            if p:
                return Path(p)
    return get_app_dir()


def get_config_path(root=None):
    root = Path(root) if root else get_app_root()
    return root / 'config.yaml'


def get_asset_path(*parts, root=None):
    """按 项目/用户目录 → app 目录 → user_data 的顺序找 assets 文件。"""
    rel = Path('assets').joinpath(*parts)
    cands = []
    if root:
        cands.append(Path(root) / rel)
    cands.append(get_app_dir() / rel)
    if is_android():
        cands.append(get_app_root() / rel)
    for c in cands:
        if c.exists():
            return str(c)
    return str(cands[0])


def load_config(path=None):
    """读取配置；文件不存在时用默认值初始化。yaml 不可用时退回 json。"""
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    p = Path(path) if path else get_config_path()
    existed = p.exists()
    data = None
    if existed:
        text = None
        try:
            text = p.read_text(encoding='utf-8')
        except Exception:
            text = None
        if text:
            try:
                import yaml
                data = yaml.safe_load(text)
            except Exception:
                try:
                    data = json.loads(text)
                except Exception:
                    data = None
    if isinstance(data, dict):
        for k, v in data.items():
            cfg[k] = v
    elif not existed:
        # 桌面首次运行：如果项目目录有打包的 config.yaml 则复制内容
        try:
            import yaml
            bundled = get_app_dir() / 'config.yaml'
            if bundled.exists() and bundled.resolve() != p.resolve():
                d = yaml.safe_load(bundled.read_text(encoding='utf-8'))
                if isinstance(d, dict):
                    cfg.update(d)
        except Exception:
            pass
        save_config(cfg, p)
    return cfg


def save_config(cfg, path=None):
    p = Path(path) if path else get_config_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    text = None
    try:
        import yaml
        text = yaml.safe_dump(dict(cfg), allow_unicode=True, sort_keys=False)
    except Exception:
        text = json.dumps(dict(cfg), ensure_ascii=False, indent=2)
    try:
        tmp = p.with_name(p.name + '.tmp')
        tmp.write_text(text, encoding='utf-8')
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False