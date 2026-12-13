import logging
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence
from uuid import uuid4


@dataclass(frozen=True)
class ConversionTask:
    """Represents a single conversion request."""

    asset_id: str
    source_path: str
    mode: str


@dataclass(frozen=True)
class ConversionResult:
    """Represents the result of a single conversion operation."""

    asset_id: Optional[str]
    source_path: str
    mode: str
    success: bool
    output_path: Optional[str] = None
    size_bytes: Optional[int] = None
    error: Optional[str] = None


class TgWebMConverter:
    """Handles conversion of media files to WebM format."""

    SUPPORTED_EXTENSIONS = [
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".bmp",
        ".tiff",
        ".mp4",
        ".webm",
    ]
    ICON_MAX_SIZE = 32 * 1024
    STICKER_MAX_SIZE = 256 * 1024

    def __init__(
        self,
        output_dir: str = "./webm",
        ffmpeg_command: str = "ffmpeg",
        ffprobe_command: str = "ffprobe",
        ffmpeg_threads: int = 2,
    ):
        self.output_dir = Path(output_dir).resolve()
        self.output_dir.mkdir(exist_ok=True, parents=True)
        self.ffmpeg_command = ffmpeg_command
        self.ffprobe_command = ffprobe_command
        self.ffmpeg_threads = max(1, ffmpeg_threads)
        self._check_dependencies()

    def _check_dependencies(self) -> None:
        """Check if ffmpeg is installed and accessible."""
        if not shutil.which(self.ffmpeg_command):
            logging.error(
                "%s not found. Please install it and ensure it's in your PATH.",
                self.ffmpeg_command,
            )
            raise FileNotFoundError(
                f"Required command not found: {self.ffmpeg_command}"
            )

    def _run_command(self, args: Sequence[str]) -> bool:
        """Run a subprocess command; log errors if any."""
        try:
            result = subprocess.run(
                args, capture_output=True, text=True, check=False
            )
            if result.returncode != 0:
                logging.error(
                    "Command failed: %s\nStderr: %s",
                    " ".join(args),
                    result.stderr.strip(),
                )
                return False
            return True
        except FileNotFoundError:
            logging.error("Command not found: %s", args[0])
            return False
        except Exception as error:
            logging.error(
                "An unexpected error occurred while running command: %s",
                str(error),
            )
            return False

    def is_supported_file(self, input_path: Path) -> bool:
        return input_path.suffix.lower() in self.SUPPORTED_EXTENSIONS

    def _reduce_file_size(
        self,
        file_path: Path,
        max_size: int,
        bitrate: str,
        crf: str,
        pix_fmt: str = "yuva420p",
    ) -> bool:
        if file_path.stat().st_size <= max_size:
            return True

        logging.info(
            "File is too large, attempting to reduce size for %s...",
            file_path.name,
        )
        temp_output = file_path.with_suffix(".tmp.webm")

        args = [
            self.ffmpeg_command,
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-c:v",
            "libvpx-vp9",
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-i",
            str(file_path),
            "-c:v",
            "libvpx-vp9",
            "-deadline",
            "good",
            "-cpu-used",
            "4",
            "-row-mt",
            "1",
            "-threads",
            str(self.ffmpeg_threads),
            "-b:v",
            bitrate,
            "-crf",
            crf,
            "-pix_fmt",
            pix_fmt,
            str(temp_output),
        ]

        if not self._run_command(args):
            logging.error("Failed during size reduction step.")
            if temp_output.exists():
                temp_output.unlink()
            return False

        temp_output.replace(file_path)
        final_size = file_path.stat().st_size
        if final_size > max_size:
            logging.error(
                "Could not reduce %s below %dKB. Final size: %dKB",
                file_path.name,
                max_size // 1024,
                final_size // 1024,
            )
            return False
        return True

    def _build_output_path(
        self,
        input_path: Path,
        mode: str,
        output_filename: Optional[str] = None,
        output_path: Optional[str] = None,
    ) -> Path:
        if output_path:
            return Path(output_path).resolve()

        if output_filename:
            return self.output_dir / output_filename

        if mode == "icon":
            return self.output_dir / f"{input_path.stem}_icon.webm"

        return self.output_dir / f"{input_path.stem}.webm"

    def _validate_input(
        self, input_path: Path, mode: str
    ) -> Optional[ConversionResult]:
        if not input_path.exists():
            logging.error("Input file not found: %s", input_path)
            return ConversionResult(
                asset_id=None,
                source_path=str(input_path),
                mode=mode,
                success=False,
                error=f"Input file not found: {input_path}",
            )

        if not self.is_supported_file(input_path):
            error = f"Unsupported input file: {input_path}"
            logging.error(error)
            return ConversionResult(
                asset_id=None,
                source_path=str(input_path),
                mode=mode,
                success=False,
                error=error,
            )

        return None

    def _convert_with_in_place_guard(
        self,
        input_path: Path,
        output_path: Path,
        converter: Callable[[Path], ConversionResult],
    ) -> ConversionResult:
        if input_path != output_path:
            return converter(output_path)

        temp_output_path = output_path.with_name(
            f"{output_path.stem}.tmp-{uuid4().hex}.webm"
        )
        result = converter(temp_output_path)

        if not result.success:
            if temp_output_path.exists():
                temp_output_path.unlink()
            return result

        temp_output_path.replace(output_path)
        return replace(
            result,
            output_path=str(output_path),
            size_bytes=output_path.stat().st_size,
        )

    def convert_file(
        self,
        input_file: str,
        mode: str,
        output_filename: Optional[str] = None,
        output_path: Optional[str] = None,
        asset_id: Optional[str] = None,
    ) -> ConversionResult:
        input_path = Path(input_file).resolve()
        validation_error = self._validate_input(input_path, mode)
        if validation_error:
            return ConversionResult(
                asset_id=asset_id,
                source_path=validation_error.source_path,
                mode=mode,
                success=False,
                error=validation_error.error,
            )

        resolved_output_path = self._build_output_path(
            input_path, mode, output_filename, output_path
        )
        resolved_output_path.parent.mkdir(parents=True, exist_ok=True)

        if mode not in ("icon", "sticker"):
            return ConversionResult(
                asset_id=asset_id,
                source_path=str(input_path),
                mode=mode,
                success=False,
                error=f"Unsupported conversion mode: {mode}",
            )

        return self._convert_with_in_place_guard(
            input_path,
            resolved_output_path,
            lambda target: self._encode(input_path, target, mode, asset_id),
        )

    @staticmethod
    def _detect_webm_codec_fast(input_path: Path) -> Optional[str]:
        try:
            with input_path.open("rb") as handle:
                header = handle.read(8192)
        except OSError:
            return None
        if len(header) < 16 or not header.startswith(b"\x1a\x45\xdf\xa3"):
            return None
        tracks_pos = header.find(b"\x16\x54\xae\x6b")
        if tracks_pos == -1:
            return None
        tracks_slice = header[tracks_pos:]
        if b"\x86\x85V_VP9" in tracks_slice:
            return "vp9"
        if b"\x86\x85V_VP8" in tracks_slice:
            return "vp8"
        return None

    @staticmethod
    def _needs_alpha(input_path: Path, mode: str) -> bool:
        if mode == "icon":
            return True
        suffix = input_path.suffix.lower()
        if suffix in (".jpg", ".jpeg"):
            return False
        if suffix != ".png":
            return True
        try:
            with input_path.open("rb") as handle:
                header = handle.read(65536)
        except OSError:
            return True
        if (
            len(header) < 33
            or header[:8] != b"\x89PNG\r\n\x1a\n"
            or header[25] not in (0, 2)
        ):
            return True
        # Only a complete walk to IDAT can rule out a color-key tRNS chunk.
        offset = 8
        while offset + 8 <= len(header):
            kind = header[offset + 4 : offset + 8]
            if kind == b"tRNS":
                return True
            if kind == b"IDAT":
                return False
            offset += 12 + int.from_bytes(header[offset : offset + 4], "big")
        return True

    def _webm_decoder(self, input_path: Path) -> List[str]:
        # FFmpeg's native VP8/VP9 decoders discard the WebM alpha plane.
        if input_path.suffix.lower() != ".webm":
            return []
        codec = self._detect_webm_codec_fast(input_path)
        if codec is None:
            codec = subprocess.check_output(
                [
                    self.ffprobe_command,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=codec_name",
                    "-of",
                    "csv=p=0",
                    str(input_path),
                ],
                timeout=20,
                text=True,
            ).strip()
        decoder = {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(codec)
        return ["-c:v", decoder] if decoder else []

    def _encode(
        self,
        input_path: Path,
        output_path: Path,
        mode: str,
        asset_id: Optional[str],
    ) -> ConversionResult:
        result = ConversionResult(asset_id, str(input_path), mode, False)
        icon = mode == "icon"
        scale = (
            "scale=100:100:force_original_aspect_ratio=decrease:flags=lanczos,"
            "format=yuva420p,pad=100:100:(ow-iw)/2:(oh-ih)/2:color=black@0"
            if icon
            else "scale='if(gte(iw,ih),512,-1)':'if(gte(iw,ih),-1,512)':flags=lanczos"
        )
        try:
            decoder = self._webm_decoder(input_path)
        except (OSError, subprocess.SubprocessError) as error:
            return replace(result, error=f"Failed to inspect WebM: {error}")

        pix_fmt = "yuva420p" if self._needs_alpha(input_path, mode) else "yuv420p"
        args = [
            self.ffmpeg_command,
            "-y",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            *decoder,
            "-threads",
            "1",
            "-filter_threads",
            "1",
            "-i",
            str(input_path),
            "-map",
            "0:v:0",
            "-vf",
            f"{scale},setsar=1,fps=30",
            "-t",
            "3",
            "-an",
            "-c:v",
            "libvpx-vp9",
            "-deadline",
            "realtime",
            "-cpu-used",
            "8",
            "-row-mt",
            "1",
            "-tile-columns",
            "2",
            "-lag-in-frames",
            "0",
            "-auto-alt-ref",
            "0",
            "-threads",
            str(self.ffmpeg_threads),
            "-b:v",
            "128K" if icon else "256K",
            "-crf",
            "35" if icon else "30",
            "-pix_fmt",
            pix_fmt,
            str(output_path),
        ]

        if not self._run_command(args):
            return replace(
                result, error=f"ffmpeg failed during {mode} conversion"
            )

        if not self._reduce_file_size(
            output_path,
            self.ICON_MAX_SIZE if icon else self.STICKER_MAX_SIZE,
            bitrate="96K" if icon else "200K",
            crf="45" if icon else "35",
            pix_fmt=pix_fmt,
        ):
            return replace(result, error=f"Failed to reduce {mode} file size")

        return replace(
            result,
            success=True,
            output_path=str(output_path),
            size_bytes=output_path.stat().st_size,
        )

    def convert_to_icon(self, input_file: str) -> bool:
        return self.convert_file(input_file, "icon").success

    def convert_to_sticker(self, input_file: str) -> bool:
        return self.convert_file(input_file, "sticker").success

    def convert_tasks(
        self,
        tasks: Iterable[ConversionTask],
        output_name_overrides: Optional[dict] = None,
    ) -> List[ConversionResult]:
        overrides = output_name_overrides or {}
        results: List[ConversionResult] = []

        for task in tasks:
            results.append(
                self.convert_file(
                    task.source_path,
                    task.mode,
                    output_filename=overrides.get(task.asset_id),
                    asset_id=task.asset_id,
                )
            )

        return results

    def find_supported_files(self, search_dir: str = ".") -> List[Path]:
        root = Path(search_dir)
        files = [
            path
            for path in root.iterdir()
            if path.is_file() and self.is_supported_file(path)
        ]
        return sorted(files)
