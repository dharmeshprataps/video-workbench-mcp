"""Service contracts that do not need FFmpeg binaries or Whisper downloads."""

import asyncio
import base64
import json
from pathlib import Path
import socket
from threading import Event, get_ident
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from mcp.shared.memory import create_connected_server_and_client_session
import pytest

from video_workbench.config import Settings
from video_workbench.jobs import Jobs
from video_workbench.server import ChatGPTFile, Workbench, create_app, create_server
from video_workbench.store import Store


def wait_for_job(jobs: Jobs, job_id: str, timeout: float = 3) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        record = jobs.get(job_id)
        if record["status"] in {"completed", "failed"}:
            return record
        time.sleep(0.01)
    pytest.fail(f"Job {job_id} did not finish within {timeout} seconds")


def tool_payload(result) -> dict:
    if result.structuredContent is not None:
        return result.structuredContent
    return json.loads(next(item.text for item in result.content if item.type == "text"))


@pytest.mark.parametrize("source_kind", ["parent", "absolute", "symlink", "directory_symlink"])
def test_inbox_rejects_paths_outside_managed_directory(tmp_path: Path, source_kind: str):
    store = Store(tmp_path / "data", max_bytes=1024)
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"private media")
    if source_kind == "parent":
        relative_path = "../../outside.mp4"
    elif source_kind == "absolute":
        relative_path = str(outside)
    elif source_kind == "symlink":
        (store.root / "inbox" / "linked.mp4").symlink_to(outside)
        relative_path = "linked.mp4"
    else:
        (store.root / "inbox" / "linked").symlink_to(tmp_path, target_is_directory=True)
        relative_path = "linked/outside.mp4"

    with pytest.raises(ValueError, match="inside the configured inbox"):
        store.inbox_path(relative_path)


def test_inbox_accepts_nested_media_and_enforces_extension_and_size(tmp_path: Path):
    store = Store(tmp_path / "data", max_bytes=4)
    directory = store.root / "inbox" / "nested"
    directory.mkdir()
    media = directory / "video.MP4"
    media.write_bytes(b"1234")
    assert store.inbox_path("nested/video.MP4") == media.resolve()

    oversized = directory / "large.mp4"
    oversized.write_bytes(b"12345")
    with pytest.raises(ValueError, match="upload limit"):
        store.inbox_path("nested/large.mp4")
    unsupported = directory / "script.py"
    unsupported.write_bytes(b"1234")
    with pytest.raises(ValueError, match="Unsupported media extension"):
        store.inbox_path("nested/script.py")


def test_asset_copy_remains_available_after_source_changes(tmp_path: Path):
    store = Store(tmp_path / "data", max_bytes=1024)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"original")
    asset = store.add(source, name="../../My video.mp4", metadata={"duration": 1.5})
    source.write_bytes(b"changed")

    assert asset["name"] == "My_video.mp4"
    assert asset["size_bytes"] == 8
    assert asset["metadata"] == {"duration": 1.5}
    assert store.record(asset["asset_id"]) == asset
    assert store.path(asset["asset_id"]).read_bytes() == b"original"


def test_asset_metadata_filename_does_not_replace_payload(tmp_path: Path):
    store = Store(tmp_path / "data", max_bytes=1024)
    source = tmp_path / "record.json"
    source.write_bytes(b"transcript payload")
    asset = store.add(source, kind="text")
    assert asset["name"] != "record.json"
    assert store.path(asset["asset_id"]).read_bytes() == b"transcript payload"
    assert store.record(asset["asset_id"])["size_bytes"] == len(b"transcript payload")


@pytest.mark.parametrize("escape_kind", ["record_name", "file_symlink", "directory_symlink"])
def test_asset_resolution_rejects_escape_from_assets(tmp_path: Path, escape_kind: str):
    store = Store(tmp_path / "data", max_bytes=1024)
    outside = tmp_path / "private.mp4"
    outside.write_bytes(b"private")
    asset = store.add(outside)
    asset_dir = store.root / "assets" / asset["asset_id"]
    record_path = asset_dir / "record.json"
    if escape_kind == "record_name":
        asset["name"] = str(outside)
        record_path.write_text(json.dumps(asset))
    elif escape_kind == "file_symlink":
        (asset_dir / asset["name"]).unlink()
        (asset_dir / asset["name"]).symlink_to(outside)
    else:
        relocated = tmp_path / "relocated-asset"
        asset_dir.rename(relocated)
        asset_dir.symlink_to(relocated, target_is_directory=True)

    with pytest.raises(ValueError):
        store.path(asset["asset_id"])


