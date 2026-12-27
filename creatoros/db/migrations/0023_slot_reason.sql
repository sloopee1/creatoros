-- One line saying why a slot's topic was chosen, when the plan file gives one. Adds a column; changes no record.
alter table planned_slot add column why text not null default '';
