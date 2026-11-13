from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock
import wave

import pytest

from video_workbench.engine import MediaEngine, _subtitle_text, _subtitles, _timestamp


@pytest.fixture(scope="module")
def media(tmp_path_factory):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg integration requires ffmpeg and ffprobe")
    directory = tmp_path_factory.mktemp("synthetic-media")
    path = directory / "source.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                    "testsrc=size=160x120:rate=10:duration=2", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=44100:duration=2", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)],
                   check=True, timeout=30, capture_output=True)
    return path


def test_real_probe_trim_frames_and_audio(media, tmp_path):
    engine = MediaEngine()
    probe = engine.probe(media)
    assert probe["has_video"] and probe["has_audio"]
    assert probe["duration_seconds"] == pytest.approx(2, abs=.15)
    trimmed = tmp_path / "clip.mp4"
    result = engine.trim(media, trimmed, .4, 1.4)
    assert result["duration_seconds"] == pytest.approx(1)
    assert engine.probe(trimmed)["duration_seconds"] == pytest.approx(1, abs=.15)
    frames = engine.extract_frames(media, tmp_path / "frames", [0, .8], width=320)
    assert [frame["timestamp_seconds"] for frame in frames] == [0, .8]
    for frame in frames:
        image = Path(frame["path"])
        assert image.read_bytes().startswith(b"\xff\xd8")
        dimensions = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                                                "stream=width,height", "-of", "json", str(image)],
                                               check=True, capture_output=True, text=True).stdout)
        assert dimensions["streams"][0]["width"] == 320
    audio = tmp_path / "audio.wav"
    engine.extract_audio(media, audio)
    with wave.open(str(audio)) as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)


def test_real_transform_speed_and_mute(media, tmp_path):
    engine = MediaEngine()
    destination = tmp_path / "fast.mp4"
    engine.transform(media, destination, width=80, speed=2)
    probe = engine.probe(destination)
    assert probe["duration_seconds"] == pytest.approx(1, abs=.2)
    assert next(s for s in probe["streams"] if s["codec_type"] == "video")["width"] == 80
    destination = tmp_path / "muted.mp4"
    engine.transform(media, destination, mute=True, speed=.5)
    probe = engine.probe(destination)
    assert not probe["has_audio"]
    assert probe["duration_seconds"] == pytest.approx(4, abs=.3)


def test_real_embedded_captions(media, tmp_path):
    caption = tmp_path / "captions.srt"
    caption.write_text("1\n00:00:00,100 --> 00:00:01,100\nCaption example.\n", encoding="utf-8")
    subtitled = tmp_path / "subtitled.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(media), "-i", str(caption),
                    "-map", "0", "-map", "1:0", "-c", "copy", str(subtitled)],
                   check=True, timeout=30, capture_output=True)
    engine = MediaEngine()
    exported = tmp_path / "exported.srt"
    result = engine.extract_captions(subtitled, exported)
    assert result["stream_index"] == 2
    assert "Caption example." in exported.read_text()
    with pytest.raises(ValueError, match="No matching"):
        engine.extract_captions(media, tmp_path / "missing.srt")


