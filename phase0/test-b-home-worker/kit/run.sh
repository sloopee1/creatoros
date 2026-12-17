#!/bin/bash
# CreatorOS Phase 0, tests B and F: home PC benchmark. Test code, not product code.
# Runs inside the video tool container. Reads sources read-only from /src.
# Works in /work (inside the container, removed when the container exits).
# Writes only small result files to /out.
#
# What it measures (no AI models; those are separate tests):
#   ingest      copy + checksum of the source files
#   index       shot detection + one thumbnail per shot + 540p proxy + 16 kHz audio
#   segments    render a timeline of 10 s segments (pan, colour, bar, overlay graphic)
#   audio_master narration loudness-normalised and encoded once
#   final_copy  join segments without re-encoding + the audio master
#   final_reenc join segments with a full re-encode + the audio master
#   single      the same timeline rendered one segment at a time
#   two_jobs    two timelines rendered at the same time
#   change_one  re-render one changed segment, then re-join
#   resume      kill a render part-way, then resume it
MODE=${MODE:-full}
OUT=${OUT:-/out}; WORK=${WORK:-/work}; SRC=${SRC:-/src}; KIT=${KIT:-/kit}
NARR=${NARR:-/in/narration.wav}
if [ "$MODE" = "dry" ]; then
  : "${NSEG:=6}" "${SEGDUR:=4}" "${INDEX_SECS:=60}" "${REPEAT:=1}"
else
  : "${NSEG:=90}" "${SEGDUR:=10}" "${INDEX_SECS:=3600}" "${REPEAT:=3}"
fi
: "${W:=1920}" "${H:=1080}" "${PAR:=3}" "${TEMP_LIMIT:=86}" "${MIN_FREE_GB:=8}"
FPS=24000/1001
TOTAL=$(( NSEG * SEGDUR ))
export WORK W H FPS SEGDUR KIT
mkdir -p "$OUT" "$WORK/src" "$OUT/frames"
T=$OUT/timings.csv; C=$OUT/checks.csv; F=$OUT/failures.log
echo "stage,variant,rep,wall_s,footage_s,speed_x,status,note" > "$T"
echo "check,result,detail" > "$C"
: > "$F"; echo "start" > "$WORK/phase"

now() { date +%s.%N; }
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/progress.txt"; }
phase() { echo "$1" > "$WORK/phase"; }
rec() { # stage variant rep wall footage status note
  local sp; sp=$(awk -v w="$4" -v f="$5" 'BEGIN{ if (w>0 && f>0) printf "%.2f", f/w; else printf "" }')
  echo "$1,$2,$3,$(printf '%.2f' "$4"),$5,$sp,$6,$7" >> "$T"
  log "$1 $2 #$3: ${4%.*} s for $5 s of video (${sp}x) $6 $7"
}
check() { echo "$1,$2,$3" >> "$C"; log "CHECK $1: $2 $3"; }
fail() { echo "[$(date +%H:%M:%S)] $*" >> "$F"; log "FAILURE: $*"; }
timed() { # stage variant rep footage note -- command...
  local st=$1 va=$2 rp=$3 fo=$4 nt=$5; shift 5
  phase "$st/$va/$rp"; local t0 t1 rc; t0=$(now); "$@"; rc=$?; t1=$(now)
  local w; w=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", b-a}')
  if [ $rc -eq 0 ]; then rec "$st" "$va" "$rp" "$w" "$fo" ok "$nt"; else rec "$st" "$va" "$rp" "$w" "$fo" FAILED "$nt"; fail "$st $va #$rp exit $rc"; fi
  LASTWALL=$w; return $rc
}
dur_f() { # duration in seconds (float)
  if command -v ffprobe >/dev/null 2>&1; then
    ffprobe -v error -show_entries format=duration -of csv=p=0 "$1" 2>/dev/null
  else
    ffmpeg -hide_banner -i "$1" 2>&1 | sed -n 's/.*Duration: \([0-9]*\):\([0-9]*\):\([0-9.]*\).*/\1 \2 \3/p' | awk '{print $1*3600+$2*60+$3}'
  fi
}
finish() { # status
  phase "done"; summary "$1"; echo "$1 $(date '+%F %T')" > "$OUT/DONE"
  [ -n "$MONPID" ] && kill "$MONPID" 2>/dev/null
  log "Finished: $1"; exit 0
}
abort_check() { if [ -f "$OUT/ABORT" ]; then fail "aborted: $(cat "$OUT/ABORT")"; finish ABORTED; fi; }
free_check() {
  local g; g=$(df -Pk "$WORK" | awk 'NR==2{printf "%d", $4/1048576}')
  if [ "$MODE" != "dry" ] && [ "$g" -lt "$MIN_FREE_GB" ]; then echo "disk: only ${g} GB free in the work area" > "$OUT/ABORT"; abort_check; fi
}
kill_ffmpeg() { local p; for p in /proc/[0-9]*; do [ "$(cat "$p/comm" 2>/dev/null)" = "ffmpeg" ] && kill -TERM "${p#/proc/}" 2>/dev/null; done; }
stats3() { sort -n | awk '{a[NR]=$1} END{ if (NR) printf "%s / %s / %s", a[1], a[int((NR+1)/2)], a[NR]; else printf "none" }'; }

