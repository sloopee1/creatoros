#!/bin/bash
# CreatorOS Phase 0, model test on a rented card: fetch open-licence films, cut audio and one frame per shot.
# Test code, not product code.
set -u
mkdir -p /w/dl /w/audio /w/frames /w/out
export DEBIAN_FRONTEND=noninteractive
(apt-get update -qq && apt-get install -y -qq --no-install-recommends ffmpeg unzip curl ca-certificates) > /w/apt.log 2>&1
echo "APT_RC=$?"
VFR="-vsync vfr"; ffmpeg -hide_banner -h full 2>/dev/null | grep -q -- '-fps_mode' && VFR="-fps_mode vfr"
cd /w/dl
for u in https://download.blender.org/demo/movies/ToS/tears_of_steel_1080p.mov.zip https://download.blender.org/peach/bigbuckbunny_movies/big_buck_bunny_1080p_h264.mov.zip https://download.blender.org/durian/movies/Sintel.2010.1080p.mkv.zip; do
  curl -sSL -A Mozilla/5.0 -O "$u" || echo "FAIL $u"
done
for z in *.zip; do unzip -o -q "$z"; done
declare -A F
F[tos]=$(find /w/dl -name 'tears_of_steel_1080p.mov' | head -1)
F[bbb]=$(find /w/dl -name 'big_buck_bunny_1080p_h264.mov' | head -1)
F[sintel]=$(find /w/dl -name 'Sintel.2010.1080p.mkv' | head -1)
for k in tos bbb sintel; do
  f=${F[$k]}; [ -f "$f" ] || { echo "MISSING $k"; continue; }
  ffmpeg -hide_banner -loglevel error -nostdin -y -i "$f" -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le /w/audio/$k.wav
  mkdir -p /w/frames/$k
  t0=$(date +%s)
  ffmpeg -hide_banner -nostdin -nostats -y -i "$f" -vf "select='eq(n,0)+gt(scene,0.30)',showinfo,scale=768:-2" $VFR -q:v 3 /w/frames/$k/%06d.jpg 2> /w/frames/$k.log
  grep Parsed_showinfo /w/frames/$k.log | sed -n 's/.*pts_time:\([0-9.]*\).*/\1/p' > /w/frames/$k.times
  rm -f /w/frames/$k.log
  ffmpeg -hide_banner -nostdin -nostats -i /w/frames/$k/%06d.jpg -vf "signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=/w/frames/$k.yavg.raw" -f null - 2>/dev/null
  grep -o 'YAVG=[0-9.]*' /w/frames/$k.yavg.raw | cut -d= -f2 > /w/frames/$k.yavg
  echo "$k frames=$(ls /w/frames/$k | wc -l) yavg=$(wc -l < /w/frames/$k.yavg) audio_bytes=$(stat -c %s /w/audio/$k.wav) shot_pass_s=$(( $(date +%s) - t0 ))"
done
cd /w/dl
curl -sL -A Mozilla/5.0 https://download.blender.org/demo/movies/ToS/subtitles/ | grep -o 'href="[^"]*"' | cut -d'"' -f2 > subs.lst
echo "subtitle files: $(tr '\n' ' ' < subs.lst | cut -c1-300)"
s=$(grep -i -E '(^|[^a-z])en\.srt$' subs.lst | head -1)
if [ -n "$s" ]; then
  curl -sSL -A Mozilla/5.0 -o tos_en_raw "https://download.blender.org/demo/movies/ToS/subtitles/$s"
  case "$s" in
    *.zip) mkdir -p subs && unzip -o -q tos_en_raw -d subs && cp "$(find subs -name '*.srt' | head -1)" /w/tos_en.srt ;;
    *) cp tos_en_raw /w/tos_en.srt ;;
  esac
fi
ls -la /w/tos_en.srt 2>&1
echo "PREP_DONE $(date -u +%T)"
