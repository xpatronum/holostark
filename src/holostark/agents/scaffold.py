"""Create agent examples from packaged templates without replacing existing files."""

from pathlib import Path
from tempfile import NamedTemporaryFile

from .catalog import MAX_AGENTS, AgentSpec, discover, identifier
from .files import write_json

TEMPLATES = Path(__file__).with_name("templates")
TEMPLATE_NAMES = ("basic", "telegram", "yaml", "events", "assistant")


def _create_yaml(root: Path, name: str, run: str, title: str, template: str) -> AgentSpec:
    import yaml

    manifest = root / f"{name}.yaml"
    if template == "assistant":
        entry = root / f"{name}.md"
        source = "assistant.md"
        data = {
            "run": run,
            "title": title,
            "harness": {"type": "codex"},
            "instructions_file": f"./{entry.name}",
            "task": "Review this release note: The import job now retries failed downloads.",
        }
    elif template == "events":
        entry = root / f"{name}.py"
        source = "events.py.in"
        data = {
            "run": run,
            "title": title,
            "entrypoint": f"./{entry.name}:Worker",
            "triggers": {"messages": True, "tasks": True},
        }
    else:
        entry = root / f"{name}.py"
        source = "queue.py.in"
        data = {
            "run": run,
            "title": title,
            "entrypoint": f"./{entry.name}:check",
            "paths": {"inbox": "."},
            "settings": {"pattern": "*.csv"},
        }
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        # Publish complete, owner-only files without overwriting a concurrent edit.
        with (
            NamedTemporaryFile("w", dir=root, encoding="utf-8") as code,
            NamedTemporaryFile("w", dir=root, encoding="utf-8") as document,
        ):
            code.write((TEMPLATES / source).read_text(encoding="utf-8"))
            yaml.safe_dump(data, document, sort_keys=False, allow_unicode=True)
            code.flush()
            document.flush()
            entry.hardlink_to(code.name)
            try:
                manifest.hardlink_to(document.name)
            except OSError:
                if entry.samefile(code.name):
                    entry.unlink()
                raise
    except FileExistsError:
        raise ValueError(f"{name} already exists. Choose a new name.") from None
    return AgentSpec.load(root, name)


def create(root: Path, name: str, run: str, title: str, template: str) -> AgentSpec:
    spec = AgentSpec(root / identifier(name), run, title)
    if template not in TEMPLATE_NAMES:
        raise ValueError("Unknown template")
    current = discover(root)
    if len(current) >= MAX_AGENTS:
        raise ValueError(f"Use at most {MAX_AGENTS} agents per directory")
    if name in current:
        raise ValueError(f"{name} already exists. Choose a new name.")
    if any(item.run == run and item.title == title for item in current.values()):
        raise ValueError("Choose a unique agent title in this channel")
    if template in ("yaml", "events", "assistant"):
        return _create_yaml(root, name, run, title, template)
    try:
        spec.directory.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        raise ValueError(f"{name} already exists. Choose a new name.") from None
    code = (TEMPLATES / f"{template}.py.in").read_text(encoding="utf-8")
    (spec.directory / "agent.py").write_text(code, encoding="utf-8")
    if template == "telegram":
        (spec.directory / "bot.token").touch(mode=0o600, exist_ok=False)
        write_json(
            spec.directory / "channels.json",
            {
                "mode": "sample",
                "channels": ["@demo_news"],
                "keywords": ["python", "release"],
            },
        )
    # Write the discovery marker last so readers never see a half-built example.
    write_json(spec.directory / "agent.json", {"run": spec.run, "title": spec.title})
    return spec
