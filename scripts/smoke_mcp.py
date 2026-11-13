"""Exercise a running local HTTP MCP server with real FFmpeg media.

Run from the project directory after starting the server with default data path.
"""
import argparse
import asyncio
import base64
import json
from pathlib import Path
import subprocess
import time

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def smoke(url: str):
    source = Path("data/inbox/smoke.mp4")
    source.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=10", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=16000",
                    "-t", "3.2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(source)], check=True)
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert len(tools.tools) == 13

            async def call(name, **arguments):
                result = await session.call_tool(name, arguments)
                if result.isError:
                    raise RuntimeError(str(result.content))
                if result.structuredContent is not None:
                    return result.structuredContent
                return json.loads(next(item.text for item in result.content if item.type == "text"))

            async def job(name, **arguments):
                queued = await call(name, **arguments)
                deadline = time.monotonic() + 60
                while time.monotonic() < deadline:
                    await asyncio.sleep(3)
                    state = await call("get_job", job_id=queued["job_id"])
                    if state["status"] == "failed":
                        raise RuntimeError(state["error"])
                    if state["status"] == "completed":
                        return state["result"]
                raise RuntimeError("Smoke job exceeded 60 seconds")

            health = await call("health")
            assert health["ffmpeg"] and health["ffprobe"]
            imported = await job("import_local_media", relative_path="smoke.mp4")
            asset_id = imported["asset_id"]
            media = await call("inspect_media", asset_id=asset_id)
            assert media["has_video"] and media["has_audio"]
            clip = await job("trim_video", asset_id=asset_id, start_seconds=.5, end_seconds=2.5)
            clip_media = await call("inspect_media", asset_id=clip["artifact"]["asset_id"])
            assert 1.8 <= clip_media["duration_seconds"] <= 2.2
            transformed = await job("transform_video", asset_id=asset_id, width=160, mute=True, speed=2)
            output = await call("inspect_media", asset_id=transformed["artifact"]["asset_id"])
            assert not output["has_audio"]
            assert next(item for item in output["streams"] if item["codec_type"] == "video")["width"] == 160
            audio = await job("extract_audio", asset_id=asset_id)
            assert audio["artifact"]["name"].endswith(".wav")
            frames = await session.call_tool("extract_frames", {"asset_id": asset_id, "timestamps": [0, 1], "width": 320})
            assert not frames.isError
            images = [item for item in frames.content if item.type == "image"]
            assert len(images) == 2 and all(base64.b64decode(item.data).startswith(b"\xff\xd8") for item in images)
            fresh = await call("get_artifact", asset_id=clip["artifact"]["asset_id"])
            async with httpx.AsyncClient(trust_env=False) as client:
                response = await client.get(fresh["download_url"])
                response.raise_for_status()
                assert len(response.content) == fresh["size_bytes"]
            report = {"mcp_tool_count": len(tools.tools), "import": "passed", "trim": "passed", "resize_mute_speed": "passed",
                      "audio": "passed", "inline_frames": len(images), "signed_download": "passed", "clip_asset_id": clip["artifact"]["asset_id"]}
            target = Path("data/smoke/http-result.json")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(report, indent=2) + "\n")
            print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000/mcp")
    asyncio.run(smoke(parser.parse_args().url))