summary() {
  local S=$OUT/SUMMARY.txt
  {
    echo "CreatorOS Phase 0 home PC benchmark. Mode: $MODE. Status: $1. Written $(date '+%F %T') (container clock, UTC)."
    echo "Timeline: $NSEG segments x $SEGDUR s = $TOTAL s at ${W}x${H}. Index sample: $INDEX_FOOT s. Repeats: $REPEAT. Parallel segments: $PAR. Paths: $PATHS."
    echo
    echo "stage | variant | runs | wall seconds min / median / max | speed (x real time) min / median / max"
    awk -F, 'NR>1{print $1","$2}' "$T" | sort -u | while IFS=, read -r st va; do
      n=$(awk -F, -v s="$st" -v v="$va" 'NR>1 && $1==s && $2==v' "$T" | wc -l)
      w=$(awk -F, -v s="$st" -v v="$va" 'NR>1 && $1==s && $2==v {print $4}' "$T" | stats3)
      x=$(awk -F, -v s="$st" -v v="$va" 'NR>1 && $1==s && $2==v && $6!="" {print $6}' "$T" | stats3)
      echo "$st | $va | $n | $w | $x"
    done
    echo
    echo "Card and system, by stage (from monitor.csv, one sample every 5 s):"
    echo "stage | samples | card load avg % | card load max % | card memory max MiB | card temp max C | card power max W | load avg max | free RAM min MB"
    awk -F, 'NR>1{ split($2,p,"/"); k=p[1]; n[k]++; if($3!=""){u[k]+=$3; un[k]++; if($3>um[k])um[k]=$3; if($4>mm[k])mm[k]=$4; if($5>tm[k])tm[k]=$5; if($6>pm[k])pm[k]=$6}
         if($7>lm[k])lm[k]=$7; if(!(k in rm) || $8<rm[k])rm[k]=$8 }
       END{ for(k in n) printf "%s | %d | %s | %s | %s | %s | %s | %s | %s\n", k, n[k], (un[k]? sprintf("%.0f",u[k]/un[k]):"n/a"), um[k], mm[k], tm[k], pm[k], lm[k], rm[k] }' "$OUT/monitor.csv" 2>/dev/null | sort
    echo
    echo "Checks:"; cat "$C"
    echo
    echo "Failures: $(wc -l < "$F")"; cat "$F"
  } > "$S" 2>&1
}

