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
