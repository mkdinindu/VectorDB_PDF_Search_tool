#!/usr/bin/env python3
"""Generate MCP client configuration for DocumentSearcher.

Nothing in this repository hardcodes a machine-specific path. This script
resolves the repository location at runtime and prints (or writes) a config
snippet for the agent you use.

Examples
--------
    python configure_agent.py --list
    python configure_agent.py --agent opencode                 # print config
    python configure_agent.py --agent opencode --install       # write ./opencode.jsonc
    python configure_agent.py --agent opencode --scope global --install
    python configure_agent.py --agent claude --install         # write ./.mcp.json
    python configure_agent.py --agent cursor --install         # write ./.cursor/mcp.json
    python configure_agent.py --agent generic
    python configure_agent.py --agent opencode --pdf-root ~/PDFs --pdf-root ~/Research
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent

AGENTS = {
    "opencode": {
        "label": "OpenCode (V2)",
        "project_file": "opencode.jsonc",
        "global_file": Path.home() / ".config" / "opencode" / "opencode.jsonc",
    },
    "claude": {
        "label": "Claude Code",
        "project_file": ".mcp.json",
        "global_file": Path.home() / ".claude.json",
    },
    "cursor": {
        "label": "Cursor",
        "project_file": ".cursor/mcp.json",
        "global_file": Path.home() / ".cursor" / "mcp.json",
    },
    "generic": {
        "label": "Generic MCP client (stdio)",
        "project_file": None,
        "global_file": None,
    },
}

SERVER_NAME = "documentsearcher"


def strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments outside strings, plus trailing commas."""
    out: list[str] = []
    i, in_string, escaped = 0, False, False
    while i < len(text):
        char = text[i]
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            i += 1
            continue
        if char == '"':
            in_string = True
            out.append(char)
            i += 1
            continue
        if text.startswith("//", i):
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        out.append(char)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def load_config(path: Path) -> tuple[dict, bool]:
    """Return (config, had_comments). Missing/invalid files start empty."""
    if not path.is_file():
        return {}, False
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
        return (data if isinstance(data, dict) else {}), False
    except json.JSONDecodeError:
        data = json.loads(strip_jsonc(text))
        return (data if isinstance(data, dict) else {}), True


def interpreter_path() -> Path:
    return Path(".venv/Scripts/python.exe") if os.name == "nt" else Path(".venv/bin/python")


def project_command() -> list[str]:
    """Relative command, safe to commit in a project config."""
    python = interpreter_path().as_posix()
    if os.name != "nt":
        python = "./" + python
    return [python, "mcp_server.py"]


def absolute_entry() -> list[str]:
    """Absolute command, generated locally for agents without a cwd option."""
    interpreter = ROOT / interpreter_path()
    if not interpreter.is_file():
        interpreter = Path("python" if os.name == "nt" else "python3")
    return [str(interpreter), str(ROOT / "mcp_server.py")]


def build_entry(agent: str, scope: str, environment: dict[str, str]) -> dict:
    if agent == "opencode" and scope == "project":
        entry = {"type": "local", "command": project_command(), "cwd": "."}
    else:
        entry = {"type": "local", "command": absolute_entry()}
        if agent == "opencode":
            entry["cwd"] = str(ROOT)

    if environment:
        entry["environment" if agent == "opencode" else "env"] = environment

    if agent != "opencode":
        # Claude Code / Cursor / generic clients use command + args.
        entry = {
            "command": entry["command"][0],
            "args": entry["command"][1:],
        }
        if environment:
            entry["env"] = environment
    return entry


def build_config(agent: str, scope: str, environment: dict[str, str]) -> dict:
    entry = build_entry(agent, scope, environment)
    if agent == "opencode":
        return {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {"servers": {SERVER_NAME: entry}},
        }
    return {"mcpServers": {SERVER_NAME: entry}}


def merge_config(path: Path, agent: str, scope: str, environment: dict[str, str]) -> dict:
    data, had_comments = load_config(path)
    entry = build_entry(agent, scope, environment)

    if agent == "opencode":
        data.setdefault("$schema", "https://opencode.ai/config.json")
        servers = data.setdefault("mcp", {}).setdefault("servers", {})
        other_mcp_keys = set(data["mcp"]) - {"servers", "timeout"}
        if other_mcp_keys:
            print(
                "warning: existing config uses the legacy OpenCode MCP layout "
                f"({', '.join(sorted(other_mcp_keys))}); keeping it as-is.",
                file=sys.stderr,
            )
        servers[SERVER_NAME] = entry
    else:
        data.setdefault("mcpServers", {})[SERVER_NAME] = entry

    if had_comments:
        print("warning: comments in the existing config were removed on write.", file=sys.stderr)
    return data


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate MCP configuration for DocumentSearcher."
    )
    parser.add_argument("--agent", choices=AGENTS, default="opencode")
    parser.add_argument("--scope", choices=["project", "global"], default="project")
    parser.add_argument(
        "--install", action="store_true", help="Write the config file instead of printing it."
    )
    parser.add_argument(
        "--pdf-root", action="append", default=[], help="Extra PDF root (repeatable)."
    )
    parser.add_argument(
        "--env", action="append", default=[], metavar="KEY=VALUE", help="Extra env var (repeatable)."
    )
    parser.add_argument("--list", action="store_true", help="List supported agents and exit.")
    args = parser.parse_args()

    if args.list:
        for name, info in AGENTS.items():
            print(f"{name:10} {info['label']}")
        return 0

    environment: dict[str, str] = {}
    for item in args.env:
        if "=" not in item:
            parser.error(f"--env expects KEY=VALUE, got {item!r}")
        key, value = item.split("=", 1)
        environment[key] = value
    if args.pdf_root:
        roots = [str(Path(p).expanduser().resolve()) for p in args.pdf_root]
        environment["DOCUMENTSEARCHER_PDF_ROOTS"] = os.pathsep.join(
            [str(ROOT), str(Path.home() / "Documents"), *roots]
        )

    info = AGENTS[args.agent]
    target = (info["project_file"] or "") if args.scope == "project" else str(info["global_file"])
    if args.agent == "generic" and args.install:
        parser.error("generic clients have no known config file; use --print (default).")

    if args.install:
        path = Path(target)
        if not path.is_absolute():
            path = ROOT / path
        data = merge_config(path, args.agent, args.scope, environment)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {path}")
        if args.scope == "global":
            print("This file is machine-specific; do not commit it.")
    else:
        config = build_config(args.agent, args.scope, environment)
        if args.agent == "generic":
            entry = config["mcpServers"][SERVER_NAME]
            command = " ".join([entry["command"], *entry["args"]])
            print(command)
            print()
        print(json.dumps(config, indent=2))

    print(f"\nAgent: {info['label']} | scope: {args.scope}")
    print(f"Server name: {SERVER_NAME} (tools appear as {SERVER_NAME}_*)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
