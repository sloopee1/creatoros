-- Each imported impressions file records what it actually held, so an empty import can be told apart from a file
-- the importer misread. Files imported before this have null size and are downloaded again on the next fetch.
alter table reach_report add column file_bytes integer;
alter table reach_report add column header text;
alter table reach_report add column data_lines integer;
alter table reach_report add column rows_unmatched integer not null default 0;   -- this channel's rows with no figures we know
