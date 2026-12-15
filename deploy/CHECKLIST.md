# Deploying to one server

One EC2 instance, Caddy in front, everything the Host keeps on one EBS volume.

## Before the instance
- [ ] A domain, and a GitHub **OAuth App** (Settings > Developer settings): homepage `https://<domain>`, callback `https://<domain>/auth/callback`. Note the client id and secret.
- [ ] Instance: Ubuntu 24.04, **4 vCPU / 16 GB** to start (each running Task is a 1 CPU / 2 GB container; five at once is the default).
- [ ] A **separate EBS volume** (gp3, 100 GB to start), mounted at `/data`. Turn on a **daily snapshot** (Data Lifecycle Manager), kept 14 days. The volume is the only copy of Tasks, keys and sign-ins.
- [ ] Security group: inbound **443** (and **80**, which Caddy needs to get its certificate). Nothing else; no SSH from the world (use SSM or your own address).
- [ ] **No instance role** (IAM instance profile). A Sandbox must not have anything to find.
- [ ] **IMDSv2 required, hop limit 1** (`aws ec2 modify-instance-metadata-options --instance-id … --http-tokens required --http-put-response-hop-limit 1`). The Sandboxes also cannot reach the metadata address, but this is the second lock.
- [ ] DNS **A record** for the domain to the instance's public IP (use an Elastic IP, so replacing the instance keeps it).

## On the instance
1. Install Docker, Caddy, Python 3.13, git; create user `agent` in group `docker`; `chown agent /data`.
2. `git clone` this repository to `/opt/cloud-agent`; `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
3. Create `/data/.env` (mode 600, owner `agent`):
   ```
   GITHUB_CLIENT_ID=…
   GITHUB_CLIENT_SECRET=…
   PUBLIC_URL=https://<domain>
   BOOTSTRAP_EMAILS=you@example.com
   ```
   The public IPv4 address is read from the instance metadata at start and blocked for Sandboxes. If it cannot be read (an Elastic IP behind NAT, say), add `HOST_PUBLIC_IP=1.2.3.4` here.
4. Copy `deploy/cloud-agent.service` to `/etc/systemd/system/` and `deploy/Caddyfile` to `/etc/caddy/Caddyfile` (edit the domain); `systemctl enable --now cloud-agent caddy`.
5. Open `https://<domain>`, sign in with the GitHub account whose verified email is in `BOOTSTRAP_EMAILS`, add a model Provider in Settings, invite teammates.

## What lives on /data
`agent.db*` (Event log, workflow state, people, sessions, tokens, providers, schedules), `agent.db.key` (the master key: back it up apart from the snapshots if you want a stolen snapshot to reveal nothing), `agent.db.repos/` (Repository copies), `agent.db.qdrant` and `agent.db.qdrant-data/` (Context index; `--rebuild-context` recreates it from the database). Replacing the instance: stop it, detach the volume, attach it to the new one, mount at `/data`, repeat steps 1, 2 and 4.

## Disk
The volume is the only copy, and nothing deletes old Tasks. Each Task keeps its event log, saved outputs and screenshots (screenshots are the big part). Watch `df -h /data`; alarm at 80%. Grow the volume in place when needed. To free space, delete old Tasks' rows from the Event log only after snapshotting. Docker images and stopped containers live on the root disk: `docker system prune` now and then.

## Restart test (do once on the real server)
1. Submit a Task that takes a few minutes. While it works: `sudo systemctl kill -s KILL cloud-agent`.
2. systemd restarts it within seconds; the Task should carry on from its last step (not start over), and you should still be signed in.

## Manual check on a real instance
Sign in, submit a Task on a repository you can read, watch it from a second invited person, invite and remove an Invite, then replace the instance with the volume re-attached and confirm Tasks and sign-ins are all still there.
