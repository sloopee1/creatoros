#!/bin/bash
# CreatorOS Phase 0 benchmark: render ONE timeline segment. Test code, not product code.
# Usage: seg.sh <index>   (settings arrive through exported variables from run.sh)
# Skips a segment that already has its .ok marker, so a killed pass can resume.
i=$1
name=$(printf 'seg_%03d' "$i")
out="$SEGDIR/$name.mp4"
if [ -f "$SEGDIR/$name.ok" ] && [ -s "$out" ]; then
  echo "$i skip 0" >> "$SEGDIR/render.log"
  exit 0
fi
nsrc=$(wc -l < "$WORK/sources.lst")
line=$(( (i + SEED) % nsrc + 1 ))
src=$(sed -n "${line}p" "$WORK/sources.lst" | cut -d'|' -f1)
dur=$(sed -n "${line}p" "$WORK/sources.lst" | cut -d'|' -f2)
# deterministic start point inside the source, away from the first and last 20 s
span=$(( dur - SEGDUR - 40 )); [ "$span" -lt 1 ] && span=1
start=$(( 20 + (i * 37 + SEED * 101) % span ))
zw=$(( W * 11 / 10 / 2 * 2 )); zh=$(( H * 11 / 10 / 2 * 2 ))
bar=$(( H * 15 / 100 )); ow=$(( W * 30 / 100 / 2 * 2 )); oh=$(( H * 8 / 100 / 2 * 2 ))
ox=$(( W * 3 / 100 )); oy=$(( H - bar + (bar - oh) / 2 ))
e=$(( SEGDUR - 1 ))
fc="[0:v]fps=${FPS},scale=${zw}:${zh}:flags=bicubic,crop=${W}:${H}:x='(in_w-out_w)/2*(1+sin(t/3+${i}))':y='(in_h-out_h)/2',eq=contrast=1.05:saturation=${SAT:-1.08},drawbox=x=0:y=ih-${bar}:w=iw:h=${bar}:color=black@0.45:t=fill[bg];[1:v]format=rgba[ov];[bg][ov]overlay=x=${ox}:y=${oy}:enable='between(t,1,${e})':shortest=1,format=yuv420p[v]"
if [ "$VPATH" = "nvenc" ]; then
  enc="-c:v h264_nvenc -preset p5 -rc vbr -cq 19 -b:v 0 -maxrate 16M -bufsize 32M -g 48 -bf 2"
else
  enc="-c:v libx264 -preset veryfast -crf 18 -g 48 -bf 2"
fi
t0=$(date +%s.%N)
ffmpeg -hide_banner -loglevel error -nostdin -y $HWDEC -ss "$start" -t "$SEGDUR" -i "$src" \
  -f lavfi -i "color=c=0x1e90ff@0.85:s=${ow}x${oh}:r=${FPS}" \
  -filter_complex "$fc" -map "[v]" -an -t "$SEGDUR" $enc "$SEGDIR/$name.tmp.mp4" 2>> "$SEGDIR/errors.log"
rc=$?
t1=$(date +%s.%N)
if [ $rc -eq 0 ] && [ -s "$SEGDIR/$name.tmp.mp4" ]; then
  mv "$SEGDIR/$name.tmp.mp4" "$out" && touch "$SEGDIR/$name.ok"
  echo "$i rendered $(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.2f", b-a}')" >> "$SEGDIR/render.log"
else
  echo "$i FAILED rc=$rc src=$src start=$start" >> "$SEGDIR/render.log"
  exit 1
fi