@pytest.mark.parametrize("asset_id", ["../outside", "a" * 31, "g" * 32, "A" * 32])
def test_invalid_asset_ids_never_select_paths(tmp_path: Path, asset_id: str):
    store = Store(tmp_path / "data", max_bytes=1024)
    with pytest.raises(ValueError, match="Invalid asset ID"):
        store.path(asset_id)


def test_jobs_execute_in_background_and_persist_completed_result(tmp_path: Path):
    jobs = Jobs(tmp_path / "jobs", workers=1, capacity=1)
    entered, release = Event(), Event()
    caller_thread = get_ident()

    def operation():
        assert get_ident() != caller_thread
        entered.set()
        assert release.wait(3)
        return {"asset_id": "a" * 32, "segments": [1, 2]}

    try:
        submitted = jobs.submit("transcribe", operation)
        assert submitted["status"] == "queued"
        assert entered.wait(3)
        assert jobs.get(submitted["job_id"])["status"] == "running"
        release.set()
        completed = wait_for_job(jobs, submitted["job_id"])
        assert completed["status"] == "completed"
        assert completed["result"] == {"asset_id": "a" * 32, "segments": [1, 2]}
        assert completed["operation"] == "transcribe"
        assert completed["created_at"] <= completed["finished_at"]
        assert json.loads((jobs.directory / f"{submitted['job_id']}.json").read_text()) == completed
    finally:
        release.set()
        jobs.close()


def test_failed_jobs_expose_bounded_error_and_release_capacity(tmp_path: Path):
    jobs = Jobs(tmp_path / "jobs", workers=1, capacity=1)

    def fail():
        raise RuntimeError("decoder failed " + "x" * 3000)

    try:
        failed = wait_for_job(jobs, jobs.submit("edit", fail)["job_id"])
        assert failed["status"] == "failed"
        assert failed["error"].startswith("decoder failed ")
        assert len(failed["error"]) <= 2000
        assert failed["finished_at"]
        recovered = wait_for_job(jobs, jobs.submit("inspect", lambda: {"ok": True})["job_id"])
        assert recovered["status"] == "completed"
    finally:
        jobs.close()


def test_full_job_queue_rejects_new_work_without_creating_record(tmp_path: Path):
    jobs = Jobs(tmp_path / "jobs", workers=1, capacity=1)
    release = Event()
    try:
        submitted = jobs.submit("blocked", lambda: release.wait(3))
        with pytest.raises(ValueError, match="queue is full"):
            jobs.submit("excess", lambda: None)
        assert len(list(jobs.directory.glob("*.json"))) == 1
        release.set()
        assert wait_for_job(jobs, submitted["job_id"])["status"] == "completed"
    finally:
        release.set()
        jobs.close()


def test_closed_job_service_does_not_create_queued_record(tmp_path: Path):
    jobs = Jobs(tmp_path / "jobs")
    jobs.close()
    with pytest.raises(ValueError, match="closed"):
        jobs.submit("edit", lambda: {})
    assert not list(jobs.directory.glob("*.json"))


@pytest.mark.parametrize("result", [Path("unserializable"), float("nan")])
def test_unserializable_job_result_fails_and_releases_capacity(tmp_path: Path, result):
    jobs = Jobs(tmp_path / "jobs", workers=1, capacity=1)
    try:
        failed = wait_for_job(jobs, jobs.submit("invalid-result", lambda: result)["job_id"])
        assert failed["status"] == "failed"
        assert "result" not in failed
        recovered = wait_for_job(jobs, jobs.submit("recover", lambda: {"ok": True})["job_id"])
        assert recovered["status"] == "completed"
    finally:
        jobs.close()


def test_restart_marks_unfinished_jobs_failed_and_preserves_completed_jobs(tmp_path: Path):
    directory = tmp_path / "jobs"
    directory.mkdir()
    originals = []
    for status in ("queued", "running", "completed", "failed"):
        record = {"job_id": uuid4().hex, "operation": "edit", "status": status}
        if status == "completed":
            record["result"] = {"asset_id": "a" * 32}
        if status == "failed":
            record["error"] = "existing failure"
        (directory / f"{record['job_id']}.json").write_text(json.dumps(record))
        originals.append(record)

    jobs = Jobs(directory)
    try:
        for original in originals:
            recovered = jobs.get(original["job_id"])
            if original["status"] in {"queued", "running"}:
                assert recovered["status"] == "failed"
                assert "restarted" in recovered["error"]
            else:
                assert recovered == original
        with pytest.raises(ValueError, match="Invalid job ID"):
            jobs.get("../outside")
        with pytest.raises(ValueError, match="Unknown job ID"):
            jobs.get(uuid4().hex)
    finally:
        jobs.close()


