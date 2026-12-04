# DDM GameDev OS — local skill pack

This first pack is designed for AgentForge, Codex, Claude Code and OpenCode workers. It is an original, lightweight adaptation of workflow ideas from the MIT-licensed [Scenario skills](https://github.com/scenario-labs/skills), not a copy of the full upstream toolkit. It includes no Scenario scripts, cloud APIs or paid dependencies. Existing Blender, Godot and DayZ Tools are still required for execution.

| Skill | Use |
| --- | --- |
| ddm-blender-local | Models, materials, LODs, local export |
| ddm-dayz-pipeline | DayZ integration, economy, Enforce, market UI, packaging |
| ddm-godot-local | VanSurvival, lighting, gameplay and performance |
| ddm-gamedev-qa | Independent evidence-based review |

## Install in a target Git project

From the AgentForge checkout, run:
```powershell
python scripts/install_gamedev_skills.py --project D:\git\ddm-market --profile dayz
python scripts/install_gamedev_skills.py --project E:\VanSurvival --profile godot
```

The installer copies only selected Markdown skills to the project's .agents/skills directory, does not overwrite different existing files and makes no network calls. Review and commit the added files in the target Git project before dispatch: AgentForge starts workers from HEAD. For Claude Code or any harness that does not discover .agents/skills, explicitly ask it to read the file.

## AgentForge dispatch

Use agentforge_recommend and agentforge_enqueue as usual. In each task, explicitly name the selected skill path in the prompt and add it to the scoped files list along with the smallest set of implementation files. For example: "Read .agents/skills/ddm-dayz-pipeline/SKILL.md first, then validate the preview lifecycle in the scoped code. Report actual tests and blockers." Include ddm-gamedev-qa only for review. Do not load every skill or full project context on every call. Keep paid models disabled and retain the existing source-sharing approval and workspace constraints.

The pack does not change worker scheduling, provider settings, permissions or automatic skill discovery in the AgentForge runtime. Explicit dispatch is required. No paid Scenario generation is invoked. Free OpenRouter availability still depends on provider limits.

## First benchmark

Use one existing non-sensitive modular prop (Blender/DayZ) or one VanSurvival lighting scene. Compare baseline versus skill-assisted task using identical inputs, model, constraints and acceptance checks. Measure total input/output tokens, elapsed time, test outcomes, accepted changes and rework. Do not claim token savings before measuring.

Upstream references: Scenario's Blender expert / export / hard-surface skills and Godot expert / rendering-lighting / performance-export skills. The published upstream uses its own helpers and version-specific assumptions. This pack intentionally does not import those scripts or assume they are installed.
