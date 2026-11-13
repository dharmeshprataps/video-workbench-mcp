# Video Workbench

A single-user MCP server that gives ChatGPT focused FFmpeg editing tools, local Whisper transcription through `faster-whisper`, and timestamped frames for visual analysis. Media processing runs on the server's computer. The source and plugin package do not by themselves install or connect a plugin in ChatGPT.

## Run locally

Use Python 3.11–3.13; Python 3.12 is a suitable default. FFmpeg and `ffprobe` must be on `PATH` with the `libx264` encoder available. FFmpeg is already present on the development Mac; on another Mac install it with `brew install ffmpeg` if needed.

From this directory:

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
video-workbench --transport http
```

The development environment is already installed in `.venv` on this Mac. `bash scripts/start-local.sh` starts the HTTP server and loads an optional `.env` file. `requirements.lock` records the exact tested Python 3.12 dependencies for reproducible installation.

The server listens on `http://127.0.0.1:8000`, with MCP at `/mcp` and a basic HTTP health route at `/health`. Start it from this directory to use `./data`, or set `VIDEO_DATA_DIR` to an absolute path. First transcription downloads model weights into `data/models`; subsequent runs reuse them. Local Whisper requires no OpenAI transcription API key.

Place local source files in `data/inbox`, for example `data/inbox/interview.mp4`. Ask the plugin to import `interview.mp4`; paths are relative to this inbox. Supported inputs include MP4, MOV, MKV, WebM, M4V, AVI, MP3, WAV, M4A, OGG, FLAC, and AAC, subject to the installed FFmpeg decoders.

## Tools

| Tool | Purpose |
| --- | --- |
| `health` | Report FFmpeg availability, Whisper settings, and limits. |
| `import_local_media` | Import a file from the configured inbox. |
| `import_uploaded_media` | Import a ChatGPT attachment through its signed download URL. |
| `inspect_media` | Inspect duration, dimensions, codecs, audio, and subtitle streams. |
| `trim_video` | Produce an accurately re-encoded MP4 clip between timestamps. |
| `transform_video` | Resize, mute, or change playback speed from 0.25× to 4×. |
| `extract_audio` | Export mono, 16 kHz WAV audio. |
| `extract_embedded_captions` | Export an existing text subtitle track as SRT. |
| `transcribe_media` | Generate timestamped JSON, SRT, and VTT; optionally translate speech to English. |
| `extract_frames` | Return 1–8 timestamped JPEG images for ChatGPT to inspect. |
| `get_job` | Read job status and completed results. |
| `get_artifact` | Get artifact metadata and a fresh signed download link. |
| `read_text_artifact` | Read transcript or subtitle text in pages. |

Imports, edits, caption extraction, and transcription return `job_id`. Wait at least three seconds between `get_job` calls, then use the returned `asset_id` or artifact IDs. Sources are copied into managed storage; edits create new outputs. Frame extraction returns actual image content as well as timestamps, allowing ChatGPT to reason about visible details.

## Connect ChatGPT through Secure MCP Tunnel

This connects a private local MCP server without a public listener. You need permission to add custom MCP servers in ChatGPT, a provisioned tunnel associated with the target ChatGPT workspace, and a runtime API key with Tunnels Read + Use. Creating a tunnel additionally requires Read + Manage. Account and workspace availability must be checked during setup.

1. Install the official macOS client and check its current guidance:

   ```sh
   brew install openai/tools/tunnel-client
   tunnel-client --version
   tunnel-client help quickstart
   ```

   On this Mac, Homebrew was blocked by outdated Command Line Tools. OpenAI's official version 0.0.20 release was instead extracted into `.tools/` after checking its SHA-256 against the official Homebrew formula. Use `.tools/tunnel-client` here when the command is not on `PATH`. These binaries are excluded from the portable archive.

