"""Find installed media tools for Desktop launches without changing Windows PATH."""
import os
from pathlib import Path
import shutil


_NO_WINDOW_INSTALLED = False


def install_windows_no_window():
    """Prevent Windows console-window black flashes when spawning ffmpeg/ffprobe/yt-dlp."""
    global _NO_WINDOW_INSTALLED
    if _NO_WINDOW_INSTALLED or os.name != "nt":
        return
    import subprocess
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    if not create_no_window:
        return
    orig_popen = subprocess.Popen

    class _NoWindowPopen(orig_popen):
        def __init__(self, *args, **kwargs):
            flags = kwargs.get("creationflags", 0) or 0
            if not (flags & create_new_console):
                kwargs["creationflags"] = flags | create_no_window
            super().__init__(*args, **kwargs)

    subprocess.Popen = _NoWindowPopen
    _NO_WINDOW_INSTALLED = True


def ensure_media_tools():
    install_windows_no_window()
    if shutil.which('ffmpeg') and shutil.which('ffprobe'):return
    local=os.environ.get('LOCALAPPDATA')
    if not local:return
    views=Path(local)/'voyager-runtime'/'views'
    candidates=list(views.glob('*/native/ffmpeg/bin')) if views.exists() else []
    candidates.sort(key=lambda p:p.stat().st_mtime,reverse=True)
    for folder in candidates:
        if (folder/'ffmpeg.exe').is_file() and (folder/'ffprobe.exe').is_file():
            os.environ['PATH']=str(folder)+os.pathsep+os.environ.get('PATH','')
            return


_FC_SCRIPT_FLAG = None


def filter_complex_script_flag(ffmpeg_bin: str = "ffmpeg") -> str:
    """Return '-/filter_complex' on FFmpeg 7/8+ (where -filter_complex_script was removed) or '-filter_complex_script' on FFmpeg 6."""
    global _FC_SCRIPT_FLAG
    if _FC_SCRIPT_FLAG is not None:
        return _FC_SCRIPT_FLAG
    import subprocess
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        out = subprocess.check_output(
            [ffmpeg_bin, "-hide_banner", "-h", "long"],
            text=True,
            stderr=subprocess.STDOUT,
            timeout=8,
            creationflags=flags,
        )
        if "-filter_complex_script" in out:
            _FC_SCRIPT_FLAG = "-filter_complex_script"
        else:
            _FC_SCRIPT_FLAG = "-/filter_complex"
    except Exception:
        _FC_SCRIPT_FLAG = "-filter_complex_script"
    return _FC_SCRIPT_FLAG


_MEDIA_CHECK_CACHE = None


def check_media_tools(force: bool = False) -> dict:
    """Verify ffmpeg and ffprobe are installed and executable; cached per process."""
    global _MEDIA_CHECK_CACHE
    if _MEDIA_CHECK_CACHE is not None and not force:
        return dict(_MEDIA_CHECK_CACHE)
    ensure_media_tools()
    import subprocess
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    ffmpeg_path = shutil.which("ffmpeg")
    ffprobe_path = shutil.which("ffprobe")
    version = ""
    if ffmpeg_path:
        try:
            first_line = subprocess.check_output(
                [ffmpeg_path, "-version"],
                text=True,
                stderr=subprocess.STDOUT,
                timeout=6,
                creationflags=flags,
            ).splitlines()[0]
            version = first_line.strip()[:120]
        except Exception:
            version = ""
    ok = bool(ffmpeg_path and ffprobe_path and version)
    res = {
        "ok": ok,
        "ffmpeg": bool(ffmpeg_path),
        "ffprobe": bool(ffprobe_path),
        "version": version,
        "filter_complex_flag": filter_complex_script_flag(ffmpeg_path or "ffmpeg") if ffmpeg_path else "",
    }
    _MEDIA_CHECK_CACHE = res
    return dict(res)
