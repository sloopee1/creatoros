# Phase 7 — Pipeline editor and more production methods: progress register

Built 20 Dec 2026. Spend: US$0. No paid API, rented machine or paid hosting was started. Publishing stays locked.
Every new production method runs on the Phase 3 universal engine: registered steps, typed artefacts, editable
pipeline definitions, the compiler, treatments, the OpenTimelineIO timeline, the segment renderer and its cache,
the rights registry, the signal checks, the review page and the cost ledger.

Where something is simulated or basic, this register says so next to it. **A completed adapter is not a proven
production method:** generated video is proven only with a labelled simulated provider; desktop editors are proven
only at the file-format level.

## 1. Phase 6 entry gate

| Check | Result | Evidence |
|---|---|---|
| Phase 6 gate recorded | 24 PASS, 1 CONDITIONAL PASS (gateway worker not deployed) | `phase6/REGISTER.md` |
| CI on the Phase 6 head (5582f1e) | green | GitHub Actions |
| Phase 6 + Phase 3 suites re-run independently on 20 Dec | 85 passed | `phase7/evidence/entry-gate-tests.txt` |
| Publishing lock | still locked; no real publishing connection exists | Phase 6 tests in the full suite |

Entry gate: **met**. (The test database server had stopped during the pause; it was restarted and the run repeated.
The first, failed run was a connection error, not a test failure.)

## 2. What was built

| Feature | Status | Files | Database | API / pages |
|---|---|---|---|---|
| Visual pipeline editor | CONDITIONAL PASS | `production/editor.py`, `production/editor_web.py` | `pipeline_draft`, `pipeline_draft_event` | `/pipelines`, `/pipelines/{name}/edit`, `/api/v1/pipelines/...` |
| Validation (integrated with the compiler) | PASS | `editor.validate` (+ `pipeline.compile` as last line) | `pipeline_definition.validation` | `GET /draft`, every edit returns a report |
| Dry runs | PASS | `editor.dry_run` | none (nothing queued) | `POST /dry-run` |
| Versioning, activation, archive, rollback | PASS | `editor.save_version/activate/rollback/archive/restore/restore_to_draft/compare` | `pipeline_state_event` (append-only, person-only for active/archived); `pipeline_definition` + `role`, `change_summary`, `validation`, `derived_from` | `/versions`, `/compare`, `/versions/{v}/{action}` |
| Templates (7) | PASS | `production/pipelines/*.json`, `editor.seed_templates` | stored as `role='template'` definitions | `/api/v1/pipelines/templates`, `from-template`, `copy` |
| Generated video hero shots | CONDITIONAL PASS | `production/providers.py`, step `video.generate`, treatment `generated_video` | artefact types `beat_media`, `generation_request` | through pipelines |
| Capture and gameplay intake | PASS | `production/capture.py`, step `capture.cut`, treatments `capture_clip`, `capture_bite` | `capture_segment`; asset source `user_capture` | function API |
| Rigged 2D | PASS (basic look) | `production/anim2d.py`, step `rig2d.render`, treatment `rig2d_scene` | `scene_set` input | through pipelines |
| 3D scenes | PASS (basic renderer) | `production/raster3d.py`, step `scene3d.render`, treatment `scene3d` | `scene_set` input | through pipelines |
| Burst workers | PASS (local and simulated only) | `production/burst.py`, `worker/runtime.py` | `burst_request`, `burst_event`, `worker.burst_id`, worker kind `burst` | function API |
| Desktop-editor export | PASS (file level) | `production/interchange.py` | `timeline_export` | function API |
| Desktop-editor import | CONDITIONAL PASS | `production/interchange.py`, pipeline `editor_conform`, renderer `segment_trim` | `timeline_import` | function API |
| Cost and resource metering | PASS | `execute.py`, `engine._collect` | `step_run.metrics` | cost report |

### Registered steps added
`video.generate` (providers: `simulated_fixture`, `paid_video_api` (refused: no price, US$0 cap), `local_model` (refused: no
reachable model)), `capture.cut`, `rig2d.render`, `scene3d.render` (renderers: `builtin_raster`; `blender` defined, refuses:
not installed on any worker).

### Treatments and renderers added
Treatments `generated_video`, `capture_clip`, `capture_bite`, `rig2d_scene`, `scene3d`, all drawn by one generic renderer
`beat_clip`. Renderer `segment_trim` for editor trims.

### Pipeline definitions
Templates: `clip_commentary`, `narrated_documentary`, `coded_explainer` (new), `still_image_storytelling`, `capture_led` (new),
`character_animation` (new), `hybrid_production` (new; the hero-shot step is conditional). Built-in: `editor_conform`.

## 3. Engine changes (recorded deviations; each is general, none is specific to one method)

1. **Timeline**: one generic rule for any treatment that needs a per-beat media file (`beat_media`), a new timing mode
   `media` (as long as the clip), and planned holds recorded in `static_ranges` when a clip is shorter than its line.
2. **Compiler**: fan-in — a list input may join several sources (`"media": ["hero.video", "scenes3d.video", ...]`).
3. **Engine `finish`**: finds the video, report, plan and timeline by artefact type, not node name, so edited pipelines
   may name nodes freely. Rights for a file made from other assets are judged from its parents as they stand now.
   Segments re-cut from an earlier render name their rights sources (`rights_from`).
4. **Engine `start`**: runs the active version (else the newest not archived), refuses archived versions, supplies any
   JSON input (`extra_inputs`, used for scene sets and conform plans), and adds capture segments to the asset manifest.
5. **Money**: a paid step with no recorded price is refused before anything is queued.
6. **Derived assets**: every `beat_media` file is registered with rights inherited from its parents; simulated clips are
   `simulated_fixture` placeholders.
