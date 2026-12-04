---
name: ddm-blender-local
description: Build, repair, optimize and validate local Blender game assets, including vehicles, props, modular fences and PBR materials.
---

# DDM local Blender pipeline

Use local Blender Python and installed tools. Do not call Scenario generation endpoints, upload assets, install dependencies, or spend credits. Check the installed Blender version before using version-specific APIs. Work on a copy and preserve original source assets.

1. Inspect the brief, reference images, target engine, units, pivot, scale, existing UVs, material slots and triangle budget. State any assumptions.
2. Block out in real-world meters. For modular parts verify shared endpoints, dimensions, orientation and snap fit. For mechanical props preserve editable cutters and separate moving parts. Keep bevels after cuts and check normals, thin surfaces and silhouette.
3. Create physically plausible local materials: base color in sRGB; roughness, metallic and normal maps as non-color data. Use procedural wear, scratches and grime at realistic scale; avoid uniformly random dirt. Pack or supply licensed textures and preserve UVs. Do not replace good original UVs unnecessarily.
4. Create progressively cheaper LODs using silhouette-aware simplification; preserve UV seams, hard edges and attachment locations. Make separate simple collision proxies. No universal triangle limit: use project budgets or report measurements.
5. Run a local background Blender script (explicit installed executable, --background, --python, --python-exit-code). Audit evaluated triangle counts, material counts, transforms, bounding boxes, degenerate faces, normals, missing images and intentional open surfaces. Render fixed-angle views and inspect actual images if a vision tool is available.
6. Export to a temporary directory; re-import into a fresh scene and compare dimensions, orientation, material assignments and mesh count. A Blender export is not proof of DayZ compatibility. Use ddm-dayz-pipeline for DayZ and ddm-godot-local for Godot.
7. Deliver source, exported asset, measured audit, screenshots if available, and unresolved defects. Do not claim visual or engine validation if not performed.

Reference workflows (not runtime dependencies): https://github.com/scenario-labs/skills/tree/main/skills/dcc/blender
Relevant upstream topics: expert, hard-surface, UV baking, texturing-shading, retopology, export, lighting-rendering. Their helper scripts and version assumptions are not bundled; do not invoke missing helpers.
