"""Copy selected local game-development skills into an existing Git project."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess

PROFILES = {
    "dayz": ("ddm-blender-local", "ddm-dayz-pipeline", "ddm-gamedev-qa"),
    "godot": ("ddm-blender-local", "ddm-godot-local", "ddm-gamedev-qa"),
    "all": ("ddm-blender-local", "ddm-dayz-pipeline", "ddm-godot-local", "ddm-gamedev-qa"),
}
SOURCE = Path(__file__).resolve().parent.parent / "skills"


def install(project: Path, profile: str) -> list[str]:
    root = project.resolve(strict=True)
    git = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        check=True, capture_output=True, text=True, timeout=10,
    )
    if Path(git.stdout.strip()).resolve() != root:
        raise ValueError("Select the exact Git project root.")
    planned = []
    for name in PROFILES[profile]:
        relative = Path(".agents") / "skills" / name / "SKILL.md"
        target = root / relative
        if not target.resolve().is_relative_to(root):
            raise ValueError(f"Skill destination escapes project: {relative}")
        if any(p.is_symlink() for p in (target, *target.parents) if p != root and root in p.parents):
            raise ValueError(f"Symlink in skill destination: {relative}")
        data = (SOURCE / name / "SKILL.md").read_bytes()
        if target.exists() and target.read_bytes() != data:
            raise FileExistsError(f"Refusing to overwrite {relative}")
        planned.append((target, relative, data))
    result = []
    for target, relative, data in planned:
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(data)
        result.append(relative.as_posix())
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    args = parser.parse_args()
    for path in install(args.project, args.profile):
        print(path)
    print("Review and commit selected skills before AgentForge dispatch.")


if __name__ == "__main__":
    main()
