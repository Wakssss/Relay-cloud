"""Find installed media tools for Desktop launches without changing Windows PATH."""
import os
from pathlib import Path
import shutil


def ensure_media_tools():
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
