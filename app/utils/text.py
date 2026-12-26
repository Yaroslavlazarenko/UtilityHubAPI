import html
import json
import re
import shutil
import xml.etree.ElementTree as ET
from collections import deque


def cleanup_temp_dir(path: str):
    """Remove a temporary directory and all its contents."""
    shutil.rmtree(path, ignore_errors=True)


def _write_txt(filepath: str, pure_text: str) -> str:
    txt_filepath = filepath.rsplit(".", 1)[0] + ".txt"
    with open(txt_filepath, "w", encoding="utf-8") as f:
        f.write(pure_text)
    return txt_filepath


def clean_subtitles_to_text(filepath: str) -> str:
    """Strip VTT/SRT/JSON3/XML timecodes and HTML tags, returning plain text."""
    with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
        content = f.read()

    stripped = content.lstrip()
    cleaned_lines: list[str] = []

    # Handle json3 format
    if filepath.endswith(".json3") or (stripped.startswith("{") and '"events"' in stripped):
        try:
            data = json.loads(stripped)
            for ev in data.get("events", []):
                segs = ev.get("segs", [])
                line = html.unescape("".join(s.get("utf8", "") for s in segs)).strip()
                line = " ".join(line.split())
                if line:
                    cleaned_lines.append(line)
            return _write_txt(filepath, " ".join(cleaned_lines))
        except Exception:
            cleaned_lines = []

    # Handle XML / srv1 / ttml format
    if stripped.startswith("<?xml") or "<transcript" in stripped or "<timedtext" in stripped or "<tt " in stripped:
        try:
            root = ET.fromstring(stripped)
            for elem in root.iter():
                tag = elem.tag.split("}", 1)[-1]
                if tag in ("text", "p"):
                    txt = html.unescape("".join(elem.itertext())).strip()
                    txt = " ".join(txt.split())
                    if txt:
                        cleaned_lines.append(txt)
            return _write_txt(filepath, " ".join(cleaned_lines))
        except Exception:
            cleaned_lines = []

    # Standard VTT/SRT line-by-line parser (deduplicates 2-line rolling auto-caption cues)
    recent: deque[str] = deque(maxlen=4)
    in_header_block = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            in_header_block = False
            continue
        if line.startswith(("STYLE", "NOTE", "REGION")):
            in_header_block = True
            continue
        if in_header_block:
            continue
        if line.startswith(("WEBVTT", "Kind:", "Language:", "Style:")) or "-->" in line or line.isdigit():
            continue

        line = re.sub(r"<[^>]+>", "", line)
        line = html.unescape(line)
        line = " ".join(line.split())

        if line and line not in recent:
            cleaned_lines.append(line)
            recent.append(line)

    return _write_txt(filepath, " ".join(cleaned_lines))

def format_languages(subs_dict: dict) -> list:
    """Format yt-dlp language dict into a sorted list of {code, name} entries."""
    result = []
    for code, formats in subs_dict.items():
        name = code
        if formats and isinstance(formats, list) and 'name' in formats[0]:
            name = formats[0]['name']
        
        is_orig = '-orig' in code
        if is_orig and "Original" not in name:
            name += " (Original)"
            
        result.append({
            "code": code, 
            "name": name,
            "is_orig": is_orig
        })
    
    result.sort(key=lambda x: (not x["is_orig"], x["name"]))
    for item in result:
        del item["is_orig"]
        
    return result