def test_non_media_playlist_cannot_open_referenced_files(media, tmp_path):
    playlist = tmp_path / "disguised.mp4"
    playlist.write_text(f"ffconcat version 1.0\nfile '{media}'\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="failed"):
        MediaEngine().probe(playlist)


def test_output_never_overwrites_input_or_existing_output(media, tmp_path):
    engine = MediaEngine()
    original = media.read_bytes()
    with pytest.raises(ValueError, match="differ"):
        engine.trim(media, media, 0, 1)
    assert media.read_bytes() == original
    destination = tmp_path / "exists.mp4"
    destination.write_bytes(b"keep")
    with pytest.raises(ValueError, match="already exists"):
        engine.transform(media, destination)
    assert destination.read_bytes() == b"keep"


@pytest.mark.parametrize("start,end", [(math.nan, 1), (0, math.inf), (-1, 1), (1, .5), (0, 4), (True, 1)])
def test_trim_rejects_invalid_intervals(media, tmp_path, start, end):
    with pytest.raises(ValueError):
        MediaEngine().trim(media, tmp_path / "invalid.mp4", start, end)


@pytest.mark.parametrize("parameters", [{"width": 3}, {"height": 0}, {"speed": 0}, {"speed": math.nan},
                                         {"speed": 5}, {"width": True}, {"mute": "yes"}])
def test_transform_validates_typed_parameters(media, tmp_path, parameters):
    with pytest.raises(ValueError):
        MediaEngine().transform(media, tmp_path / "invalid.mp4", **parameters)


def test_frame_bounds_and_failed_operations_leave_no_published_file(media, tmp_path, monkeypatch):
    engine = MediaEngine()
    with pytest.raises(ValueError, match="before media duration"):
        engine.extract_frames(media, tmp_path / "frames", [2])
    with pytest.raises(ValueError):
        engine.extract_frames(media, tmp_path / "frames", [math.nan])
    def fail(source, arguments, destination, **kwargs):
        destination.write_bytes(b"partial")
        raise RuntimeError("simulated failure")
    monkeypatch.setattr(engine, "_ffmpeg", fail)
    with pytest.raises(RuntimeError, match="simulated"):
        engine.trim(media, tmp_path / "failed.mp4", 0, 1)
    assert not (tmp_path / "failed.mp4").exists()
    assert not list(tmp_path.glob(".media-*"))


def test_timestamp_carries_and_subtitle_escaping():
    assert _timestamp(59.9996) == "00:01:00,000"
    assert _timestamp(3599.9996, True) == "01:00:00.000"
    assert _timestamp(360_000) == "100:00:00,000"
    assert _subtitle_text("<b>& text\n\n\x00next -->") == "&lt;b&gt;&amp; text next --&gt;"
    segment = {"start": 0, "end": .9996, "text": "hello <tag> & friend"}
    assert "00:00:00,000 --> 00:00:01,000" in _subtitles([segment])
    assert _subtitles([segment], True).startswith("WEBVTT\n\n1\n")
    assert "&lt;tag&gt; &amp; friend" in _subtitles([segment], True)


def test_transcribe_preserves_words_and_inference_options(media, tmp_path, monkeypatch):
    engine = MediaEngine()
    word = SimpleNamespace(start=.1, end=.4, word=" Hello", probability=.9)
    segment = SimpleNamespace(id=0, seek=0, start=.1, end=.6, text=" Hello <world> & friends",
                              tokens=[1, 2], temperature=0, avg_logprob=-.2,
                              compression_ratio=.5, no_speech_prob=.01, words=[word])
    model = Mock()
    def transcribe(audio, **options):
        assert Path(audio).suffix == ".wav"
        assert engine._model_lock.locked()
        def segments():
            assert engine._model_lock.locked()
            yield segment
        return segments(), SimpleNamespace(language="hi", language_probability=.98)
    model.transcribe.side_effect = transcribe
    monkeypatch.setattr(engine, "_get_model", lambda: model)
    result = engine.transcribe(media, tmp_path / "transcript", language="hi", translate=True)
    transcript = json.loads(Path(result["transcript_path"]).read_text())
    assert result["segments_count"] == 1
    assert transcript["segments"][0]["words"][0]["probability"] == .9
    assert transcript["segments"][0]["tokens"] == [1, 2]
    assert transcript["task"] == "translate" and transcript["language"] == "hi"
    assert "Hello &lt;world&gt; &amp; friends" in Path(result["srt_path"]).read_text()
    assert Path(result["vtt_path"]).read_text().startswith("WEBVTT\n")
    options = model.transcribe.call_args.kwargs
    assert options == {"language": "hi", "task": "translate", "word_timestamps": True,
                       "beam_size": 5, "vad_filter": True}


def test_empty_transcript_is_exportable(media, tmp_path, monkeypatch):
    engine = MediaEngine()
    monkeypatch.setattr(engine, "_infer", lambda *args: ([], {"language": "en", "language_probability": .5}))
    result = engine.transcribe(media, tmp_path)
    assert json.loads(Path(result["transcript_path"]).read_text())["segments"] == []
    assert Path(result["srt_path"]).read_text().strip() == ""
    assert Path(result["vtt_path"]).read_text().strip() == "WEBVTT"


def test_transcription_timeout_retains_model_lock_until_worker_finishes(tmp_path, monkeypatch):
    engine = MediaEngine(timeout_seconds=.03)
    release = threading.Event()
    entered = threading.Event()
    def transcribe(*args, **kwargs):
        entered.set()
        release.wait(2)
        return iter(()), SimpleNamespace(language="en", language_probability=1)
    monkeypatch.setattr(engine, "_get_model", lambda: SimpleNamespace(transcribe=transcribe))
    try:
        with pytest.raises(RuntimeError, match="timeout"):
            engine._infer(tmp_path / "audio.wav", None, False, True)
        assert entered.is_set()
        assert engine._model_lock.locked()
    finally:
        release.set()
    assert engine._model_lock.acquire(timeout=2)
    engine._model_lock.release()


def test_subprocess_timeout_is_normalized(monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 1)
    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(RuntimeError, match="processing timeout"):
        MediaEngine()._run(["ffprobe", "example"])