# ---------- monitor (every 5 s) ----------
echo "time,phase,gpu_util_pct,gpu_mem_mib,gpu_temp_c,gpu_power_w,load1,mem_avail_mb" > "$OUT/monitor.csv"
HAVE_SMI=0; nvidia-smi >/dev/null 2>&1 && HAVE_SMI=1
(
  while :; do
    g=",,,"
    if [ $HAVE_SMI -eq 1 ]; then
      g=$(nvidia-smi --query-gpu=utilization.gpu,memory.used,temperature.gpu,power.draw --format=csv,noheader,nounits 2>/dev/null | head -1 | tr -d ' ')
      t=$(echo "$g" | cut -d, -f3)
      case "$t" in ''|*[!0-9]*) ;; *) if [ "$t" -ge "$TEMP_LIMIT" ] && [ ! -f "$OUT/ABORT" ]; then echo "thermal: card reached ${t} C (limit ${TEMP_LIMIT} C)" > "$OUT/ABORT"; kill_ffmpeg; fi ;; esac
    fi
    echo "$(date +%T),$(cat "$WORK/phase" 2>/dev/null),$g,$(cut -d' ' -f1 /proc/loadavg),$(awk '/MemAvailable/{printf "%d", $2/1024}' /proc/meminfo)" >> "$OUT/monitor.csv"
    sleep 5
  done
) &
MONPID=$!

# ---------- 0. environment ----------
log "Benchmark started. Mode $MODE."
{
  echo "== date (container, UTC)"; date
  echo "== kernel"; uname -r
  echo "== cpus"; nproc
  echo "== memory (MB)"; free -m 2>/dev/null || cat /proc/meminfo | head -3
  echo "== work disk"; df -h "$WORK"
  echo "== ffmpeg"; ffmpeg -version | head -1
  echo "== encoders"; ffmpeg -hide_banner -encoders 2>/dev/null | grep -E 'nvenc|libx264 '
  echo "== hwaccels"; ffmpeg -hide_banner -hwaccels 2>/dev/null | tr '\n' ' '; echo
  echo "== nvidia-smi"; nvidia-smi 2>&1
  echo "== settings"; echo "MODE=$MODE NSEG=$NSEG SEGDUR=$SEGDUR INDEX_SECS=$INDEX_SECS REPEAT=$REPEAT W=$W H=$H PAR=$PAR TEMP_LIMIT=$TEMP_LIMIT"
} > "$OUT/env.txt" 2>&1
if [ -z "$PATHS" ]; then
  PATHS="x264"
  if [ $HAVE_SMI -eq 1 ] && ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_nvenc; then
    if ffmpeg -hide_banner -loglevel error -f lavfi -i testsrc2=size=640x360:rate=24 -t 1 -c:v h264_nvenc -f null - 2>> "$OUT/env.txt"; then PATHS="nvenc x264"; else fail "card encoder present but failed its self-test; running processor path only"; fi
  fi
fi
PRIMARY=${PATHS%% *}
VFR="-vsync vfr"; ffmpeg -hide_banner -h full 2>/dev/null | grep -q -- '-fps_mode' && VFR="-fps_mode vfr"
log "Paths: $PATHS. Primary: $PRIMARY."