2. Create or select a tunnel in [Platform tunnel settings](https://platform.openai.com/settings/organization/tunnels). Associate it with the intended ChatGPT workspace. Supply your runtime key as `CONTROL_PLANE_API_KEY` in the tunnel process environment using a secret manager or hidden shell input. Keep the key out of commands, this repository, and chat; do not use an admin API key for the runtime.

3. Keep the HTTP server above running. In a second terminal, replace `YOUR_VERIFIED_TUNNEL_ID` with the real ID:

   ```sh
   tunnel-client init \
     --sample sample_mcp_remote_no_auth \
     --profile video-workbench \
     --tunnel-id YOUR_VERIFIED_TUNNEL_ID \
     --mcp-server-url http://127.0.0.1:8000/mcp
   tunnel-client doctor --profile video-workbench --explain
   tunnel-client run --profile video-workbench
   ```

4. In [ChatGPT Plugins](https://chatgpt.com/plugins), select **+ → Add custom MCP server**. Choose **Tunnel**, select the same tunnel, and choose **No authentication** for the default loopback-only server. Review the connection warning, create the plugin, and install it.
5. Start a new conversation, select Video Workbench with `@`, and call `health`. Then import a short video and complete a representative operation. Setup is complete only after a tool call succeeds in ChatGPT. Keep both the server and tunnel runtime running. Refresh the connection after tool metadata changes.

For interactive setup on this Mac, `bash scripts/connect-tunnel.sh YOUR_VERIFIED_TUNNEL_ID` runs the profile initialization, checks, and foreground client. It silently prompts for the runtime key when the environment has no key. It does not save the key. The media HTTP server must already be running. The helper creates a fresh profile in the ignored `.tunnel/` directory. Stop an existing tunnel process before starting another one for the same tunnel.

For uploaded media, attach the video or audio to the ChatGPT conversation and request an import. The server declares ChatGPT's `openai/fileParams` metadata with the supported file schema, so the host supplies `download_url` and `file_id`; you do not paste file IDs or temporary URLs manually. Reattach a file if its signed URL expires. The host may impose its own upload limits.

The default private setup leaves `VIDEO_API_TOKEN` unset. If you enable that token, configure the tunnel's static MCP headers to send the complete `Authorization: Bearer …` value through an environment or file reference, and disable OAuth discovery for this static-credential server. The token is separate from the tunnel runtime key. See the [tunnel client configuration reference](https://github.com/openai/tunnel-client/blob/master/docs/configuration.md#static-mcp-headers-optional).

## Downloads and hosting

By default, artifact links point to `http://127.0.0.1:8000` and work only in a browser on the server's computer while its HTTP server is running. Links expire after one hour; `get_artifact` issues a fresh link. With stdio transport alone there is no HTTP artifact route.

Secure MCP Tunnel carries MCP requests; it does **not** expose local `/artifacts/…` GET routes to a remote browser. Transcripts remain readable through `read_text_artifact`, and sampled frames travel as MCP image content. Remote video downloads require an HTTPS reverse proxy or other deployment that exposes the artifact route.

For that deployment, set `VIDEO_PUBLIC_URL` to the actual external HTTPS origin, supply a strong `VIDEO_API_TOKEN` securely, and run `video-workbench --transport http --host 0.0.0.0` behind TLS. Route `/mcp` and `/artifacts/…` to the server. MCP and health requests require `Authorization: Bearer <token>`; artifacts use their expiring signed links. `VIDEO_PUBLIC_URL` changes generated links and accepted hostnames; it does not provision DNS, TLS, hosting, or authentication in ChatGPT.

The implemented API-key authentication works with clients or trusted proxies that send bearer headers. ChatGPT's custom MCP form supports OAuth or no authentication, so a direct public ChatGPT connection needs an OAuth integration or suitable authenticated proxy beyond this server. This is a single-user server with no account isolation, per-user authorization, or public multi-tenant service.

## Configuration

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `VIDEO_DATA_DIR` | `data` | Inbox, managed assets, job records, temporary work, and model cache. |
| `VIDEO_API_TOKEN` | Unset | Optional bearer token; required by the CLI for a non-loopback listener. |
| `VIDEO_PUBLIC_URL` | Unset | External HTTPS origin for downloadable artifacts. |
| `VIDEO_DOWNLOAD_HOSTS` | `files.oaiusercontent.com,.oaiusercontent.com,files.openai.com` | Comma-separated attachment host allowlist. A leading dot permits subdomains. |
| `VIDEO_MAX_FILE_BYTES` | `1073741824` | Maximum input/artifact size: 1 GiB. |
| `VIDEO_MAX_DURATION_SECONDS` | `7200` | Maximum imported media duration: two hours. |
| `WHISPER_MODEL` | `base` | Faster Whisper model name or compatible local model path. |
| `WHISPER_DEVICE` | `cpu` | Inference device supported by the installed CTranslate2 runtime. |
| `WHISPER_COMPUTE_TYPE` | `int8` | Inference compute type. |

Change the download allowlist only for a known attachment storage provider. Downloads require HTTPS and public IP addresses, and redirect destinations are checked too. Inputs are limited to the inbox or imported attachments; tools do not accept arbitrary machine paths, shell commands, or FFmpeg argument strings.

## Example requests

- “Import the attached interview, transcribe it in Hindi, and give me SRT and VTT captions.”
- “Inspect `interview.mp4` from the inbox. If it has a text subtitle track, extract that track.”
- “Create an MP4 clip from 12.5 to 28 seconds, then resize it to 720 pixels wide while preserving its aspect ratio.”
- “Show frames at 0, 10, 20, and 30 seconds, then describe the visible changes with timestamps.”
- “Transcribe the attached recording and translate the speech into English. Find the timestamp where delivery dates are discussed.”

## Limits and development

ChatGPT analyzes the sampled frames; this server has no built-in visual model. Sampling does not establish what happens between frames. OCR, burned-in caption reading, speaker diarization, timeline composition, and burning captions into video are not implemented. Transcription accuracy and timestamps depend on the recording and model.

Long operations use a bounded background queue rather than keeping an MCP call open. Job records and source/output assets persist in `VIDEO_DATA_DIR`; incomplete jobs are marked failed after a restart and must be submitted again. There is no automatic storage retention policy. Native Whisper inference that exceeds its processing deadline may finish in a daemon thread after the job reports a timeout.

Run local checks with `python -m pytest`. To build the local stdio plugin archive, run `python scripts/package_plugin.py`; inspect its printed output path. That archive packages the local runtime and workflow for a compatible desktop host. Uploading it does not deploy the process or make it reachable from ChatGPT web. Whisper model weights and runtime dependencies are installed separately.

Validation on this Mac: 56 automated tests passed. A real HTTP MCP smoke run completed media import, MP4 trimming, resizing, muting, speed changes, WAV extraction, inline JPEG frames, and signed downloads. Repeat it against the default local server with `python scripts/smoke_mcp.py`; it writes synthetic media and a report under `data/`.

Live Whisper recognition has not yet been verified: the model-weight download hit a DNS error, and the requested download retry was not completed. Whisper integration, word-timestamp serialization, caption formatting, and timeout handling were exercised with a test double. A working model download or a configured local model is required for the first live transcription.

Official integration references: [ChatGPT connection and testing](https://developers.openai.com/plugins/deploy/connect-chatgpt), [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels), [ChatGPT file parameters](https://developers.openai.com/plugins/reference#file-apis), and [MCP authentication](https://developers.openai.com/plugins/build/auth).
