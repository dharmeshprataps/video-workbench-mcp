"""Small, typed media operations. No caller-supplied commands or filter graphs.

FFmpeg only opens regular local media using a demuxer allowlist. Whisper receives
a WAV decoded by the same restricted path, never the original untrusted input.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, is_dataclass
import html
import json
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
from typing import Any, Iterator


# Deliberately excludes concat, hls, dash, image2, subfile and script demuxers.
_FORMATS = "mov,matroska,webm,avi,mpeg,mpegts,ogg,wav,mp3,flac,aac,aiff,asf,flv,amr,ac3,eac3"
_INPUT_OPTIONS = ["-protocol_whitelist", "file", "-format_whitelist", _FORMATS,
                  "-max_streams", "64"]
_TEXT_SUBTITLES = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "microdvd"}


def _number(value: Any, name: str, minimum: float = 0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result) or result < minimum:
        raise ValueError(f"{name} must be finite and at least {minimum:g}")
    return result


def _dimension(value: int | None, name: str) -> int | None:
    if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                              or value < 2 or value > 7680 or value % 2):
        raise ValueError(f"{name} must be an even integer from 2 to 7680")
    return value


def _timestamp(seconds: float, vtt: bool = False) -> str:
    """Round once to milliseconds so carries never produce an invalid :60."""
    milliseconds = int(math.floor(_number(seconds, "timestamp") * 1000 + 0.5))
    total_seconds, milliseconds = divmod(milliseconds, 1000)
    minutes, seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    separator = "." if vtt else ","
    return f"{hours:02}:{minutes:02}:{seconds:02}{separator}{milliseconds:03}"


def _subtitle_text(text: str) -> str:
    # Transcript text is data: don't accidentally create cue markup or blocks.
    text = str(text).replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return html.escape(" ".join(text.split()), quote=False)


def _subtitles(segments: list[dict], vtt: bool = False) -> str:
    cues = []
    for index, segment in enumerate(segments, 1):
        start = _number(segment["start"], "segment start")
        end = _number(segment["end"], "segment end")
        if end < start:
            raise ValueError("Segment end must follow its start")
        # A one-millisecond cue remains valid after timestamp rounding.
        end = max(end, start + .001)
        cues.append(f"{index}\n{_timestamp(start, vtt)} --> {_timestamp(end, vtt)}\n"
                    f"{_subtitle_text(segment['text'])}\n")
    return ("WEBVTT\n\n" if vtt else "") + "\n".join(cues)


def _plain_record(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _plain_record(asdict(value))
    if hasattr(value, "_asdict"):
        return _plain_record(value._asdict())
    if isinstance(value, dict):
        return {str(k): _plain_record(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_record(v) for v in value]
    if hasattr(value, "item"):
        return _plain_record(value.item())
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if hasattr(value, "__dict__"):
        return _plain_record(vars(value))
    raise RuntimeError(f"Unsupported transcription data: {type(value).__name__}")


class MediaEngine:
    def __init__(self, model_name: str = "base", device: str = "cpu", compute_type: str = "int8",
                 model_cache: Path | None = None, timeout_seconds: float = 900):
        self.model_name = str(model_name)
        self.device = device
        self.compute_type = compute_type
        self.model_cache = Path(model_cache).resolve() if model_cache else None
        self.timeout_seconds = _number(timeout_seconds, "timeout_seconds", .001)
        self._model: Any = None
        self._model_lock = threading.Lock()

    @staticmethod
    def _source(source: Path) -> Path:
        try:
            source = Path(source).resolve(strict=True)
        except OSError as exc:
            raise ValueError("Source file does not exist") from exc
        if not source.is_file():
            raise ValueError("Source must be a regular local file")
        return source

    @staticmethod
    def _destination(destination: Path, source: Path | None = None) -> Path:
        destination = Path(destination).resolve()
        if source is not None and destination == source:
            raise ValueError("Output must differ from input")
        if destination.exists():
            raise ValueError("Output already exists")
        destination.parent.mkdir(parents=True, exist_ok=True)
        return destination

    @contextmanager
    def _output(self, destination: Path, source: Path | None = None) -> Iterator[Path]:
        destination = self._destination(destination, source)
        descriptor, name = tempfile.mkstemp(prefix=".media-", suffix=destination.suffix,
                                           dir=destination.parent)
        os.close(descriptor)
        temporary = Path(name)
        try:
            yield temporary
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise RuntimeError("Media operation produced no output")
            # Publish atomically without ever overwriting an existing output.
            try:
                os.link(temporary, destination)
            except FileExistsError as exc:
                raise ValueError("Output already exists") from exc
        finally:
            temporary.unlink(missing_ok=True)

    def _run(self, command: list[str]) -> str:
        # Redirect to disk to bound RAM; only a bounded stderr tail is exposed.
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                completed = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output,
                                           stderr=errors, timeout=self.timeout_seconds,
                                           check=False, shell=False)
            except FileNotFoundError as exc:
                raise RuntimeError(f"{command[0]} is not installed or is not on PATH") from exc
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError(f"{command[0]} exceeded the processing timeout") from exc
            if completed.returncode:
                errors.seek(0, os.SEEK_END)
                errors.seek(max(0, errors.tell() - 4096))
                detail = errors.read(4096).decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"{command[0]} failed: {detail or 'unknown media error'}")
            output.seek(0)
            result = output.read(2 * 1024 * 1024 + 1)
            if len(result) > 2 * 1024 * 1024:
                raise RuntimeError("Media metadata exceeds the supported size")
            return result.decode("utf-8", errors="replace")

    def _ffmpeg(self, source: Path, arguments: list[str], destination: Path,
                *, seek_seconds: float | None = None) -> None:
        seek = ["-ss", f"{seek_seconds:.6f}", "-accurate_seek"] if seek_seconds is not None else []
        self._run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                   *_INPUT_OPTIONS, *seek, "-i", str(source), *arguments, str(destination)])

    def probe(self, source: Path) -> dict:
        source = self._source(source)
        raw = self._run(["ffprobe", "-v", "error", *_INPUT_OPTIONS, "-show_entries",
                         "format=format_name,duration,size,bit_rate:"
                         "stream=index,codec_name,codec_type,width,height,duration,"
                         "sample_rate,channels,avg_frame_rate:stream_tags=language,title",
                         "-of", "json", str(source)])
        try:
            parsed = json.loads(raw)
            streams = parsed.get("streams", [])
            info = parsed.get("format", {})
            durations = [float(item["duration"]) for item in [info, *streams]
                         if item.get("duration") not in (None, "N/A")]
            durations = [item for item in durations if math.isfinite(item) and item >= 0]
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("ffprobe returned invalid media metadata") from exc
        if not any(item.get("codec_type") in {"audio", "video"} for item in streams):
            raise ValueError("Source contains no audio or video stream")
        duration = float(info["duration"]) if info.get("duration") not in (None, "N/A") else None
        if duration is None or not math.isfinite(duration) or duration < 0:
            duration = max(durations) if durations else None
        return {"duration_seconds": duration, "format": info, "streams": streams,
                "has_video": any(s.get("codec_type") == "video" for s in streams),
                "has_audio": any(s.get("codec_type") == "audio" for s in streams)}

    @staticmethod
    def _video_destination(destination: Path) -> None:
        if Path(destination).suffix.lower() not in {".mp4", ".mkv", ".mov"}:
            raise ValueError("Video output must use .mp4, .mkv or .mov")

    @staticmethod
    def _encoding() -> list[str]:
        return ["-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn", "-map_metadata", "-1",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k"]

    def trim(self, source: Path, destination: Path, start_seconds: float, end_seconds: float) -> dict:
        source = self._source(source)
        self._video_destination(destination)
        start = _number(start_seconds, "start_seconds")
        end = _number(end_seconds, "end_seconds")
        if end <= start:
            raise ValueError("end_seconds must be greater than start_seconds")
        metadata = self.probe(source)
        duration = metadata["duration_seconds"]
        if duration is not None and (start >= duration or end > duration + .1):
            raise ValueError("Trim interval exceeds media duration")
        if duration is not None:
            end = min(end, duration)
        with self._output(destination, source) as temporary:
            self._ffmpeg(source, ["-t", f"{end-start:.6f}", *self._encoding(),
                                  "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2"], temporary, seek_seconds=start)
        return {"path": str(Path(destination).resolve()), "start_seconds": start,
                "end_seconds": end, "duration_seconds": end - start}

    def transform(self, source: Path, destination: Path, width: int | None = None,
                  height: int | None = None, mute: bool = False, speed: float = 1.0) -> dict:
        source = self._source(source)
        self._video_destination(destination)
        width, height = _dimension(width, "width"), _dimension(height, "height")
        speed = _number(speed, "speed", .25)
        if speed > 4:
            raise ValueError("speed must be from 0.25 to 4")
        if not isinstance(mute, bool):
            raise ValueError("mute must be true or false")
        metadata = self.probe(source)
        arguments = self._encoding()
        filters = []
        if width is not None or height is not None:
            filters.append(f"scale={width if width is not None else -2}:{height if height is not None else -2}")
        else:
            filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
        if speed != 1:
            filters.append(f"setpts=(PTS-STARTPTS)/{speed:.8f}")
        if metadata["has_video"]:
            arguments += ["-vf", ",".join(filters)]
        if mute:
            arguments += ["-an"]
        elif speed != 1 and metadata["has_audio"]:
            # Chain atempo's well-supported 0.5..2 range for pitch preservation.
            factors, remaining = [], speed
            while remaining > 2:
                factors.append("atempo=2")
                remaining /= 2
            while remaining < .5:
                factors.append("atempo=0.5")
                remaining *= 2
            factors.append(f"atempo={remaining:.8f}")
            arguments += ["-af", ",".join(factors)]
        with self._output(destination, source) as temporary:
            self._ffmpeg(source, arguments, temporary)
        return {"path": str(Path(destination).resolve()), "width": width, "height": height,
                "muted": mute, "speed": speed}

    def extract_audio(self, source: Path, destination: Path) -> dict:
        source = self._source(source)
        if Path(destination).suffix.lower() != ".wav":
            raise ValueError("Audio output must use .wav")
        if not self.probe(source)["has_audio"]:
            raise ValueError("Source contains no audio stream")
        with self._output(destination, source) as temporary:
            self._ffmpeg(source, ["-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", "1",
                                  "-ar", "16000", "-c:a", "pcm_s16le", "-map_metadata", "-1"], temporary)
        return {"path": str(Path(destination).resolve()), "sample_rate": 16000, "channels": 1}

    def extract_frames(self, source: Path, directory: Path, timestamps: list[float], width: int = 960) -> list[dict]:
        source = self._source(source)
        width = _dimension(width, "width")
        if width is None:
            raise ValueError("width is required")
        if not isinstance(timestamps, list) or not 1 <= len(timestamps) <= 32:
            raise ValueError("Provide between 1 and 32 frame timestamps")
        times = [_number(value, "timestamp") for value in timestamps]
        metadata = self.probe(source)
        if not metadata["has_video"]:
            raise ValueError("Source contains no video stream")
        duration = metadata["duration_seconds"]
        if duration is not None and any(value >= duration for value in times):
            raise ValueError("Frame timestamp must be before media duration")
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        results = []
        for index, seconds in enumerate(times):
            destination = directory / f"frame_{index:03d}_{round(seconds*1000):09d}.jpg"
            with self._output(destination, source) as temporary:
                self._ffmpeg(source, ["-map", "0:v:0", "-frames:v", "1",
                                      "-vf", f"scale={width}:-2", "-q:v", "3", "-update", "1"],
                             temporary, seek_seconds=seconds)
            results.append({"timestamp_seconds": seconds, "path": str(destination)})
        return results

    def extract_captions(self, source: Path, destination: Path, stream_index: int | None = None) -> dict:
        source = self._source(source)
        if Path(destination).suffix.lower() != ".srt":
            raise ValueError("Caption output must use .srt")
        subtitles = [item for item in self.probe(source)["streams"] if item.get("codec_type") == "subtitle"]
        if stream_index is not None and (isinstance(stream_index, bool) or not isinstance(stream_index, int)
                                         or stream_index < 0):
            raise ValueError("stream_index must be a non-negative absolute stream index")
        selected = next((s for s in subtitles if s.get("index") == stream_index), None) if stream_index is not None else next((s for s in subtitles if s.get("codec_name") in _TEXT_SUBTITLES), None)
        if selected is None:
            raise ValueError("No matching text subtitle stream; use transcription for spoken captions")
        if selected.get("codec_name") not in _TEXT_SUBTITLES:
            raise ValueError("Image-based subtitles require OCR and cannot be exported as text")
        with self._output(destination, source) as temporary:
            self._ffmpeg(source, ["-map", f"0:{selected['index']}", "-c:s", "srt", "-f", "srt"], temporary)
        return {"path": str(Path(destination).resolve()), "stream_index": selected["index"],
                "language": selected.get("tags", {}).get("language"), "source": "embedded"}

    def _get_model(self) -> Any:
        if self._model is None:
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise RuntimeError("Install the faster-whisper dependency to transcribe audio") from exc
            options = {"device": self.device, "compute_type": self.compute_type}
            if self.model_cache is not None:
                self.model_cache.mkdir(parents=True, exist_ok=True)
                options["download_root"] = str(self.model_cache)
            self._model = WhisperModel(self.model_name, **options)
        return self._model

    def _infer(self, audio: Path, language: str | None, translate: bool, word_timestamps: bool) -> tuple[list[dict], dict]:
        finished, cancelled = threading.Event(), threading.Event()
        outcome: dict[str, Any] = {}
        deadline = time.monotonic() + self.timeout_seconds

        def worker() -> None:
            try:
                with self._model_lock:
                    if cancelled.is_set() or time.monotonic() >= deadline:
                        return
                    model = self._get_model()
                    if cancelled.is_set() or time.monotonic() >= deadline:
                        return
                    segments, info = model.transcribe(
                        str(audio), language=language, task="translate" if translate else "transcribe",
                        word_timestamps=word_timestamps, beam_size=5, vad_filter=True)
                    records = []
                    for segment in segments:
                        if cancelled.is_set() or time.monotonic() >= deadline:
                            return
                        records.append(_plain_record(segment))
                    outcome["value"] = (records, {"language": info.language,
                                                  "language_probability": float(info.language_probability)})
            except Exception as exc:
                outcome["error"] = exc
            finally:
                finished.set()

        threading.Thread(target=worker, name="whisper-inference", daemon=True).start()
        if not finished.wait(self.timeout_seconds) or "value" not in outcome and "error" not in outcome:
            cancelled.set()
            raise RuntimeError("Whisper exceeded the processing timeout; current inference may finish in the background")
        if "error" in outcome:
            error = outcome["error"]
            raise RuntimeError(f"Whisper transcription failed: {str(error)[:1000]}") from error
        return outcome["value"]

    def transcribe(self, source: Path, output_directory: Path, language: str | None = None,
                   translate: bool = False, word_timestamps: bool = True) -> dict:
        source = self._source(source)
        if language is not None and (not isinstance(language, str) or not re.fullmatch(r"[a-z]{2,3}", language)):
            raise ValueError("language must be a two- or three-letter lowercase language code")
        if not isinstance(translate, bool) or not isinstance(word_timestamps, bool):
            raise ValueError("translate and word_timestamps must be true or false")
        directory = Path(output_directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        paths = {"transcript_path": directory / "transcript.json", "srt_path": directory / "transcript.srt",
                 "vtt_path": directory / "transcript.vtt"}
        for path in paths.values():
            self._destination(path, source)
        with tempfile.TemporaryDirectory(prefix="whisper-audio-") as audio_directory:
            audio = Path(audio_directory) / "audio.wav"
            self.extract_audio(source, audio)
            segments, info = self._infer(audio, language, translate, word_timestamps)
        transcript = {**info, "task": "translate" if translate else "transcribe", "model": self.model_name,
                      "text": " ".join(s["text"].strip() for s in segments).strip(), "segments": segments}
        try:
            serialized = json.dumps(transcript, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
            srt, vtt = _subtitles(segments), _subtitles(segments, vtt=True)
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError("Whisper returned invalid timestamped transcript data") from exc
        for key, content in [("transcript_path", serialized), ("srt_path", srt), ("vtt_path", vtt)]:
            # Empty speech produces a valid empty SRT and an empty segment list.
            with self._output(paths[key], source) as temporary:
                temporary.write_text(content or "\n", encoding="utf-8")
        return {**{key: str(path) for key, path in paths.items()}, **info,
                "segments_count": len(segments), "text_preview": transcript["text"][:2000]}