# ---------- 1. ingest ----------
phase "ingest/copy/1"
: > "$WORK/sources.lst"; echo "file,codec,width,height,duration_s,bytes" > "$OUT/sources.csv"
bytes=0; t0=$(now)
for f in "$SRC"/*.mp4; do [ -f "$f" ] || continue; cp -- "$f" "$WORK/src/" || fail "copy $f"; done
t1=$(now)
tot=0
for f in "$WORK/src"/*.mp4; do
  [ -f "$f" ] || continue
  d=$(dur_f "$f"); di=${d%.*}; [ -z "$di" ] && { fail "no duration for $f"; continue; }
  b=$(stat -c %s "$f"); bytes=$(( bytes + b )); tot=$(( tot + di ))
  meta=$(ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,width,height -of csv=p=0 "$f" 2>/dev/null)
  echo "$f|$di" >> "$WORK/sources.lst"
  echo "$(basename "$f"),${meta:-,,},$d,$b" >> "$OUT/sources.csv"
done
NSRC=$(wc -l < "$WORK/sources.lst")
[ "$NSRC" -lt 1 ] && { echo "no source files found in $SRC" > "$OUT/ABORT"; abort_check; }
w=$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", b-a}')
rec ingest copy 1 "$w" "$tot" ok "$NSRC files $(( bytes / 1048576 )) MB $(awk -v b="$bytes" -v w="$w" 'BEGIN{ if (w>0) printf "%.0f MB/s", b/1048576/w }')"
phase "ingest/checksum/1"; t0=$(now)
( cd "$WORK/src" && sha256sum -- *.mp4 > "$OUT/sources.sha256" ); t1=$(now)
rec ingest checksum 1 "$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", b-a}')" "$tot" ok ""
abort_check

# index list: files in order until INDEX_SECS of footage is reached
: > "$WORK/index.lst"; acc=0
ORDER=${INDEX_ORDER:-}
if [ -n "$ORDER" ]; then for n in $ORDER; do grep -F "/$n|" "$WORK/sources.lst"; done > "$WORK/order.lst"; fi
[ -s "$WORK/order.lst" ] || cp "$WORK/sources.lst" "$WORK/order.lst"
while IFS='|' read -r p d; do
  [ "$acc" -ge "$INDEX_SECS" ] && break
  use=$d; [ $(( acc + use )) -gt "$INDEX_SECS" ] && use=$(( INDEX_SECS - acc ))
  echo "$p|$use" >> "$WORK/index.lst"; acc=$(( acc + use ))
done < "$WORK/order.lst"
INDEX_FOOT=$acc

# ---------- 2. index ----------
index_pass() { # variant rep
  local va=$1 rp=$2 hw="" penc d base rc=0
  case "$va" in
    cpu_nvenc) penc="-c:v h264_nvenc -preset p4 -rc vbr -cq 28 -b:v 0 -maxrate 2M -bufsize 4M" ;;
    gpu_nvenc) hw="-hwaccel cuda"; penc="-c:v h264_nvenc -preset p4 -rc vbr -cq 28 -b:v 0 -maxrate 2M -bufsize 4M" ;;
    *)         penc="-c:v libx264 -preset veryfast -crf 28" ;;
  esac
  while IFS='|' read -r p use; do
    base=$(basename "$p" .mp4); d="$WORK/index/${va}_$rp/x_$base"; mkdir -p "$d/thumbs"
    ffmpeg -hide_banner -nostdin -nostats -y $hw -t "$use" -i "$p" \
      -filter_complex "[0:v]split=2[a][b];[a]scale=320:-2,select='eq(n,0)+gt(scene,0.30)',showinfo[th];[b]scale=-2:540[px]" \
      -map "[th]" $VFR -q:v 5 "$d/thumbs/%06d.jpg" \
      -map "[px]" -map 0:a:0? $penc -pix_fmt yuv420p -c:a aac -b:a 96k "$d/proxy.mp4" \
      -map 0:a:0? -vn -ac 1 -ar 16000 -c:a pcm_s16le "$d/audio.wav" 2> "$d/ffmpeg.log" || { rc=1; tail -3 "$d/ffmpeg.log" >> "$F"; }
    grep 'Parsed_showinfo' "$d/ffmpeg.log" | sed -n 's/.*pts_time:\([0-9.]*\).*/\1/p' > "$d/shots.csv"
    grep -v 'Parsed_showinfo' "$d/ffmpeg.log" | tail -40 > "$d/ffmpeg_tail.log"; rm -f "$d/ffmpeg.log"
  done < "$WORK/index.lst"
  return $rc
}
index_run() { # variant rep
  local va=$1 rp=$2 dir="$WORK/index/${1}_$2"
  timed index "$va" "$rp" "$INDEX_FOOT" "" index_pass "$va" "$rp"
  local shots kb th px au
  shots=$(cat "$dir"/x_*/shots.csv 2>/dev/null | wc -l)
  kb=$(du -sk "$dir" | cut -f1); th=$(du -sck "$dir"/x_*/thumbs | tail -1 | cut -f1)
  px=$(du -ck "$dir"/x_*/proxy.mp4 2>/dev/null | tail -1 | cut -f1); au=$(du -ck "$dir"/x_*/audio.wav 2>/dev/null | tail -1 | cut -f1)
  echo "$va,$rp,$INDEX_FOOT,$shots,$kb,$th,$px,$au" >> "$OUT/index_sizes.csv"
  if [ ! -d "$OUT/index_sample" ]; then
    mkdir -p "$OUT/index_sample"; for x in "$dir"/x_*; do b=$(basename "$x"); cp "$x/shots.csv" "$OUT/index_sample/${b}_shots.csv"; cp "$x/ffmpeg_tail.log" "$OUT/index_sample/${b}_log.txt"
      ls "$x/thumbs" | head -400 | awk 'NR%100==1' | while read -r j; do cp "$x/thumbs/$j" "$OUT/index_sample/${b}_$j"; done; done
  fi
  rm -rf "$dir"
}
echo "variant,rep,footage_s,shots,index_kb,thumbs_kb,proxy_kb,audio_kb" > "$OUT/index_sizes.csv"
log "Index: $INDEX_FOOT s of footage from $(wc -l < "$WORK/index.lst") file(s)."
free_check
case " $PATHS " in
  *" nvenc "*) for r in $(seq 1 "$REPEAT"); do index_run cpu_nvenc "$r"; abort_check; done
               index_run gpu_nvenc 1; abort_check; index_run cpu_x264 1; abort_check ;;
  *)           for r in $(seq 1 "$REPEAT"); do index_run cpu_x264 "$r"; abort_check; done ;;
