#!/bin/sh
# weekly database backup; the newest two are kept
while true; do
  if [ -z "$(find /backups -name 'mining_*.dump' -mtime -7 2>/dev/null)" ]; then
    t=$(date -u +%Y%m%dT%H%MZ)
    for d in mining metabase; do
      pg_dump -Fc -f /backups/$d.tmp $d && mv /backups/$d.tmp /backups/${d}_$t.dump || echo "backup of $d failed"
      ls -t /backups/${d}_*.dump 2>/dev/null | tail -n +3 | xargs -r rm --
    done
  fi
  sleep 21600
done
