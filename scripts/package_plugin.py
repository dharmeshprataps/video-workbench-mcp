"""Build a private source plugin archive, excluding media, weights and secrets.

Default output uses stdio and needs dependency installation on the desktop host.
--server-url builds a remote connection package only for a real deployed endpoint.
"""
import argparse
import json
from pathlib import Path
from urllib.parse import urlparse
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server-url", help="Verified HTTPS MCP endpoint, for example your actual deployment's /mcp URL")
    parser.add_argument("--auth", choices=["none", "api_key"], default="api_key")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    manifest = json.loads((root / "plugin.json").read_text())
    if len(manifest["extensions"]["com.openai"]["interface"]["shortDescription"]) > 30:
        raise ValueError("Plugin subtitle exceeds 30 characters")
    mcp = json.loads((root / "mcp.json").read_text())
    if args.server_url:
        parsed = urlparse(args.server_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.fragment:
            parser.error("Provide the actual HTTPS MCP endpoint without credentials or fragment")
        auth = {"type": args.auth}
        if args.auth == "api_key":
            auth["headerScheme"] = "bearer"
        mcp["mcpServers"]["video-workbench"] = {
            "type": "streamable-http", "url": args.server_url,
            "extensions": {"com.openai": {"auth": auth}},
        }
    target = root / "dist" / ("video-workbench-remote.zip" if args.server_url else "video-workbench-local.zip")
    target.parent.mkdir(exist_ok=True)
    files = ["plugin.json", "mcp.json", "pyproject.toml", "requirements.lock", "README.md", ".env.example", "Dockerfile", ".dockerignore"]
    for folder in ["assets", "skills", "src", "scripts", "tests"]:
        files.extend(str(path.relative_to(root)) for path in (root / folder).rglob("*")
                     if path.is_file() and "__pycache__" not in path.parts
                     and not any(part.endswith(".egg-info") for part in path.parts) and not path.is_symlink())
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for relative in sorted(files):
            data = json.dumps(mcp, indent=2) + "\n" if relative == "mcp.json" else (root / relative).read_bytes()
            archive.writestr("video-workbench/" + relative, data)
    with zipfile.ZipFile(target) as archive:
        assert archive.testzip() is None
        names = archive.namelist()
        assert all(name.startswith("video-workbench/") for name in names)
        json.loads(archive.read("video-workbench/plugin.json"))
        json.loads(archive.read("video-workbench/mcp.json"))
        assert "video-workbench/skills/video-editing/SKILL.md" in names
        assert not any("/.venv/" in name or "/data/" in name or name.endswith("/.env") for name in names)
    print(f"Created and inspected {target} ({len(names)} files)")
    if not args.server_url:
        print("Desktop source package: install dependencies in its .venv before using stdio. See README for ChatGPT web connection.")


if __name__ == "__main__":
    main()
