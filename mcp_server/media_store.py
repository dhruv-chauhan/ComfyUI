"""Shared ComfyUI input and output mounts. Only new input files are writable."""
import base64
import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlencode

from mcp.server.fastmcp.exceptions import ToolError

ROOT = Path("/media")
CHUNK = 1024 * 1024
MAX_UPLOAD = 512 * CHUNK
TYPES = {ext: kind for kind, extensions in {
    "image": "png jpg jpeg webp gif",
    "audio": "wav flac mp3 ogg m4a",
    "video": "mp4 mov webm mkv",
}.items() for ext in extensions.split()}
write_lock = threading.Lock()


def kind(path):
    return TYPES.get(path.suffix.lower().lstrip("."))


def check_header(path, data):
    ext = path.suffix.lower()
    checks = {
        ".png": data.startswith(b"\x89PNG\r\n\x1a\n"), ".gif": data.startswith((b"GIF87a", b"GIF89a")),
        ".jpg": data.startswith(b"\xff\xd8\xff"), ".jpeg": data.startswith(b"\xff\xd8\xff"),
        ".mp3": data.startswith((b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2")),
        ".flac": data.startswith(b"fLaC"), ".ogg": data.startswith(b"OggS"),
        ".webp": data.startswith(b"RIFF") and data[8:12] == b"WEBP",
        ".wav": data.startswith(b"RIFF") and data[8:12] == b"WAVE",
    }
    if ext in (".mp4", ".mov", ".m4a"):
        valid = data[4:8] == b"ftyp"
    elif ext in (".webm", ".mkv"):
        valid = data.startswith(b"\x1aE\xdf\xa3")
    else:
        valid = checks.get(ext, False)
    if not valid:
        raise ToolError("Unsupported media or file header does not match extension.")


def resolve(path):
    parts = path.split("/")
    if (len(parts) < 2 or parts[0] not in ("input", "output")
            or any(not p or p.startswith(".") or "\\" in p or ":" in p or not p.isprintable() for p in parts)):
        raise ToolError("Use a media path from list_media, including input/ or output/.")
    file = ROOT.joinpath(*parts)
    if not kind(file) or file.resolve() != file or not file.is_file():
        raise ToolError("Media file unavailable.")
    return file


def describe(file):
    area, *dirs, name = file.relative_to(ROOT).parts
    query = urlencode({"type": area, "subfolder": "/".join(dirs), "filename": name})
    stat = file.stat()
    return {"path": file.relative_to(ROOT).as_posix(), "bytes": stat.st_size, "kind": kind(file),
            "modified_ns": stat.st_mtime_ns, "view_url": os.environ["STUDIO_URL"] + "/view?" + query}


def browse(area, media_type, search, offset, limit):
    if area not in ("input", "output", "all") or media_type not in ("all", *set(TYPES.values())):
        raise ToolError("Use input/output/all and image/audio/video/all.")
    if offset < 0 or not 1 <= limit <= 100:
        raise ToolError("Use a nonnegative offset and a limit of 1–100.")
    results = []
    for folder in (("input", "output") if area == "all" else (area,)):
        for root, dirs, files in os.walk(ROOT / folder):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                file = Path(root) / name
                if (not name.startswith(".") and kind(file) and media_type in ("all", kind(file))
                        and search.casefold() in str(file.relative_to(ROOT)).casefold() and not file.is_symlink()):
                    results.append(describe(file))
    results.sort(key=lambda item: (-item["modified_ns"], item["path"]))
    return {"total": len(results), "items": results[offset:offset + limit]}


def read_chunk(path, offset, length):
    file = resolve(path)
    info = describe(file)
    if not 0 <= offset < info["bytes"] or not 1 <= length <= CHUNK:
        raise ToolError("Check the byte offset and request 1–1048576 bytes.")
    with file.open("rb") as stream:
        stream.seek(offset)
        data = stream.read(length)
    return {**info, "data_base64": base64.b64encode(data).decode(), "next_offset": offset + len(data)}


def reuse_output(path):
    """Publish a completed output as a new input without a round trip through the agent."""
    if not path.startswith("output/"):
        raise ToolError("Select a saved output/ media file.")
    source = resolve(path)
    stat = source.stat()
    if not 0 < stat.st_size <= MAX_UPLOAD:
        raise ToolError("Choose a nonempty output up to 512 MiB.")
    folder = ROOT / "input" / ".mcp"
    folder.mkdir(exist_ok=True)
    target = folder.parent / ("mcp-" + uuid.uuid4().hex + source.suffix.lower())
    with source.open("rb") as reader:
        check_header(source, reader.read(16))
        reader.seek(0)
        with tempfile.NamedTemporaryFile(dir=folder, suffix=".part", delete=False) as writer:
            partial = Path(writer.name)
            try:
                shutil.copyfileobj(reader, writer, CHUNK)
                writer.flush()
                if writer.tell() != stat.st_size or source.stat().st_mtime_ns != stat.st_mtime_ns:
                    raise ToolError("Output is still changing. Wait for the job to finish.")
            except Exception:
                partial.unlink(missing_ok=True)
                raise
    partial.rename(target)
    return {**describe(target), "input_name": target.name}


def upload(owner, filename, data_base64, upload_id, offset, final, sha256):
    if not re.fullmatch(r"[\w()-][\w. ()-]{0,159}", filename) or not kind(Path(filename)):
        raise ToolError("Use a simple media filename with a supported extension, without directories.")
    if upload_id and not re.fullmatch("[0-9a-f]{32}", upload_id):
        raise ToolError("Invalid upload ID.")
    if not data_base64 or len(data_base64) > 4 * ((CHUNK + 2) // 3):
        raise ToolError("Send up to 1 MiB per chunk.")
    try:
        data = base64.b64decode(data_base64, validate=True)
    except ValueError:
        raise ToolError("Invalid base64.") from None
    if len(data) > CHUNK or offset < 0 or offset + len(data) > MAX_UPLOAD:
        raise ToolError("Maximum upload is 512 MiB in 1 MiB chunks.")
    uid = upload_id or uuid.uuid4().hex
    folder = ROOT / "input" / ".mcp"
    target = ROOT / "input" / ("mcp-" + uid + "-" + filename)
    partial = folder / (uid + "-" + owner + "-" + filename + ".part")
    with write_lock:
        if not upload_id:
            if offset:
                raise ToolError("Start at offset zero.")
            check_header(target, data)
            folder.mkdir(exist_ok=True)
            for abandoned in folder.glob("*.part"):
                if abandoned.stat().st_mtime < time.time() - 86400:
                    abandoned.unlink(missing_ok=True)
        elif not partial.is_file() or partial.stat().st_size != offset:
            raise ToolError("Unknown upload, filename or offset.")
        with partial.open("ab" if upload_id else "xb") as stream:
            stream.write(data)
        if not final:
            return {"upload_id": uid, "next_offset": offset + len(data)}
        with partial.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if sha256 and digest != sha256:
            partial.unlink()
            raise ToolError("Checksum mismatch. Start the upload again.")
        if target.exists():
            raise ToolError("Destination already exists.")
        partial.rename(target)
    return {**describe(target), "sha256": digest, "input_name": target.relative_to(ROOT / "input").as_posix()}
