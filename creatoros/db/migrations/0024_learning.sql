-- Phase 17: the learning loop. Adds columns and widens one list of allowed words; changes no record.
-- What every lesson must also say: the format it was seen in, its sample, other explanations, how to use it, and when to recheck it.
-- Lessons from before this keep an empty detail and stay readable.
alter table lesson_card add column detail jsonb not null default '{}';
-- A video planned and predicted in Claude's own files, before it is on YouTube.
alter table publication drop constraint publication_source_check;
alter table publication add constraint publication_source_check check (source in ('person', 'control_room', 'youtube_api', 'prediction_file'));
-- One stored prediction for each written line, measure and time, however often the file is read.
create unique index prediction_line on prediction (workspace_id, (evidence->>'line_id'), metric, horizon_hours) where evidence ? 'line_id';
