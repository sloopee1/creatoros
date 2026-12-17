#!/bin/bash
# Reset the isolated test databases to a clean state and create the task table the lease worker uses.
# Run after ./pg.sh start and before python3 driver.py. Added 17 Dec 2026: the first runs created this by hand.
P="psql -h 127.0.0.1 -p 5433 -U postgres -q"
for d in p0sys p0app; do $P -d postgres -c "drop database if exists $d" -c "create database $d"; done
$P -d p0app -c "create table p0_tasks (id text primary key, secs double precision not null, status text not null default 'queued', lease_owner text, lease_until timestamptz, attempts integer not null default 0, result text)"
echo "reset done"
