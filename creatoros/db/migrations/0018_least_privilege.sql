-- Final audit (Phase 9): the application role keeps DELETE only where CreatorOS code deletes rows: retention of
-- competitor and analytics data, evidence a person removes, import re-runs and pipeline drafts. Everything else was
-- granted DELETE by the generic table set-up and never used; least privilege says take it away. Foreign-key cascades
-- (competitor_stat -> competitor_derived) run with the table owner's rights and are unaffected.
revoke delete on api_token, artefact, asset, calendar_slot, capacity_setting, channel, channel_access, channel_target,
  competitor, competitor_observation, experiment, footage, idea, idea_claim, import_run, ingest_run, membership,
  metric_revision, notification, notification_delivery, notify_destination, production, publication, quota_use, reach_job,
  reach_report, retention_run, review_note, step_run, task, thumbnail_variant, title_variant, treatment_plan,
  treatment_plan_beat, upload_part, upload_session, user_account, user_identity, user_session, worker, workspace,
  youtube_grant
  from creatoros_app;
