# Jobs for Claude Code and Codex (linux)

Files for the `autograph-agents` connector (autograph/connectors/autograph/agents). The hub's tools only add jobs to a
queue; the worker (`autograph-agents.service`, a user unit) runs them one at a time through the root launcher, as a
separate user, under hard limits. Plan and reasons: the owner's "Pi run tool plan" note.

| File | Installed as | Owner, mode |
|---|---|---|
| `autograph-agent-launch` | `/usr/local/sbin/autograph-agent-launch` | root, 755 |
| `autograph-agents.conf` | `/etc/autograph-agents.conf` (fill in OWNER and the pinned versions) | root, 644 |
| `sudoers` | `/etc/sudoers.d/autograph-agents` (fill in OWNER; `visudo -cf` it) | root, 440 |
| `agent-jobs.nft` | `/etc/nftables.d/agent-jobs.nft` (set the DNS addresses) | root, 644 |
| `agent-jobs-firewall.service` | `/etc/systemd/system/` | root, 644 |
| `autograph-agents.service` | `~/.config/systemd/user/` | owner |

One-time setup (as root):

```sh
groupadd --system agent-runs
useradd --system --create-home --home-dir /var/lib/agent --shell /bin/bash --user-group agent && passwd -l agent
chmod 700 /var/lib/agent && usermod -aG agent-runs OWNER        # OWNER reads job folders through the group
install -d -o root -g agent-runs -m 2751 /srv/agent-runs
apt install socat                                               # Claude Code's sandbox needs it
# pinned agents: copy a known-good build to /opt/agents/claude/<version>/claude and /opt/agents/codex/<version>/
systemctl enable --now agent-jobs-firewall.service
```

Then sign the job user in, once: `sudo -iu agent /opt/agents/claude/<version>/claude` (then `/login`) and
`sudo -iu agent env CODEX_HOME=/var/lib/agent/.codex /opt/agents/codex/<version>/codex login --device-auth`.
Check with `autograph agents doctor`.

What each layer stops:

- **Job user** (`agent`): can't read the owner's home (700), keys or GitHub login; no sudo, docker or adm group.
- **Firewall** (by uid): the gateway on 127.0.0.1:9100, DNS to the resolvers and HTTPS outside the LAN only. The hub
  (9101), Basic Memory (8765), everything else on this machine, the LAN and the tailnet are dropped and logged
  (`journalctl -k | grep agent-jobs`). Claude Code's sandbox proxy is reached over loopback on a random port, so it is
  blocked too: sandboxed commands get no network, which is what the jobs want anyway.
- **Agent sandboxes**: commands have no network (Claude Code: bubblewrap + socat; Codex: its workspace sandbox).
- **Unit limits**: MemoryMax=1G, MemorySwapMax=0, CPUQuota=200%, TasksMax=64, Nice=10, RuntimeMaxSec=timeout,
  ProtectHome, PrivateTmp, NoNewPrivileges, Chromium and Playwright paths inaccessible. Memory limits need the kernel's
  memory controller (`cgroup_enable=memory`); until it is on, edit jobs are refused.
