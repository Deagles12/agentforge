---
name: ddm-godot-local
description: Improve local Godot 4 game visuals, vehicle interiors, gameplay, UI and performance with measured before-and-after checks.
---

# Godot local game development

Inspect project.godot and the installed Godot version first. Confirm that the project is Godot rather than Unreal. Preserve save formats, controls and gameplay unless the task explicitly changes them.

- Import local assets using the existing project pipeline; prefer GLB when compatible. Check units, pivots, material slots, UVs, collision shapes and ownership. Keep editable source assets separate from imported resources.
- For lighting, capture a fixed baseline camera, resolution, renderer and exposure. Test changes one at a time. Choose GI based on static versus dynamic geometry and day/night cycle, not on a blanket recommendation. Use warm localized cabin lights, readable controls and physically plausible emissive materials where requested. Avoid lights that leak through geometry; keep shadow and fog costs bounded.
- For vehicle interiors, test steering, seating, camera clearance, instrument readability, night lighting and windshield visibility. Add handmade details with intentional placement, not asset clutter. Reuse meshes/materials and avoid high-cost effects without measurements.
- Profile CPU and GPU frame times, draw calls and memory in representative scenes. Compare identical cameras and conditions; do not claim FPS gains from estimates. Do not disable collisions, gameplay or persistence to reach a performance target.
- Run headless import/parser checks using the installed Godot executable, then project smoke and regression tests. Capture screenshots for visual changes where a renderer is available. Headless tests alone do not prove visual quality.

No paid APIs or cloud uploads. Report changed files, measurements, visual evidence and any blocked checks.
Reference workflows: https://github.com/scenario-labs/skills/tree/main/skills/game-engines/godot
Relevant upstream topics: expert, rendering-lighting, pipeline-automation, performance-export, gameplay and UI. Their helper scripts are not bundled.