7. **Metering**: each step run records peak memory (process high-water mark), CPU, wall time, output bytes, GPU use
   (always false today), worker kind and name, burst id, provider and whether the output was simulated.
8. **Worker runtime**: exits when its token is revoked (HTTP 401) or its task limit is reached; extra tags by environment.
9. **Registry**: steps may declare extra code files (`code_files`) that are part of their cache key.
10. **Dependency**: `opentimelineio-plugins` (free, from PyPI) for the Final Cut Pro 7 XML and CMX 3600 EDL adapters.
11. **Migration 0015**.

## 4. Evidence

- One video using every new method (title card, simulated hero shot, 3D scene, rigged 2D scene, capture cut): stills in
  `phase7/evidence/methods-contact.png`, video `phase7/evidence/stills/hybrid.mp4`.
- Editor graph render: `phase7/evidence/editor-graph.png` (drawn from the page's own graph function, offline).
- Tests: `tests/test_editor.py`, `tests/test_methods.py`, `tests/test_burst_interchange.py`.

## 5. Tests

| Suite | Result |
|---|---|
| Phase 7 tests (editor 22, methods 8, burst + interchange 8) | 38 passed |
| Full regression suite (all phases) | 306 passed, 0 failed (`phase7/evidence/full-suite.txt`) |
| Mutation round 1 | 36/39 caught (`phase7/evidence/mutation-round.txt`): missed E08 (activating an archived version), E10 (active version ignored), M09 (planned holds) |
| Fix | three tests added |
| Mutation round 2 | 3/3 caught (`phase7/evidence/mutation-round-2.txt`); overall 39/39 |

Defects found and fixed while building: segment checks needed an in-point on per-beat media; timeline range checks
flagged planned holds; a re-used capture cut kept its old (unverified) rights until rights were judged from parents;
SMPTE-only formats (XML, EDL) cannot carry 12 fps, now refused with the reason; FCP XML needed available ranges on
audio references; an editor argument name clashed. CI then found two things the local run did not (its ffmpeg and
espeak differ): the simulated stand-in clip could look still for over 0.6 s, and the test 3D scene's smooth ease
slowed to a stop at its end. Both were reported by the signal checks as static shots, which is the checks working.
Fixes: the stand-in carries a sweeping bar; 3D scenes can choose linear motion and the test scene does.
CI is green on ce784a1.

## 6. Acceptance gate (24 criteria)

| # | Criterion | Result | Why |
|---|---|---|---|
| 1 | Visual pipeline editor works | CONDITIONAL PASS | Page, graph, validation and every action work through the API and are tested; the page's buttons (JavaScript) were not clicked in a real browser |
| 2 | Pipelines from templates | PASS | |
| 3 | Copy existing pipelines | PASS | |
| 4 | Add, remove, configure steps | PASS | |
| 5 | Edit dependencies | PASS | |
| 6 | Validation | PASS | 14 problem kinds, each named against its step; cannot be bypassed |
| 7 | Dry runs | PASS | counts runs from a sample script; queues nothing |
| 8 | Versioning | PASS | |
| 9 | Rollback | PASS | |
| 10 | Old productions keep their version | PASS | identical cache keys on rerun |
| 11 | Generated video hero shots | CONDITIONAL PASS | adapter, provenance, validation, timeline and cache proven with a SIMULATED provider only |
| 12 | Capture and gameplay intake | PASS | proven with an own-work test file |
| 13 | Rigged 2D | PASS | own local renderer; basic look |
| 14 | 3D scenes | PASS | own local renderer; basic (no textures or shadows); Blender adapter not proven |
| 15 | Burst orchestration | PASS | two local worker processes over HTTP, one killed mid-task, task recovered, shutdown by revocation |
| 16 | Burst budget restrictions | PASS | no price → refused; over budget → refused; nothing started |
| 17 | Desktop-editor export | PASS | file level (otio_json, fcp_xml, cmx_3600) |
| 18 | Supported desktop-editor imports | CONDITIONAL PASS | removal, reorder and trims conform; tested at file level only, not in any editor application |
| 19 | Universal engine | PASS | |
| 20 | Segment caching with new methods | PASS | |
| 21 | Rights checks enforced | PASS | |
| 22 | Cost metering | PASS | measured vs estimated labelled; simulated never recorded as spend |
| 23 | No paid resources started | PASS | |
| 24 | Regression and integration tests | PASS | 306 passed, 0 failed |

## 7. Editor compatibility

| Editor | Format | State |
|---|---|---|
| DaVinci Resolve | otio_json or fcp_xml | file-level round trip tested in CreatorOS; not tested in Resolve |
| Adobe Premiere Pro | fcp_xml | file-level round trip tested; not tested in Premiere |
| Final Cut Pro 10/11 | FCPXML | not supported (adapter not in this build) |
| Avid Media Composer | AAF | not supported (needs pyaaf2; untested) |
| Any EDL editor | cmx_3600 | picture track only; no audio, captions or metadata |

Formats XML and EDL need a standard timecode rate (24, 25, 30, 48, 50, 60 fps).

## 8. Known limitations and outstanding dependencies

- Generated video: no real provider. A paid provider needs a recorded price and a budget; a free local model needs a GPU
  worker (the home PC) with a model installed.
- 2D and 3D renderers are CreatorOS's own and basic. Blender on a worker would be the production 3D path.
- A 2D or 3D scene re-renders when any narration line changes (its input includes all line timings).
- Captions are not regenerated for an editor conform (marked not required, reported).
- Audio edits made in a desktop editor are reported, not applied.
- RAM is the worker process's high-water mark, not per step; GPU use is never measured because no step uses a GPU.
- Earlier conditions still open: Phase 0 tests D (blind voice test), G and H; the gateway worker is not deployed.
