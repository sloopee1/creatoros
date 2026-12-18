# Phase 3 register: universal production core (18–19 Dec 2026)

Authority: CreatorOS technical blueprint v2, the Phase 3 brief (19 Dec 2026, 00:19 Sydney). Statuses: PASS,
CONDITIONAL PASS, FAIL, BLOCKED, NOT STARTED. Spend in Phase 3: **US$0** (cap US$0). Nothing uploaded or published.

## What was built

| Part | Files | Notes |
|---|---|---|
| Step registry, artefact types, treatments | `creatoros/production/registry.py` | 13 steps, 23 artefact types, 8 treatments, 5 renderers. Each step: id, name, description, typed inputs/outputs, config schema, handler, resources, runtime, cost, validation, retry, failure behaviour, version, compatibility, code fingerprint |
| Step library (worker side, no database code) | `ctx.py`, `execute.py`, `steps_common.py`, `steps_clip.py`, `steps_doc.py`, `render.py`, `voice.py`, `checks.py`, `timeline.py` | Tested: loading all of it pulls in no database module |
| Pipeline definitions (data) + compiler | `pipelines/clip_commentary.json`, `pipelines/narrated_documentary.json`, `pipeline.py` | Versioned rows in `pipeline_definition` (append-only); dry run via `describe()` and `POST /api/v1/pipelines/compile` |
| Engine (control plane) | `engine.py`, `local.py`, `driver.py` | Reconciler over Postgres; work goes through the Phase 1 broker; cache, rights gate, readiness, cost |
| Review player, API | `web.py`, routes mounted in `api.py` | `/productions`, `/review/{id}`, video with seeking, OTIO download, notes and repair requests. No publish route |
| Recommender | `recommend.py` | Transparent rules over pipeline profiles + measured history |
| Database | `db/migrations/0011_production.sql` | 7 tables: pipeline_definition, asset, production, artefact, step_run, check_result, review_note; RLS on all; rights guard trigger |
| PC kit | `local-kit/` (worker service, file storage, `PHASE3-TEST.cmd`, `creatoros/production/demo.py`) | Rehearsed outside Docker; not yet run on Hamdan's PC |

Registered steps: script.parse, narration.line (per line), narration.collect, footage.index (per source),
clip.select, research.check, visual.generate (per beat), timeline.build, segment.render (per segment), audio.mix,
captions.make, video.assemble, qc.signal.

## Old Character Trial engine (engine_v5/v7) → registered steps

| Old | Now | |
|---|---|---|
| glog.py (Gemini shot + dialogue log) | footage.index (scene-change detection, brightness) | Description model failed test E; no model decides what a shot shows |
| bites.py / cutbites.py | `B[bite from= at=]` beats, cut by clip.select | |
| vo.py | narration.line + narration.collect | Word times estimated from letters until a provider gives alignment |
| pick.py (Gemini picks) | clip.select (deterministic: script hints, no cut inside a shot, no reuse, skip dark/short, bites reserved first) | |
| plan.py | timeline.build (universal, treatments from the registry) | |
| assets.py cards/stamps | title_card / text_on_screen treatments | stamps not ported |
| render.py (hash-cached segments) | segment.render + engine cache | |
| mix.py | audio.mix (2-pass loudness, compressor, limiter) | no music bed: no rights-cleared music registered |
| validate.py | qc.signal + control-plane checks | Gemini watch not ported |
| Not ported | mapseg.py (one-off collage), thumbs.py, gqc.py, wipe/logo scans | Phase 4/5 items |

## End-to-end evidence (`phase3/evidence/e2e/`)

Test material is rights-clean: *The Keeper*, a 68.5 s test episode made by `phase3/fixtures/make_source_film.py`
(own work), a documentary script whose every line cites a source in `documentary_research.json`. Voice: placeholder
(espeak-ng). All renders 1280×720, 24 fps, H.264 + AAC + caption track.

| Run | Work time | Steps run / reused | Result |
|---|---|---|---|
| Clip commentary, 47.25 s video, 19 segments | 36.5 s (35.9 s step time, 45.1 s CPU) | 35 / 0 | engineering complete: every check passes except placeholder voice |
| Narrated documentary, 39.2 s video | 21.5 s (21.0 s step time, 26.1 s CPU) | 29 / 0 | engineering complete, same single reason |
| Clip commentary, beat b06 reworded | 15.6 s | 10 / 25 | 1 segment rendered again (s010, beat b06), 18 reused; 1 line voiced again, 6 reused |

PC kit rehearsal (`2026-12-19_pc_kit_rehearsal.txt`): the kit's own commands (migrate, bootstrap, worker token,
`demo run`) plus a separate web server, a separate worker process and the orchestrator loop: both productions done,
64 steps all run by the worker through signed links, 96 s.

## Defects found during Phase 3 (all fixed, each with a test)

1. Beat timings rounded on the whole-video grid: changing one beat changed later segments' frame counts by 1, so 4
   segments re-rendered instead of 1. Fixed: beats snap to whole frames. Mutant Q21 pins it.
2. Cache keys did not include the code: editing a step without bumping its version would reuse old outputs.
   Fixed: a code fingerprint in every key; workers refuse a task made for different code.
3. Shot selection let one beat take shots the script gave to a later beat (found by the look-alike check). Fixed.
4. Loudness reached −16.2 LUFS, not −14 (one-pass normaliser on speech with pauses). Fixed: compressor + 2-pass.
5. The frozen-picture check could not tell a still source from a render fault. Fixed by comparing with the source
   (render fault = critical; still source under narration = major; still source in a bite = allowed, as before).
6. The clipping check measured a mixdown, which invented an overshoot. Fixed: each channel as stored.
7. The rights guard trigger only watched generated assets: footage used by a production could have its rights basis
   changed. Fixed: it also watches `production.asset_ids`. Found by the test suite.
