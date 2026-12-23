# Linked computers

`t3_environment_links` (or `t3w peer list`) shows the linked computers, for
example `laptop` and `desktop`.

- **Find:** `t3_session_find` searches this computer and every linked computer
  in one call (current, settled and archived sessions across every project);
  omit `computer` unless disambiguating duplicates. Any unreachable computer is
  listed in `unreachable`.
- **Message:** `t3_session_send` takes `to` (exact session name or `threadId`)
  and `message` and delivers across linked computers without naming the
  computer; omit `computer` unless disambiguating duplicates. `delivery` reports
  whether it `started`, `steered`, `queued`, or `restarted` the recipient, and
  the delivered message names the sender session and computer so the recipient
  can reply directly with `t3_session_send`.
- **Fresh worker:** the normal start with the target's `environmentId`. It lands in
  your project's checkout there; without one, nothing starts. Give `projectId`
  only for another project. Keep both unchanged on retries.
- **Fork:** `t3_worker_spawn` with `environment: "LABEL"` and a source session on
  that computer.
- **Manage:** the worker tools work as for local workers. `state: "unreachable"`
  means the computer is offline; its reports wait and arrive when it is back.
  Settle with `t3_thread_organize`, `action: "settle"` and its `environmentId`.
- **Not supported:** a handoff successor on another computer.

## Link two computers

Two links per pair: T3's own, which carries thread actions, and the companions',
which carry worker records, reports and placement. Workers need both, with full
access.

```bash
t3w peer link <ssh-alias> --local-url http://<this computer>.<tailnet>.ts.net:3773 --remote-url http://<that computer>.<tailnet>.ts.net:3773
t3w peer check            # retest the links
t3w peer remove <label>   # stock: t3 environment unlink <environment-id>
node ~/.t3-companion/bin/manage.mjs join <ssh-alias>
```

Plain http is accepted only for a `*.ts.net` name or a loopback address; a
`100.x` address is refused. `t3w peer link` runs `t3w` on the other computer over
SSH and links both directions (stock alone: `t3 pair` there, then `t3 environment
link URL --pairing-code CODE --access full-access` here, and the reverse). A link
grants full control of the other T3 server: after removing one, revoke this
computer's session there under Settings → Sharing & access. Join the companions
from the computer that should be the allocation coordinator; `t3w doctor --only
companion` checks their links.
