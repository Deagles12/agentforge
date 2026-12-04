---
name: ddm-dayz-pipeline
description: Implement and verify DayZ mod assets, Object Builder integration, Enforce scripts, economy config, UI and PBO packaging.
---

# DayZ local mod pipeline

Inspect existing mod conventions and DayZ Tools installation; never assume a fixed tools path or a Blender-to-P3D exporter exists. Preserve classnames, save compatibility and existing public interfaces unless explicitly migrating.

- Asset worker: use ddm-blender-local for modeling and materials. Prepare editable mesh, UVs, texture sources and engine-compatible intermediate format. In Object Builder verify resolution LODs, geometry and appropriate fire/view geometry, roadway or memory LODs as required by the actual object. Check named selections, component convexity and mass where relevant. Verify scale and axes against an existing working reference.
- Integration worker: inspect existing config.cpp, model.cfg, scripts and resource paths. Add only required classes, animation sources, selections and dependencies; use actual DayZ APIs and version-specific examples. For economy objects provide appropriate types.xml entries and validate XML. Do not change live server economy without approval.
- Market/UI worker: reuse DDM Market layouts and style assets; preserve event handlers, transaction validation, inventory state and server authority. Profile search, preview lifecycle, allocation and network traffic; avoid repeated rebuilding and unnecessary rendering. Never remove safeguards to improve speed.
- QA worker: check P3D/resource references, compile/package with installed tools, confirm PBO signature and public key when publishing requires it (never disclose private keys). Run existing tests, then local client/server smoke checks. Inspect logs and verify relevant interaction, collision, preview and persistence cases. Record versions and actual test results.

Keep unrelated changes out of scope. Never push or publish a build from a worker. If Object Builder, a runtime client or signing key is unavailable, mark that stage blocked instead of claiming success.