def test_mcp_tools_list_exposes_attachment_schema_and_annotations(tmp_path: Path):
    server = create_server(Settings(data_dir=tmp_path / "data"))

    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            attachment_tool = tools["import_uploaded_media"]
            wire = attachment_tool.model_dump(by_alias=True)
            assert wire["_meta"]["openai/fileParams"] == ["file"]
            schema = attachment_tool.inputSchema
            assert schema["required"] == ["file"]
            definition = schema["$defs"]["ChatGPTFile"]
            assert set(definition["required"]) == {"download_url", "file_id"}
            assert {"download_url", "file_id", "file_name", "mime_type"} <= set(definition["properties"])
            assert definition["additionalProperties"] is False
            assert attachment_tool.annotations.openWorldHint is True
            assert tools["inspect_media"].annotations.readOnlyHint is True
            assert tools["trim_video"].annotations.destructiveHint is False
            assert tools["extract_frames"].outputSchema["properties"]["frames"]["type"] == "array"

    try:
        asyncio.run(exercise())
    finally:
        server.workbench.jobs.close()


def test_frame_tool_returns_timestamped_image_content(tmp_path: Path, monkeypatch):
    server = create_server(Settings(data_dir=tmp_path / "data"))
    source = tmp_path / "source.mp4"
    source.write_bytes(b"test source")
    asset = server.workbench.store.add(source)
    image_bytes = b"\xff\xd8test-jpeg-content\xff\xd9"

    def frames(source_path, directory, timestamps, width):
        assert source_path == server.workbench.store.path(asset["asset_id"])
        assert timestamps == [1.25]
        assert width == 320
        path = directory / "frame.jpg"
        path.write_bytes(image_bytes)
        return [{"path": str(path), "timestamp_seconds": 1.25}]

    monkeypatch.setattr(server.workbench.engine, "extract_frames", frames)

    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            result = await client.call_tool("extract_frames", {"asset_id": asset["asset_id"], "timestamps": [1.25], "width": 320})
            assert not result.isError
            assert result.structuredContent["frames"] == [{"timestamp_seconds": 1.25}]
            images = [item for item in result.content if item.type == "image"]
            assert len(images) == 1
            assert images[0].mimeType == "image/jpeg"
            assert base64.b64decode(images[0].data) == image_bytes
            assert any(item.type == "text" and "1.250 seconds" in item.text for item in result.content)

    try:
        asyncio.run(exercise())
        assert not list((server.workbench.store.root / "work").iterdir())
    finally:
        server.workbench.jobs.close()


def test_text_tool_paginates_unicode_and_rejects_invalid_bounds_and_media(tmp_path: Path):
    server = create_server(Settings(data_dir=tmp_path / "data"))
    source = tmp_path / "captions.srt"
    source.write_text("हिंदी captions\nsecond line", encoding="utf-8")
    text_asset = server.workbench.store.add(source, kind="text")
    media_asset = server.workbench.store.add(source, kind="media")

    async def exercise():
        async with create_connected_server_and_client_session(server) as client:
            first = await client.call_tool("read_text_artifact", {"asset_id": text_asset["asset_id"], "max_chars": 5})
            assert not first.isError
            first_page = tool_payload(first)
            assert first_page["text"] == "हिंदी"
            assert first_page["next_offset"] == 5
            second = await client.call_tool("read_text_artifact", {"asset_id": text_asset["asset_id"], "offset": 5})
            assert not second.isError
            second_page = tool_payload(second)
            assert first_page["text"] + second_page["text"] == source.read_text()
            assert second_page["next_offset"] is None
            for arguments in ({"offset": -1}, {"offset": 10_000_001}, {"max_chars": 0}, {"max_chars": 24_001}):
                result = await client.call_tool("read_text_artifact", {"asset_id": text_asset["asset_id"], **arguments})
                assert result.isError
            result = await client.call_tool("read_text_artifact", {"asset_id": media_asset["asset_id"]})
            assert result.isError

    try:
        asyncio.run(exercise())
    finally:
        server.workbench.jobs.close()


