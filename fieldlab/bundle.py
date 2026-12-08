"""Load a Hermes deployment bundle (a HERMES_HOME laid out as files) from disk."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass
class Skill:
    dir_name: str
    path: Path
    frontmatter: dict | None
    body: str
    error: str | None = None


@dataclass
class Bundle:
    root: Path
    config: dict
    config_error: str | None
    config_text: str
    env_example: dict[str, str]
    has_real_env: bool
    env: dict[str, str]              # the real .env if one is present (it shouldn't be), else {}
    soul: str | None
    agents_md: str | None
    skills: list[Skill] = field(default_factory=list)
    text_files: dict[str, str] = field(default_factory=dict)   # relative path -> text, for secret scans


def _parse_env(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip()
    return out


def parse_skill(path: Path) -> Skill:
    """Split SKILL.md into YAML frontmatter and body, the way Hermes expects it."""
    text = path.read_text(encoding="utf-8").lstrip("﻿")
    name = path.parent.name
    if not text.startswith("---"):
        return Skill(name, path, None, text, "SKILL.md must start with YAML frontmatter (---)")
    end = re.search(r"\n---\s*\n", text[3:])
    if not end:
        return Skill(name, path, None, text, "frontmatter is not closed with a '---' line")
    try:
        fm = yaml.safe_load(text[3:end.start() + 3])
    except yaml.YAMLError as exc:
        return Skill(name, path, None, text, f"frontmatter is not valid YAML: {exc}")
    if not isinstance(fm, dict):
        return Skill(name, path, None, text, "frontmatter must be a key: value mapping")
    body = text[end.end() + 3:].strip()
    return Skill(name, path, fm, body)


def load_bundle(root: str | Path) -> Bundle:
    root = Path(root)
    cfg_path = root / "config.yaml"
    config: dict = {}
    config_error = None
    config_text = ""
    if not cfg_path.exists():
        config_error = "config.yaml is missing"
    else:
        config_text = cfg_path.read_text(encoding="utf-8")
        try:
            loaded = yaml.safe_load(config_text) or {}
            if isinstance(loaded, dict):
                config = loaded
            else:
                config_error = "config.yaml must be a mapping at the top level"
        except yaml.YAMLError as exc:
            config_error = f"config.yaml is not valid YAML: {exc}"

    env_example_path = root / ".env.example"
    env_example = _parse_env(env_example_path.read_text(encoding="utf-8")) if env_example_path.exists() else {}

    def _read(p: Path) -> str | None:
        return p.read_text(encoding="utf-8") if p.exists() else None

    agents = _read(root / "workspace" / "AGENTS.md") or _read(root / "AGENTS.md")
    real_env_path = root / ".env"
    text_files = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix in {".md", ".yaml", ".yml", ".sh", ".py", ".json", ".txt", ".example"}:
            try:
                text_files[str(p.relative_to(root))] = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
    skills = [parse_skill(p) for p in sorted((root / "skills").glob("*/SKILL.md"))]

    return Bundle(
        root=root,
        config=config,
        config_error=config_error,
        config_text=config_text,
        env_example=env_example,
        has_real_env=real_env_path.exists(),
        env=_parse_env(real_env_path.read_text(encoding="utf-8")) if real_env_path.exists() else {},
        soul=_read(root / "SOUL.md"),
        agents_md=agents,
        skills=skills,
        text_files=text_files,
    )