esac

# ---------- render helpers ----------
if [ ! -f "$NARR" ]; then
  NARR="$WORK/narration.wav"; ffmpeg -hide_banner -loglevel error -y -f lavfi -i "sine=frequency=220:sample_rate=48000" -t "$TOTAL" "$NARR"
  check narration_file substitute "no narration file was mounted, a test tone was used"
fi
render_pass() { # path par seed segdir
  export VPATH=$1 SEED=$3 SEGDIR=$4 HWDEC=""
  mkdir -p "$SEGDIR"; rm -f "$SEGDIR"/*.tmp.mp4
  seq 0 $(( NSEG - 1 )) | xargs -P "$2" -I{} bash "$KIT/seg.sh" {}
  [ "$(ls "$SEGDIR"/*.ok 2>/dev/null | wc -l)" -eq "$NSEG" ]
}
concat_list() { : > "$1/list.txt"; for i in $(seq 0 $(( NSEG - 1 ))); do printf "file '%s/seg_%03d.mp4'\n" "$1" "$i" >> "$1/list.txt"; done; }
audio_master() { ffmpeg -hide_banner -loglevel error -nostdin -y -i "$NARR" -t "$TOTAL" -af loudnorm=I=-14:TP=-1.5:LRA=11 -ar 48000 -c:a aac -b:a 192k "$WORK/audio_master.m4a" 2>> "$F"; }
AUD="-c:a copy"
final_copy() { # segdir out
  concat_list "$1"
  ffmpeg -hide_banner -loglevel error -nostdin -y -f concat -safe 0 -i "$1/list.txt" -i "$WORK/audio_master.m4a" -map 0:v -map 1:a -c:v copy $AUD -t "$TOTAL" -movflags +faststart "$2" 2>> "$F"
}
final_reenc() { # segdir out path
  concat_list "$1"; local enc="-c:v libx264 -preset medium -crf 19"
  [ "$3" = "nvenc" ] && enc="-c:v h264_nvenc -preset p6 -rc vbr -cq 20 -b:v 0 -maxrate 12M -bufsize 24M"
  ffmpeg -hide_banner -loglevel error -nostdin -y -f concat -safe 0 -i "$1/list.txt" -i "$WORK/audio_master.m4a" -map 0:v -map 1:a $enc -pix_fmt yuv420p $AUD -t "$TOTAL" -movflags +faststart "$2" 2>> "$F"
}
verify() { # label file full_decode(0/1)
  local d ok=PASS; d=$(dur_f "$2")
  awk -v d="$d" -v t="$TOTAL" 'BEGIN{ exit !(d!="" && d>t-1.0 && d<t+1.0) }' || ok=FAIL
  local det="duration ${d}s expected ${TOTAL}s, $(( $(stat -c %s "$2" 2>/dev/null || echo 0) / 1048576 )) MB, sha256 $(sha256sum "$2" 2>/dev/null | cut -c1-16)"
  if [ "$3" = "1" ]; then local e; e=$(ffmpeg -v error -nostdin -i "$2" -f null - 2>&1 | wc -l); det="$det, decode errors $e"; [ "$e" -gt 0 ] && ok=FAIL; fi
  check "$1" "$ok" "$det"; [ "$ok" = PASS ] || fail "verify $1"
}
grab_frames() { # label file
  for pct in 10 35 60 85; do
    ffmpeg -hide_banner -loglevel error -nostdin -y -ss $(( TOTAL * pct / 100 )) -i "$2" -frames:v 1 -vf scale=960:-2 -q:v 4 "$OUT/frames/${1}_${pct}.jpg" 2>> "$F"
  done
}

# ---------- 3. render, three repeats per path ----------
echo "path,rep,segments_kb,final_copy_kb,final_reenc_kb" > "$OUT/render_sizes.csv"
for r in $(seq 1 "$REPEAT"); do timed audio_master loudnorm_aac "$r" "$TOTAL" "" audio_master; done
KEEP=""
for r in $(seq 1 "$REPEAT"); do
  for p in $PATHS; do
    free_check; sd="$WORK/render/${p}_r$r"
    timed segments "$p" "$r" "$TOTAL" "par=$PAR" render_pass "$p" "$PAR" 0 "$sd" || { tail -5 "$sd/errors.log" >> "$F" 2>/dev/null; }
    abort_check
    if [ "$(ls "$sd"/*.ok 2>/dev/null | wc -l)" -eq "$NSEG" ]; then
      timed final_copy "$p" "$r" "$TOTAL" "" final_copy "$sd" "$WORK/final_copy.mp4"
      full=0; [ "$r" = "1" ] && full=1
      verify "final_copy_${p}_r$r" "$WORK/final_copy.mp4" "$full"
      [ "$r" = "1" ] && grab_frames "$p" "$WORK/final_copy.mp4"
      timed final_reenc "$p" "$r" "$TOTAL" "" final_reenc "$sd" "$WORK/final_reenc.mp4" "$p"
      verify "final_reenc_${p}_r$r" "$WORK/final_reenc.mp4" "$full"
      echo "$p,$r,$(du -sk "$sd" | cut -f1),$(du -k "$WORK/final_copy.mp4" | cut -f1),$(du -k "$WORK/final_reenc.mp4" | cut -f1)" >> "$OUT/render_sizes.csv"
      rm -f "$WORK/final_copy.mp4" "$WORK/final_reenc.mp4"
    else
      check "segments_${p}_r$r" FAIL "only $(ls "$sd"/*.ok 2>/dev/null | wc -l) of $NSEG segments rendered"
    fi
    if [ "$p" = "$PRIMARY" ] && [ "$r" = "$REPEAT" ]; then KEEP=$sd; else rm -rf "$sd"; fi
    abort_check
  done
done

# ---------- 4. one segment at a time ----------
free_check; sd="$WORK/render/single"
timed single "$PRIMARY" 1 "$TOTAL" "par=1" render_pass "$PRIMARY" 1 7 "$sd"; rm -rf "$sd"; abort_check

# ---------- 5. two jobs at once ----------
free_check; phase "two_jobs/$PRIMARY/1"; t0=$(now)
( render_pass "$PRIMARY" "$PAR" 11 "$WORK/render/conc_a" ) & pa=$!
( render_pass "$PRIMARY" "$PAR" 12 "$WORK/render/conc_b" ) & pb=$!
wait $pa; ra=$?; wait $pb; rb=$?; t1=$(now)
st=ok; [ $ra -eq 0 ] && [ $rb -eq 0 ] || { st=FAILED; fail "two_jobs exit $ra $rb"; }
rec two_jobs "$PRIMARY" 1 "$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", b-a}')" $(( TOTAL * 2 )) "$st" "2 jobs x par=$PAR"
rm -rf "$WORK/render/conc_a" "$WORK/render/conc_b"; abort_check

# ---------- 6. change one segment, re-join ----------
if [ -n "$KEEP" ] && [ "$(ls "$KEEP"/*.ok 2>/dev/null | wc -l)" -eq "$NSEG" ]; then
  export VPATH=$PRIMARY SEED=0 SEGDIR=$KEEP HWDEC="" SAT=1.30
  n=0
  for k in $(( NSEG / 18 )) $(( NSEG * 4 / 9 )) $(( NSEG * 6 / 7 )); do
    n=$(( n + 1 )); nm=$(printf 'seg_%03d' "$k"); rm -f "$KEEP/$nm.ok" "$KEEP/$nm.mp4"
    timed change_one_render "$PRIMARY" "$n" "$SEGDUR" "segment $k" bash "$KIT/seg.sh" "$k"
    timed change_one_rejoin "$PRIMARY" "$n" "$TOTAL" "" final_copy "$KEEP" "$WORK/final_change.mp4"
    verify "change_one_$n" "$WORK/final_change.mp4" 0; rm -f "$WORK/final_change.mp4"
  done
  unset SAT
else
  check change_one SKIPPED "no complete render was available"
fi
[ -n "$KEEP" ] && rm -rf "$KEEP"; abort_check

# ---------- 7. kill part-way, resume ----------
free_check; sd="$WORK/render/resume"; phase "resume/$PRIMARY/kill"
set -m
( render_pass "$PRIMARY" "$PAR" 21 "$sd" ) & kp=$!
set +m
target=$(( NSEG * 4 / 10 )); [ "$target" -lt 1 ] && target=1
while kill -0 $kp 2>/dev/null && [ "$(ls "$sd"/*.ok 2>/dev/null | wc -l)" -lt "$target" ]; do sleep 0.3; done
kill -TERM -- -$kp 2>/dev/null; sleep 2; kill -KILL -- -$kp 2>/dev/null; wait $kp 2>/dev/null
done_before=$(ls "$sd"/*.ok 2>/dev/null | wc -l); partial=$(ls "$sd"/*.tmp.mp4 2>/dev/null | wc -l)
( cd "$sd" && for o in seg_*.ok; do [ -f "$o" ] && sha256sum "${o%.ok}.mp4"; done > before.sha )
echo "RESUME" >> "$sd/render.log"
timed resume "$PRIMARY" 1 $(( (NSEG - done_before) * SEGDUR )) "killed after $done_before of $NSEG, $partial partial file(s) discarded" render_pass "$PRIMARY" "$PAR" 21 "$sd"
redo=$(sed -n '/^RESUME$/,$p' "$sd/render.log" | grep -c ' rendered '); skip=$(sed -n '/^RESUME$/,$p' "$sd/render.log" | grep -c ' skip ')
same=FAIL; ( cd "$sd" && sha256sum -c before.sha >/dev/null 2>&1 ) && same=PASS
res=PASS; [ "$done_before" -ge 1 ] && [ "$done_before" -lt "$NSEG" ] && [ "$redo" -eq $(( NSEG - done_before )) ] && [ "$skip" -eq "$done_before" ] && [ "$same" = PASS ] && [ "$(ls "$sd"/*.ok | wc -l)" -eq "$NSEG" ] || res=FAIL
check resume "$res" "finished before kill $done_before, skipped on resume $skip, rendered on resume $redo, total $NSEG, finished files unchanged $same"
[ "$res" = PASS ] || fail "resume check"
if [ "$res" = PASS ]; then final_copy "$sd" "$WORK/final_resume.mp4" && verify final_after_resume "$WORK/final_resume.mp4" 1; fi
rm -rf "$sd" "$WORK/final_resume.mp4"

# ---------- 8. done ----------
if [ -s "$F" ]; then finish "COMPLETED_WITH_FAILURES"; else finish "COMPLETED"; fi