def test_http_requires_bearer_and_signed_downloads_expire(tmp_path: Path, monkeypatch):
    app = create_app(Settings(data_dir=tmp_path / "data", token="secret-token", public_url="https://video.example.com"))
    source = tmp_path / "captions.srt"
    source.write_bytes(b"caption bytes")
    asset = app.workbench.store.add(source, kind="text")
    signed = app.workbench.describe(asset)
    target = urlsplit(signed["download_url"])
    signed_path = target.path + "?" + target.query

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://video.example.com") as client:
            for route in ("/health", "/mcp", "/artifacts", "/artifactspoof/test"):
                assert (await client.get(route)).status_code == 401
                assert (await client.get(route, headers={"Authorization": "Bearer wrong"})).status_code == 401
            health = await client.get("/health", headers={"Authorization": "Bearer secret-token"})
            assert health.status_code == 200
            assert health.json()["status"] == "ok"
            assert (await client.get("/health", headers={"Authorization": "bearer secret-token"})).status_code == 401
            assert (await client.get(f"/artifacts/{asset['asset_id']}")).status_code == 403
            download = await client.get(signed_path)
            assert download.status_code == 200
            assert download.content == b"caption bytes"
            assert download.headers["cache-control"] == "private, no-store"
            assert download.headers["x-content-type-options"] == "nosniff"
            assert (await client.get(signed_path.replace("signature=", "signature=bad"))).status_code == 403
            monkeypatch.setattr("video_workbench.server.time.time", lambda: signed["download_expires_at"] + 1)
            assert (await client.get(signed_path)).status_code == 403

    try:
        asyncio.run(exercise())
    finally:
        app.workbench.jobs.close()


def public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


@pytest.mark.parametrize("url", [
    "http://uploads.example.com/video.mp4",
    "https://uploads.example.com:8443/video.mp4",
    "https://user:pass@uploads.example.com/video.mp4",
    "https://uploads.example.com.evil.test/video.mp4",
    "https://127.0.0.1/video.mp4",
])
def test_attachment_download_rejects_unsafe_urls(tmp_path: Path, monkeypatch, url: str):
    service = Workbench(Settings(data_dir=tmp_path / "data", allowed_download_hosts=("uploads.example.com",)))
    monkeypatch.setattr("video_workbench.server.socket.getaddrinfo", public_dns)
    try:
        with pytest.raises(ValueError):
            service.validate_download_url(url)
    finally:
        service.jobs.close()


def test_attachment_download_rejects_private_dns_and_revalidates_redirects(tmp_path: Path, monkeypatch):
    service = Workbench(Settings(data_dir=tmp_path / "data", allowed_download_hosts=("uploads.example.com",)))
    monkeypatch.setattr("video_workbench.server.socket.getaddrinfo", lambda *args, **kwargs: [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))
    ])
    try:
        with pytest.raises(ValueError, match="public IP"):
            service.validate_download_url("https://uploads.example.com/video.mp4")
        monkeypatch.setattr("video_workbench.server.socket.getaddrinfo", public_dns)
        real_client = httpx.Client
        requests = []

        def route(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"location": "https://private.example.test/video.mp4"})

        monkeypatch.setattr("video_workbench.server.httpx.Client", lambda **kwargs: real_client(transport=httpx.MockTransport(route), **kwargs))
        with pytest.raises(ValueError, match="host is not allowed"):
            service.download(ChatGPTFile(download_url="https://uploads.example.com/video.mp4", file_id="file-1", file_name="video.mp4"))
        assert requests == ["https://uploads.example.com/video.mp4"]
        assert not list((service.store.root / "work").iterdir())
    finally:
        service.jobs.close()


def test_attachment_download_stream_limit_cleans_partial_file(tmp_path: Path, monkeypatch):
    service = Workbench(Settings(data_dir=tmp_path / "data", max_file_bytes=4, allowed_download_hosts=("uploads.example.com",)))
    monkeypatch.setattr("video_workbench.server.socket.getaddrinfo", public_dns)
    real_client = httpx.Client
    monkeypatch.setattr("video_workbench.server.httpx.Client", lambda **kwargs: real_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"12345")), **kwargs))
    try:
        with pytest.raises(ValueError, match="size limit"):
            service.download(ChatGPTFile(download_url="https://uploads.example.com/video.mp4", file_id="file-1", file_name="video.mp4"))
        assert not list((service.store.root / "work").iterdir())
        assert not list((service.store.root / "assets").iterdir())
    finally:
        service.jobs.close()
