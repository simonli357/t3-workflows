#!/bin/bash
# Linux: lets the T3 server run whenever it has work, before the agents' builds. Under a load of 200 its threads
# waited nine times longer for a processor than they worked, so messages arrived late. CPUWeight does not help: it
# counts only inside app.slice. The server needs about half a core; the programs it starts do not inherit this.
# Runs after each start of T3, from ~/.config/systemd/user/t3code.service.d/30-server-first-call.conf:
#   [Service]
#   ExecStartPost=-/usr/bin/systemd-run --user --collect --quiet %h/t3-workflows/release/server-first-call.sh $MAINPID
# Undo: sudo chrt -a -o -p 0 <server pid>
launcher=${1:-$(systemctl --user show -p MainPID --value t3code.service)}
for _ in $(seq 60); do
  for pid in $(pgrep -P "$launcher"); do
    if tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q '/t3 serve'; then
      # The server adds threads while it starts, so again after one and after ten minutes.
      for pause in 0 60 540; do
        sleep $pause
        sudo -n /usr/bin/chrt -a -R -r -p 1 "$pid" || exit 1
      done
      exit
    fi
  done
  sleep 2
done
echo "server-first-call: no T3 server found under $launcher"; exit 1
