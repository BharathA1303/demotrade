# DemoTrade on Azure Ubuntu 24.04

Target `azureuser@4.240.115.71`, TCP 22, directory `/opt/demotrade`. Public site https://papertrade.ddns.net. HTTP redirects to HTTPS except for certificate validation.

Only `.github/workflows/deploy-demo.yml` deploys. A main push or manual run builds both images in parallel, including Vite dist, then pulls matching SHA/run-ID tags from GHCR. The VPS never builds source. The old alphasync-real workflow is disabled and archived with its scripts in the original checkout only. Leave the old VPS and database untouched until acceptance.

## 1. Prepare access

1. In Azure, open ubuntu-vps -> Networking -> Network settings -> inbound port rules. Allow public TCP 80 for HTTP-01 validation and redirects, and TCP 443 for HTTPS. Allow TCP 22 from your admin IP and deployment runner egress. Check effective rules at both subnet and NIC and any active UFW rules. Keep 3002, 8002, 5432 and 6379 closed. See [Azure NSG setup](https://learn.microsoft.com/en-us/azure/virtual-machines/windows/nsg-quickstart-portal).
2. Standard ubuntu-latest runners use changing IPs. A home-IP-only rule blocks Actions. Prefer a runner with fixed egress and change the deploy job's runs-on label accordingly. With the supplied runner, allow the current Actions ranges or temporarily allow TCP 22 from Internet during a supervised run with password login disabled. Close temporary access afterwards. Future pushes need runner access too. See [GitHub runner networking](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
3. Use your existing VM login for bootstrap. In Git Bash from the project directory, create a dedicated Actions key. Keep the private half outside the repo. Confirm the VM host fingerprint via Azure's trusted console before accepting SSH.

```bash
host=azureuser@4.240.115.71
ssh-keygen -t ed25519 -N '' -f ~/.ssh/demotrade_actions -C demotrade-actions
ssh "$host" 'umask 077; mkdir -p ~/.ssh; cat >> ~/.ssh/authorized_keys' < ~/.ssh/demotrade_actions.pub
ssh "$host" 'install -d -m 700 /opt/demotrade; docker compose version; docker info >/dev/null'
scp deploy/activate-brokerdemo-nginx deploy/reload-brokerdemo-tls "$host:/opt/demotrade/"
```

On the VM as azureuser, install the root-owned helper. It copies one named site, tests Nginx and reloads, restoring the prior file on failure. Review the helper and site before enabling deployment. The [Docker group has root-level privileges](https://docs.docker.com/engine/install/linux-postinstall/). Protect main and restrict write access accordingly.

```bash
cd /opt/demotrade
sudo install -o root -g root -m 0755 activate-brokerdemo-nginx /usr/local/sbin/
printf '%s\n' 'azureuser ALL=(root) NOPASSWD: /usr/local/sbin/activate-brokerdemo-nginx ""' > brokerdemo.sudoers
sudo visudo -cf brokerdemo.sudoers && sudo install -o root -g root -m 0440 brokerdemo.sudoers /etc/sudoers.d/brokerdemo
sudo visudo -c
sudo nginx -t
sudo nginx -T 2>&1 | grep -F 'server_name papertrade.ddns.net' || true
awk '{print "4.240.115.71", $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub
```

Save the last line for SERVER_KNOWN_HOSTS. An ordinary Ubuntu default site can stay enabled. An [exact server name](https://nginx.org/en/docs/http/request_processing.html) wins over the default. If another site names this same IP, resolve that duplicate before deployment. Never disable unrelated sites. If the duplicate is specifically the unused default symlink, run `sudo unlink /etc/nginx/sites-enabled/default && sudo nginx -t && sudo systemctl reload nginx`.

### HTTPS bootstrap for a fresh VM

Skip issuance on an already configured host. Point the No-IP A record at the VM first.
Keep the free hostname confirmed every 30 days. After accepting the Let's Encrypt terms,
use the first HTTP server block from deploy/nginx/brokerdemo.conf for initial validation.
Run these commands in /opt/demotrade with brokerdemo.conf copied there from deploy/nginx/.

```bash
sudo apt-get install -y certbot
sudo install -d -m 755 /var/www/brokerdemo-acme/.well-known/acme-challenge
sed -n '/^server {$/,/^}$/ { p; /^}$/q; }' brokerdemo.conf | sudo tee /etc/nginx/sites-enabled/brokerdemo-bootstrap
sudo nginx -t && sudo systemctl reload nginx
sudo certbot certonly --webroot -w /var/www/brokerdemo-acme -d papertrade.ddns.net
sudo install -m 0755 reload-brokerdemo-tls /etc/letsencrypt/renewal-hooks/deploy/
sudo mv /etc/nginx/sites-enabled/brokerdemo-bootstrap /etc/nginx/sites-available/brokerdemo-bootstrap
sudo /usr/local/sbin/activate-brokerdemo-nginx
sudo systemctl enable --now certbot.timer
sudo certbot renew --cert-name papertrade.ddns.net --dry-run --run-deploy-hooks
```

## 2. Firebase and VM configuration

In Firebase Console -> Authentication -> Sign-in method, enable the providers you use (Google and/or Email/Password). In Settings -> Authorized domains add `papertrade.ddns.net` without scheme or port. Keep the SDK authDomain from the Firebase web app. Keep the hostname active with No-IP and remove it from Firebase before releasing it. See [Firebase sign-in setup](https://firebase.google.com/docs/auth/web/google-signin). Providers may require HTTPS or reject raw IP callbacks even when the app is configured correctly.

Download a private JSON key for the same project from Project settings -> Service accounts. In Git Bash, adjust the source filename.

```bash
scp ~/Downloads/firebase-credentials.json azureuser@4.240.115.71:/opt/demotrade/firebase-credentials.json
```

On the VM, group 10001 matches the non-root backend image. Generate the file once. Replace the email with your verified Firebase account. For restored broker records, use the original private encryption key instead of generating a new one. Store a secure backup of both secrets. Changing the password in .env alone cannot change an initialized PostgreSQL volume.

```bash
cd /opt/demotrade
umask 077
sudo chown azureuser:10001 firebase-credentials.json
chmod 640 firebase-credentials.json
if [ ! -e .env ]; then
  read -rp 'Verified Firebase admin email: ' admin
  cat > .env <<EOF
PUBLIC_ORIGIN=https://papertrade.ddns.net
ROOT_ADMIN_EMAIL=$admin
DEMO_POSTGRES_USER=alphasync_demo
DEMO_POSTGRES_DB=alphasync_demo
DEMO_POSTGRES_PASSWORD=$(openssl rand -hex 32)
BROKER_ENCRYPTION_KEY=$(openssl rand -hex 48)
EOF
fi
chmod 600 .env
```

Optional .env additions follow. Omit unused entries. Use single quotes around values containing dollar signs. Revoke the former hardcoded SMTP app password and issue a new one if using email. The allowlisted address is automatically promoted at auth sync. Secure that Firebase identity before opening access.

```dotenv
ZEBU_OAUTH_ENABLED=false
ZEBU_OAUTH_CLIENT_ID=
ZEBU_OAUTH_CLIENT_SECRET=
ZEBU_OAUTH_WS_URL=
STRICT_ZEBU_MARKET_DATA=false
ALICE_BLUE_APP_ID=
ALICE_BLUE_APP_SECRET=
SMTP_USER=
SMTP_FROM_EMAIL=
SMTP_PASSWORD=
TWILIO_ACCOUNT_SID=
TWILIO_AUTH_TOKEN=
TWILIO_PHONE_NUMBER=
GROK_API_KEY=
GROQ_API_KEY=
GROQ_MODEL=openai/gpt-oss-120b
XAI_API_KEY=
# GROK_API is a legacy alias.
# CORS_ORIGINS='["https://trade.example.com"]'
# ZEBU_OAUTH_REDIRECT_URI=https://trade.example.com/api/broker/zebu/callback
# ALICE_BLUE_REDIRECT_URI=https://trade.example.com/broker/callback
```

After editing GROQ_MODEL on the VM, run this from /opt/demotrade to apply it without a rebuild.

```bash
docker compose --env-file .env --env-file .release -p brokerdemo -f docker-compose.demo.yml up -d --no-deps --no-build --pull never --force-recreate --wait --wait-timeout 300 demo-backend
```

The root .env is private. A local reference copy is independent of the VM and must never be committed. The mentor status endpoint confirms configuration only. Test a chat to verify provider access.

CORS defaults to PUBLIC_ORIGIN alone. The Alice Blue callback defaults to `https://papertrade.ddns.net/broker/callback`, the Zebu callback to `https://papertrade.ddns.net/api/broker/zebu/callback`. Register exact callback URLs with each provider. Keep the hostname consistent in the workflow, activation script, certificate hook, Compose and Nginx. Server-only Nginx edits are overwritten.

## 3. GitHub settings before the first push

In [BharathA1303/demotrade](https://github.com/BharathA1303/demotrade) -> Settings -> Actions -> General enable Actions and permit actions/checkout, actions/setup-node and docker/{login,setup-buildx,build-push}-action. The workflow requests contents read and packages write for builds, packages read for deployment. Allow these in repository/organization policy. For existing GHCR packages grant this repository Actions write access. The automatic GITHUB_TOKEN handles both GHCR operations. See [GitHub's image publishing guide](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images).

In Settings -> Secrets and variables -> Actions -> Secrets create exactly two required repository secrets. No optional secrets.

| Name | Value |
| --- | --- |
| SERVER_SSH_KEY | Full multiline contents of ~/.ssh/demotrade_actions including header and footer |
| SERVER_KNOWN_HOSTS | Complete IP, key type and public key line from step 1 |

Under Variables create these six required repository variables from Firebase -> Project settings -> General -> Your apps -> Web app -> SDK config. These are public in the JS bundle. Never use service account values here.

```text
VITE_FIREBASE_API_KEY              apiKey
VITE_FIREBASE_AUTH_DOMAIN          authDomain
VITE_FIREBASE_PROJECT_ID           projectId
VITE_FIREBASE_STORAGE_BUCKET       storageBucket
VITE_FIREBASE_MESSAGING_SENDER_ID  messagingSenderId
VITE_FIREBASE_APP_ID               appId
```

Optional variables are `VITE_ENABLE_PROGRESSIVE_OPTIONS` and `VITE_PROGRESSIVE_DEBUG`. Leave unset unless enabling the feature. For local Vite supply the six required values in frontend/.env.local using frontend/.env.example.

## 4. Publish from the project directory

Keep the existing working directory. The Azure repository starts with a clean history.
Never import legacy commits, logs, credentials or database dumps. Revoke any previously
exposed passwords. Review staged paths and the diff before publishing to public main.

```powershell
git remote -v
git status --short
git diff --cached --stat
git diff --cached
```

Confirm origin points to https://github.com/BharathA1303/demotrade.git and push only
reviewed commits with `git push -u origin main`. The first deployment creates a fresh
PostgreSQL database on an empty volume.

Check the Actions tab. To rebuild published main later, use Run workflow on main or `bash deploy-demo.sh` from Git Bash with GitHub CLI authenticated. Local uncommitted changes are never uploaded by the helper.

## 5. Verify and maintain

On the VM after deployment

```bash
cd /opt/demotrade
dc() { docker compose --env-file .env --env-file .release -p brokerdemo -f docker-compose.demo.yml "$@"; }
dc ps
dc logs --tail 60 demo-backend
dc exec -T demo-redis redis-cli CONFIG GET maxmemory maxmemory-policy save appendonly
dc exec -T demo-pg sh -c 'pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
docker stats --no-stream brokerdemo-backend brokerdemo-frontend brokerdemo-pg brokerdemo-redis
curl -fsS --resolve papertrade.ddns.net:443:127.0.0.1 https://papertrade.ddns.net/api/health
```

From your workstation run `curl.exe -fsS https://papertrade.ddns.net/health` (expect ok) and `curl.exe -fsS https://papertrade.ddns.net/api/health` (expect healthy JSON). Check the SPA at /. After HTTPS, verify sign-in, a 101 upgrade under /ws/, watchlist additions and removals, moving 1m and 5m candles, 2m and 3m history after reconnect, and simulated limit-order fill and cancellation during market hours. Compare timestamps and check logs for pool timeouts. Avoid live funds.

For a failed rollout, inspect Actions and container logs. A failed health check can leave changed containers running. Revert the offending commit on main and redeploy. The Nginx helper restores the previous site file on test/reload failure. App rollback does not reverse database changes. Back up Postgres and uploads before schema or data changes.

### Zebu OAuth rollout

Zebu sign-in is OAuth only. The code is safe to deploy while Zebu is off, which is the default: users see "Zebu is not available" and every other broker works as before.

After switching it on, sign in with your own Zebu account first and go through the staging checklist in `ZEBU_BROKER.md` before telling users.

1. Take a database backup. It still holds old encrypted Zebu passwords, so keep it access-restricted and delete it once the rollout is accepted, at most 30 days later. Apply the same limit to older automatic backups.
2. Deploy with `ZEBU_OAUTH_ENABLED=false`. Startup adds the new columns and the `broker_oauth_transactions` table. Alembic revision `010_zebu_oauth` holds the same change. From this moment old Zebu sessions are ignored and old pages get HTTP 410 for password, credential and token requests, without the server reading what they sent. They keep working for other brokers and pick up the new screens on reload. The HTML is served with `no-store`, so no cache has to be purged.
3. Remove old Zebu logins. Dry run first, compare the counts, then apply. Run it again after users have reconnected; it never touches OAuth sessions or other brokers.

   ```bash
   cd /opt/demotrade
   compose='docker compose --env-file .env --env-file .release -p brokerdemo -f docker-compose.demo.yml'
   $compose exec demo-backend python -m tools.cleanup_legacy_zebu
   $compose exec demo-backend python -m tools.cleanup_legacy_zebu --apply
   ```

4. Register `https://papertrade.ddns.net/api/broker/zebu/callback` in the MYNT portal. MYNT also requires a primary IP address: use the VM's outbound address (`curl -s https://api.ipify.org` on the VM).
5. Put the client id and secret in the VM's `.env`, set `ZEBU_OAUTH_ENABLED=true`, leave `ZEBU_OAUTH_WS_URL` blank, and delete the old `ZEBU_API_*`, `ZEBU_VENDOR_CODE`, `ZEBU_WS_URL` and `ZEBU_REDIRECT_URI` lines. Recreate the backend with the command in section 2. The log says either `Zebu sign-in is ON` or which setting is wrong.

**Rollback.** Set `ZEBU_OAUTH_ENABLED=false` and recreate the backend. Zebu disappears cleanly, stored sessions stay encrypted and unused, and nothing falls back to passwords. Prefer this over an older image: an older image brings the password form back. If one is unavoidable, run the cleanup with `--apply` first and block the old endpoints in Nginx while it runs:

```nginx
location ~ ^/api/broker/zebu/(login|manual-token|credentials|refresh|connect|callback)$ { return 503; }
```

### Optional legacy data restore

The normal path initializes an empty database. No SQL dump goes through GitHub. Only if deliberately replacing data, review the trusted PostgreSQL dump for matching roles and versions, ensure a separate verified backup, preserve the old broker encryption key and schedule downtime. In Git Bash from the project directory

```bash
ssh azureuser@4.240.115.71 'mkdir -p /opt/demotrade/scripts'
scp scripts/db_migrate.sh azureuser@4.240.115.71:/opt/demotrade/scripts/
scp alphasync_demo.sql azureuser@4.240.115.71:/opt/demotrade/
```

On the VM in the same shell with dc defined, run the following. The script backs up Postgres then drops the public schema after confirmation. If it fails, inspect the backup and restore before starting the app. A dump does not include uploaded files.

```bash
cd /opt/demotrade
chmod 600 alphasync_demo.sql
dc stop demo-frontend demo-backend
bash scripts/db_migrate.sh && dc up -d --no-build --wait
```

## 6. Single-user load settings

These are Compose defaults. Override numeric values in /opt/demotrade/.env and redeploy. Actual cadence includes provider and processing time.

| Setting | Reason and trade-off |
| --- | --- |
| DEBUG=false, SQL_ECHO=false | Disable debug authentication fallback and SQL tracing independently. |
| json-file 5m -> 3 | Rotate each container's stdout/stderr at about 15 MiB total per service. Host Nginx logs and image layers are separate. |
| DB_POOL_SIZE=5, DB_MAX_OVERFLOW=5 | One Gunicorn worker can use up to 10 pooled connections including bursts, previously 30. Concurrent requests may queue. |
| WORKER_MARKET_DATA_INTERVAL=1 | Double the post-sweep delay from 0.5 s. Watchlist DB refresh remains every 20 sweeps, now at least about 20 s apart. Poll-only prices and triggers can arrive later. Closed-market sleep stays 60 s and missing-session sleep 10 s. |
| PRICE_STREAM_INTERVAL=2 | Previously unused. Space out aggregate ticker, indices and commodities writes only. Zero restores every sweep. WebSocket ticks and individual quote events still flow. |
| MARKET_DATA_CACHE_SECONDS=15 | Previously unused. Extend the three hot aggregate TTLs from 10 s to bridge gaps, allowing older aggregate reads during interruptions. Keep this above the write interval. Individual Redis prices retain their own TTL. |
| HISTORY_PERSIST_INTERVAL=30 | Previously 15 s. Reduce dirty candle writes while updating candles on each quote and flushing at market close. A crash can lose more recent history. |
| SNAPSHOT_INTERVAL_SEC=10 | Previously 5 s. Reduce reconnect snapshot writes. TTL stays at least 30 s and scales with slower intervals. Reconnect snapshots may be older. |
| Redis 128mb allkeys-lru, empty save, appendonly no | Cap Redis cache data and disable RDB scheduling and AOF. Process overhead is additional. Eviction and restarts can discard cached history. PostgreSQL and uploads use separate persistent volumes. |

The order worker's configured 5 s interval and strategy interval are unchanged. Slower polling can still affect simulated fills when streaming data is unavailable. Measure on the VM before relying on timing.