Test-side mistakes corrected (not product defects): wrong compiler case, default-valued "change", shared fake
identity in the isolation test, a too-broad route assertion, float comparison, kill-test logic.

## Deliberate defects (brief section 20)

| Defect | Caught by | Result |
|---|---|---|
| Missing footage | footage.index fails, production failed with reason | caught |
| Missing audio | audio_silence (critical) | caught |
| Invalid asset rights | rights_records (critical), start refused for rejected | caught |
| Broken timeline references | timeline_references / timeline.validate | caught |
| Incorrect segment duration | segment.render refuses wrong frame count; duration check | caught |
| Black frames / frozen frames | black_frames / frozen_frames (critical) | caught |
| Repeated shots | repeated_shots (critical, by plan), lookalike_pictures (major, by frames), clip.select refuses overlaps | caught |
| Invalid generated assets | visual.generate fails on an unknown scene | caught |
| Failed rendering steps | broken renderer: 3 attempts, then production failed with the error | caught |
| Worker termination | lease expires, next lease finishes; tested in process and with a killed real worker (Phase 1) | caught |
| Interrupted assembly | assembly retried; exactly one final artefact | caught |
| Stale cache entries | missing stored file and changed code both miss the cache; assembly refuses a segment rendered for other content | caught |
| Invalid pipeline definitions / missing dependencies / wrong artefact types | compiler: 15 cases + cycle | caught |
| Clipping, wrong size, invalid file, wrong segment order, missing captions | signal checks | caught |

Mutation round (`phase3/mutate.py`, evidence `evidence/2026-12-19_phase3_mutation_round.txt`): see that file.

## Acceptance gate

| # | Criterion | Status | Evidence / condition |
|---|---|---|---|
| 1 | Registered steps work | PASS | 13 steps; registry and worker refusal tests |
| 2 | Typed artefacts work | PASS | 14 artefact types produced and traced in one production (test) |
| 3 | Definitions are versioned data | PASS | append-only table; edit makes v2, v1 kept |
| 4 | Compiler works | PASS | both pipelines compile; 16 refusal cases; dry run |
| 5 | Treatments per beat | PASS | 8 treatments; per-beat params; tests |
| 6 | OpenTimelineIO timelines | PASS | OTIO 0.18.1 files read back; picture + two sound tracks + beat markers |
| 7 | Segment rendering | PASS | 19 independent segments joined without re-encoding |
| 8 | Cached segments reused correctly | PASS | stale, missing and code-changed entries miss; mutants Q1–Q4 caught |
| 9 | One beat → only its segment | PASS | 1 of 19 re-rendered (evidence change_one_beat.json) |
| 10 | Signal checks detect defects | PASS | table above |
| 11 | Rights enforced | PASS | claim/unverified/rejected/expired/unregistered all block; DB guards |
| 12 | Review player | PASS | test drives the page, video seeking, notes; other workspace refused |
| 13 | Clip commentary ported | CONDITIONAL PASS | Operations ported as steps; tested on own-work footage only. Real show footage has no verified rights basis and is blocked by design; Gemini-based parts not ported |
| 14 | Documentary works independently | PASS | no footage step runs; no registered footage used |
| 15 | Clip commentary video end to end | CONDITIONAL PASS | real render; engineering complete, not production quality (placeholder voice, test episode) |
| 16 | Documentary video end to end | CONDITIONAL PASS | real render; placeholder voice, coded illustrations |
| 17 | No core changes per pipeline | PASS | pipelines are JSON; pipeline-specific code is registered steps only |
| 18 | Cost metering | PASS | wall, CPU, bytes per step; production total; cost_entry row |
| 19 | Actual vs estimate distinguished | PASS | actual US$0 measured; paid steps carry labelled estimates and are refused |
| 20 | Regression and integration tests | PASS | full suite (see final report) |

Carried conditions (not waived): Phase 0 A (workflow-engine conditions), C (rented-worker conditions), E (description
model failed), F (indexing on real channel footage), D (voice not chosen); Phase 1 BLOCKED item (pipeline on a real
home PC and rented machine): the PC part is ready to run (`PHASE3-TEST.cmd`) but has not run on Hamdan's PC yet.

## Known limitations

- Placeholder voice only; no production voice until the blind test is approved.
- Shot detection by scene score missed 2 of 17 cuts in the test episode (similar colours); TransNetV2 needs a GPU.
- Visuals for documentaries are coded illustrations; no paid generation (cap US$0); no stock library registered.
- Captions are a soft track, not burned in.
- Registering an asset through the API needs the local file store (object storage registration is Phase 4 work).
- Word timings are estimated from letter counts.

## Decisions by Hamdan after the Phase 3 report (19 Dec 2026)

- 09:48 — Production voice: the current ElevenLabs voice (replaces the placeholder). 09:53 — "ElevenLabs until I sort out
  the open-source" voice. Billing not stated: CreatorOS will use the ElevenLabs plan's prepaid credits only, stopping when
  they run out, with the monthly cap kept at US$0 for any new charge, until Hamdan sets a budget. ElevenLabs is not cancelled.
- 09:50–09:53 — Show footage: rights basis "fair dealing: criticism or review" (option 1), modelled on a comparable lore
  channel (Gemini read of youtube.com/watch?v=xXGJB5lmWC4, unverified). Dialogue clips with original sound are kept.
  Rules to enforce per video (Phase 4): credit of show title and creator on screen and in the description; limits on
  clip share of runtime and single-clip length; footage altered (zoom/framing); narration that analyses, not only retells.
  Remaining accepted risks: Content ID claims, possible strikes, and downloading clips against YouTube's terms.
