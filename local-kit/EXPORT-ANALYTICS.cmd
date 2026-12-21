@echo off
rem Copies CreatorOS's YouTube figures into analytics-export.txt in this folder, so Claude can read them.
rem Read-only: it changes nothing, and exports no tokens, passwords or keys.
cd /d "%~dp0"
set Q=docker compose exec -T db psql -U postgres -d creatoros -P pager=off
(
echo === channels
%Q% -c "select id, name from channel order by name"
echo === fetch runs
%Q% -c "select c.name, r.kind, r.status, r.counts, r.unavailable, r.error, r.created_at from ingest_run r left join channel c on c.id = r.channel_id order by r.created_at desc limit 20"
echo === impressions report files
%Q% -c "select c.name, j.status, j.created_at as switched_on, f.start_time, f.end_time, f.rows_stored, f.rows_skipped, f.created_at from reach_job j join channel c on c.id = j.channel_id left join reach_report f on f.reach_job_id = j.id order by f.start_time"
echo === published videos
%Q% -c "select c.name, p.yt_video_id, p.published_at, p.method from publication p join channel c on c.id = p.channel_id order by p.published_at"
echo === figures by video and day
%Q% -c "select c.name, m.yt_video_id, m.metric, m.dimension, m.dim_value, m.grain, m.period_start, m.period_end, m.value, m.provisional, m.source from metric_value m join channel c on c.id = m.channel_id where not m.is_sample order by c.name, m.yt_video_id, m.metric, m.period_start, m.dimension, m.dim_value"
) > analytics-export.txt 2>&1
echo Saved analytics-export.txt. Tell Claude it is there.
pause
