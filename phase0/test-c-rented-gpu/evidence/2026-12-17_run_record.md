# Test C run record, 17 Dec 2026

Copied by hand from the machine's output through the RunPod command tool. The machine was deleted after the run, so these files are the retained evidence. The raw 5-second monitor log (371 lines) and the sample frames were not copied off; their per-stage summary and brightness values are below.

## Machine

- RunPod pod `0qanxr9uq3r3f6`, name `creatoros-p0-test-c`, secure tier, data centre EU-RO-1, US$0.89 an hour.
- NVIDIA GeForce RTX 4090, 24,564 MiB, driver 595.112.13. The host holds three cards; the pod was given one.
- 16 processor threads allocated (the container reports 48), 83 GB RAM allocated, 40 GB disk.
- Image `lscr.io/linuxserver/ffmpeg:latest`: Ubuntu 26.04.1, ffmpeg 9.0.2. Same image as on the home PC.
- Created 08:45:02 UTC. Run 08:50:48 to 09:22:21 UTC. Deleted about 09:23:40 UTC after `get-pod` showed 2,235 s of uptime. Safeguards set at creation: auto-stop at 11:24 UTC, terminate when the container exits.

## Kit

`run.sh` sha256 25b13c1275bd5823..., `seg.sh` sha256 d3d408745413cfb7..., identical to the repository copies (checked on the machine). Settings: MODE=full NSEG=90 SEGDUR=10 INDEX_SECS=3600 REPEAT=3 W=1920 H=1080 PAR=3.

## Footage

Open-licence Blender films downloaded on the machine from download.blender.org and re-wrapped as MP4 without re-encoding the video: Tears of Steel (H.264, 1920x800, 734 s), Big Buck Bunny (H.264, 1920x1080, 596 s), Sintel (H.264, 1920x818, 888 s). Total 2,218 s. No footage from the PC was used. No narration file: a test tone was substituted.

## Card encoder

1. Stock ffmpeg 9.0.2: `Driver does not support the required nvenc API version. Required: 13.1 Found: 13.0`. Same failure as the home PC before its driver update.
2. Ubuntu's own ffmpeg 8.0.1 (installed for this check only, needs API 13.0): `OpenEncodeSessionEx failed: unsupported device (2)`, `No capable devices found`, for H.264, HEVC and AV1. CUDA itself initialised and the encode library was present. This matches a reported NVIDIA fault where video encode and decode work on only one card of a multi-card host inside containers (driver 565 and later).
3. The benchmark detected the failure at start and ran the processor path only. That is the one line in its failure log.

## Card and system by stage

| Stage | Samples | Card load avg % | Card memory max MiB | Card temp max C | Card power max W | Load average max | Free RAM min MB |
|---|---|---|---|---|---|---|---|
| index | 53 | 0 | 1 | 34 | 14.18 | 17.33 | 203,252 |
| audio_master | 20 | 0 | 1 | 33 | 14.06 | 12.69 | 204,309 |
| segments | 69 | 0 | 1 | 33 | 13.92 | 37.52 | 203,718 |
| final_copy | 5 | 0 | 1 | 33 | 13.77 | 34.67 | 204,323 |
| final_reenc | 114 | 0 | 1 | 35 | 21.28 | 28.66 | 201,873 |
| single | 23 | 0 | 1 | 33 | 14.08 | 16.45 | 203,446 |
| two_jobs | 54 | 0 | 396 | 35 | 29.05 | 29.37 | 200,973 |
| change_one_render | 3 | 0 | 1 | 33 | 13.76 | 3.33 | 204,022 |
| resume | 28 | 0 | 1 | 33 | 13.91 | 23.41 | 201,404 |

## Sizes

- Index of 2,218 s: 383 shots, 261,080 KB in total (proxies 188,192 KB, audio 69,320 KB, thumbnails 3,544 KB). Identical on all three repeats.
- Segments for one 15-minute video: 792,948 KB. Final by copy: 788 MB. Final by re-encode: 685 MB.

## Sample frames (brightness check only)

Mean brightness of the four frames taken from the first final video, at 10, 35, 60 and 85% (0 is black, 255 is white): 102.3, 133.7, 40.0, 118.8. None is black. The frames were not viewed.

## Known defects in the kit found by this run

1. `render_sizes.csv` reports the copied final as 1,855,616 KB; the file itself is 788 MB. The column measures disk blocks, not file size.
2. `sources.csv` breaks one row across lines when a file has extra stream data.
3. The summary header says "home PC benchmark" wherever it runs.
4. Parallel segments gave no gain here (116 s at three at a time, 118 s one at a time), so the setting needs to follow the processor allocation.
