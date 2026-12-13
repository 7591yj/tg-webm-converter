from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List

from tg_webm_converter.converter import TgWebMConverter

_EMIT_LOCK = threading.Lock()
_MAX_LIGHT_PIXELS = 1280 * 720


def _emit(event: Dict) -> None:
    line = json.dumps(event)
    with _EMIT_LOCK:
        print(line, flush=True)


def _is_relative_to(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_task_output_path(task: Dict, output_root: Path) -> Path:
    output_path = Path(task["outputPath"]).resolve()
    if not _is_relative_to(output_path, output_root):
        raise ValueError(
            f"Task outputPath must be inside outputRoot: {output_path}"
        )
    return output_path


def _task_sticker_id(task: Dict) -> str:
    return task["stickerId"]


def _is_heavy_input(source_path: str, ffprobe: str) -> bool:
    # Compressed size says little about the memory needed for decoded frames.
    try:
        with open(source_path, "rb") as source:
            header = source.read(24)
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            width = int.from_bytes(header[16:20], "big")
            height = int.from_bytes(header[20:24], "big")
        elif header[:6] in (b"GIF87a", b"GIF89a"):
            width = int.from_bytes(header[6:8], "little")
            height = int.from_bytes(header[8:10], "little")
        else:
            dimensions = subprocess.check_output(
                [
                    ffprobe, "-v", "error", "-threads", "1",
                    "-select_streams", "v:0", "-show_entries", "stream=width,height",
                    "-of", "csv=p=0", source_path,
                ],
                timeout=10, text=True, stderr=subprocess.DEVNULL,
            )
            width, height = map(int, dimensions.strip().split(","))
        return not 0 < width * height <= _MAX_LIGHT_PIXELS
    except (OSError, ValueError, subprocess.SubprocessError):
        return True


def run_from_request(payload: Dict) -> int:
    output_root = Path(payload["outputRoot"]).resolve()
    tasks: List[Dict] = payload["tasks"]
    task_output_paths = {
        _task_sticker_id(task): _resolve_task_output_path(task, output_root)
        for task in tasks
    }
    cpu_count = os.cpu_count() or 2
    max_workers = min(len(tasks), max(2, min(cpu_count, 8))) if tasks else 1
    ffmpeg_threads = 1 if max_workers >= 4 else 2
    converter = TgWebMConverter(
        str(output_root),
        ffmpeg_command=os.environ.get("STICKER_SMITH_FFMPEG", "ffmpeg"),
        ffprobe_command=os.environ.get("STICKER_SMITH_FFPROBE", "ffprobe"),
        ffmpeg_threads=ffmpeg_threads,
    )

    _emit(
        {
            "type": "job_started",
            "jobId": payload["jobId"],
            "taskCount": len(tasks),
        }
    )

    heavy_slots = threading.Semaphore(2)

    def process_task(task: Dict) -> bool:
        sticker_id = _task_sticker_id(task)
        _emit(
            {
                "type": "sticker_started",
                "jobId": payload["jobId"],
                "stickerId": sticker_id,
                "mode": task["mode"],
            }
        )

        heavy = max_workers > 2 and _is_heavy_input(
            task["sourcePath"], converter.ffprobe_command
        )
        if heavy:
            heavy_slots.acquire()
        try:
            result = converter.convert_file(
                task["sourcePath"],
                task["mode"],
                output_path=str(task_output_paths[sticker_id]),
                asset_id=sticker_id,
            )
        finally:
            if heavy:
                heavy_slots.release()

        if result.success:
            _emit(
                {
                    "type": "sticker_completed",
                    "jobId": payload["jobId"],
                    "stickerId": sticker_id,
                    "mode": task["mode"],
                    "outputPath": result.output_path,
                    "sizeBytes": result.size_bytes,
                }
            )
            return True

        _emit(
            {
                "type": "sticker_failed",
                "jobId": payload["jobId"],
                "stickerId": sticker_id,
                "mode": task["mode"],
                "error": result.error,
            }
        )
        return False

    if max_workers <= 1:
        outcomes = [process_task(task) for task in tasks]
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            outcomes = list(pool.map(process_task, tasks))

    success_count = sum(1 for ok in outcomes if ok)
    failure_count = len(outcomes) - success_count

    _emit(
        {
            "type": "job_finished",
            "jobId": payload["jobId"],
            "successCount": success_count,
            "failureCount": failure_count,
        }
    )

    return 0 if failure_count == 0 else 1


def main() -> int:
    # Electron writes UTF-8 bytes even on systems with another default code page.
    payload = json.load(sys.stdin.buffer)
    return run_from_request(payload)


if __name__ == "__main__":
    raise SystemExit(main())
