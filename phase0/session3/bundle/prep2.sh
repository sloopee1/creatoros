#!/bin/bash
# Session 3b: open-licence film audio and subtitles for the speech-detector sweep (Tears of Steel, Big Buck Bunny).
set -u; mkdir -p /w/dl /w/audio; cd /w/dl
for u in https://download.blender.org/demo/movies/ToS/tears_of_steel_1080p.mov.zip https://download.blender.org/peach/bigbuckbunny_movies/big_buck_bunny_1080p_h264.mov.zip; do curl -sSL -A Mozilla/5.0 -O "$u" || echo "FAIL $u"; done
for z in *.zip; do unzip -o -q "$z"; done
for k in tos bbb; do
  case $k in tos) f=$(find /w/dl -name 'tears_of_steel_1080p.mov'|head -1);; bbb) f=$(find /w/dl -name 'big_buck_bunny_1080p_h264.mov'|head -1);; esac
  ffmpeg -hide_banner -loglevel error -nostdin -y -i "$f" -map 0:a:0 -vn -ac 1 -ar 16000 -c:a pcm_s16le /w/audio/$k.wav && echo "audio $k ok"
done
curl -sL -A Mozilla/5.0 https://download.blender.org/demo/movies/ToS/subtitles/ | grep -o 'href="[^"]*"' | cut -d'"' -f2 > subs.lst
s=$(grep -i -E '(^|[^a-z])en\.srt$' subs.lst | head -1)
[ -n "$s" ] && curl -sSL -A Mozilla/5.0 -o /w/tos_en.srt "https://download.blender.org/demo/movies/ToS/subtitles/$s"
ls -la /w/tos_en.srt /w/audio; rm -rf /w/dl; echo PREP2_DONE
