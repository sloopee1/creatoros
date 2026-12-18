#!/bin/bash
# start|stop|kill the isolated test Postgres (port 5433, data in /home/pgtest/data)
# restore-start: the separate server restores go to (port 5434, data in /home/pgtest/restore)
PGB=/usr/lib/postgresql/16/bin
case "$1" in
  start) su pgtest -c "$PGB/pg_ctl -D /home/pgtest/data -o '-p 5433 -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp' -l /home/pgtest/pg.log -w start" >/dev/null && echo "pg started";;
  stop)  su pgtest -c "$PGB/pg_ctl -D /home/pgtest/data -m fast -w stop" >/dev/null && echo "pg stopped (fast)";;
  restore-start) su pgtest -c "$PGB/pg_ctl -D /home/pgtest/restore -o '-p 5434 -c listen_addresses=127.0.0.1 -c unix_socket_directories=/tmp' -l /home/pgtest/restore.log -w start" >/dev/null && echo "restore target started (5434)";;
  kill)  su pgtest -c "$PGB/pg_ctl -D /home/pgtest/data -m immediate -w stop" >/dev/null && echo "pg stopped (immediate, simulates crash)";;
esac
