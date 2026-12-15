# 21: Deploy to one cloud server

**What to build:** The same code runs on one EC2 instance behind HTTPS, with its data on one volume.

**Blocked by:** 18, 20

**Status:** files written; the restart test and the real-instance check have not been run (they need a server)

- [x] The app listens on `127.0.0.1` only; `PUBLIC_URL` drives the OAuth callback, secure cookies and the editor/browser addresses
- [x] The Sandbox firewall's blocked list includes the server's own public IPv4 address (read at start); IMDSv2 required with hop limit 1 noted in the checklist
- [x] One data directory (database files, keys, session key, Repository copies, Qdrant) set by `--db`/config; nothing the Host needs sits elsewhere
- [x] `deploy/`: a Caddyfile (HTTPS, automatic certificate, proxy to 8080, WebSocket and long streaming allowed), a systemd unit (restart always, environment file), the Qdrant and Docker setup, and a short checklist: instance size, EBS volume and daily snapshot, security group (443 only), no instance role, DNS A record
- [x] Disk usage and a retention note for old Task data and screenshots, since the volume is the only copy
- [ ] A restart test: kill the Host mid-Task on the server, confirm interrupted Tasks resume (as ticket 06) and sign-in sessions survive
- [x] README: Deploy section from "I have a server and a domain" to "I can sign in"
- [ ] Manual check on a real instance: sign in, submit, watch, invite, replace the instance with the volume re-attached
