import io
import json
from unittest.mock import MagicMock, patch

import pytest

from tg_webm_converter.gui_api import main, run_from_request


def test_reads_utf8_paths_independently_of_the_windows_code_page():
    request = {"sourcePath": "검사 🎉.webm"}
    raw = json.dumps(request, ensure_ascii=False).encode("utf-8")
    stdin = io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252")
    with patch("sys.stdin", stdin), patch(
        "tg_webm_converter.gui_api.run_from_request"
    ) as run:
        main()
    run.assert_called_once_with(request)


def test_run_from_request_emits_ndjson_events(capsys, tmp_path):
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"img")

    success_result = MagicMock(
        success=True,
        output_path=str(tmp_path / "icon.webm"),
        size_bytes=42,
    )

    with patch("tg_webm_converter.gui_api.TgWebMConverter") as converter_class:
        converter_class.return_value.convert_file.return_value = success_result

        exit_code = run_from_request(
            {
                "jobId": "job-1",
                "outputRoot": str(tmp_path / "out"),
                "tasks": [
                    {
                        "stickerId": "sticker-1",
                        "sourcePath": str(image_path),
                        "mode": "icon",
                        "outputPath": str(tmp_path / "out" / "icon.webm"),
                    }
                ],
            }
        )

    assert exit_code == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["type"] for event in events] == [
        "job_started",
        "sticker_started",
        "sticker_completed",
        "job_finished",
    ]
    assert events[2]["outputPath"].endswith("icon.webm")
    converter_class.return_value.convert_file.assert_called_once_with(
        str(image_path),
        "icon",
        output_path=str((tmp_path / "out" / "icon.webm").resolve()),
        asset_id="sticker-1",
    )


def test_run_from_request_returns_failure_exit_code(capsys, tmp_path):
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"img")

    failure_result = MagicMock(success=False, error="ffmpeg failed")

    with patch("tg_webm_converter.gui_api.TgWebMConverter") as converter_class:
        converter_class.return_value.convert_file.return_value = failure_result

        exit_code = run_from_request(
            {
                "jobId": "job-1",
                "outputRoot": str(tmp_path / "out"),
                "tasks": [
                    {
                        "stickerId": "sticker-1",
                        "sourcePath": str(image_path),
                        "mode": "sticker",
                        "outputPath": str(tmp_path / "out" / "sticker-1.webm"),
                    }
                ],
            }
        )

    assert exit_code == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[2]["type"] == "sticker_failed"
    assert events[-1]["failureCount"] == 1


def test_run_from_request_rejects_output_path_outside_output_root(tmp_path):
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"img")

    with pytest.raises(ValueError, match="inside outputRoot"):
        run_from_request(
            {
                "jobId": "job-1",
                "outputRoot": str(tmp_path / "out"),
                "tasks": [
                    {
                        "stickerId": "sticker-1",
                        "sourcePath": str(image_path),
                        "mode": "sticker",
                        "outputPath": str(tmp_path / "elsewhere" / "sticker-1.webm"),
                    }
                ],
            }
        )


def test_run_from_request_processes_batch_in_parallel_and_isolates_failures(
    capsys, tmp_path
):
    tasks = []
    for i in range(6):
        img = tmp_path / f"img-{i}.png"
        img.write_bytes(b"img")
        tasks.append(
            {
                "stickerId": f"s-{i}",
                "sourcePath": str(img),
                "mode": "sticker",
                "outputPath": str(tmp_path / "out" / f"s-{i}.webm"),
            }
        )

    def fake_convert(source_path, mode, output_path=None, asset_id=None):
        if asset_id == "s-2":
            return MagicMock(success=False, error="corrupt")
        return MagicMock(success=True, output_path=output_path, size_bytes=123)

    with patch("tg_webm_converter.gui_api.TgWebMConverter") as converter_class:
        converter_class.return_value.convert_file.side_effect = fake_convert
        exit_code = run_from_request(
            {
                "jobId": "job-batch",
                "outputRoot": str(tmp_path / "out"),
                "tasks": tasks,
            }
        )

    assert exit_code == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events[0] == {
        "type": "job_started",
        "jobId": "job-batch",
        "taskCount": 6,
    }
    assert events[-1] == {
        "type": "job_finished",
        "jobId": "job-batch",
        "successCount": 5,
        "failureCount": 1,
    }
    completed = {e["stickerId"] for e in events if e["type"] == "sticker_completed"}
    failed = {e["stickerId"] for e in events if e["type"] == "sticker_failed"}
    assert completed == {"s-0", "s-1", "s-3", "s-4", "s-5"}
    assert failed == {"s-2"}


def test_gate_high_resolution_and_unknown_inputs_even_if_tiny(tmp_path):
    from tg_webm_converter.gui_api import _is_heavy_input

    source = tmp_path / "small.mp4"
    source.write_bytes(b"video")
    with patch("subprocess.check_output", side_effect=["3840,2160", "512,280", "N/A"]):
        assert _is_heavy_input(str(source), "ffprobe")
        assert not _is_heavy_input(str(source), "ffprobe")
        assert _is_heavy_input(str(source), "ffprobe")
