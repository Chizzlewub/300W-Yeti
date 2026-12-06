# Team Yeti Ticketing

The EC2 web tier uses Nginx to proxy requests to the Flask application on the middleware instance. Flask reads and writes tickets in PostgreSQL on the database instance.

## Middleware

Install the Python dependencies from `backend/requirements.txt`. Set `PGHOST`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`, and `TICKETING_API_KEY` in the service environment. The app uses PostgreSQL port 5432. From `backend/`, run `gunicorn --bind 0.0.0.0:8000 app:app`.

Open `/` or `/tickets` to submit a ticket and view the list. The dashboard is accessible to anyone who can reach the website. The browser submits a regular HTML form to Flask. The JSON endpoint, `GET /api/tickets`, still requires the `X-API-Key` header.

## Cloudflare status and combined dashboard

Nginx (Server 1) proxies both dashboard routes to Ticketing-App (Server 2). Flask reads tickets from PostgreSQL (Server 3) and fetches the [public Cloudflare Status summary](https://www.cloudflarestatus.com/api/v2/summary.json) over HTTPS each time it renders the HTML dashboard or builds an authenticated combined JSON response. The summary supplies the overall status and unresolved incidents. The browser receives rendered data and the Cloudflare request needs no credentials. Keep `TICKETING_API_KEY` and the PostgreSQL credentials in the middleware service environment.

- `GET /tickets` shows Cloudflare status alongside the ticket form, search, filters, and ticket list.
- `GET /api/dashboard` requires the same `X-API-Key` header as `GET /api/tickets`. It returns a JSON object with `tickets` and `cloudflare_status` keys. The status object has `available`, `indicator`, `description`, and `incidents` fields. Each incident includes its name and current status.
- `GET /api/tickets` continues to return the existing ticket array and works independently of Cloudflare.

Ticketing-App needs DNS resolution and outbound TCP 443 access to `www.cloudflarestatus.com`, plus the system CA certificates used by Python to verify HTTPS. Flask uses a two-second socket timeout. If Cloudflare times out, returns an HTTP error, or supplies invalid data, Flask still serves tickets if PostgreSQL is up. The HTML shows a short unavailable message, and the JSON sets `cloudflare_status.available` to `false` with `null` for `indicator` and `incidents`.

### Update Ticketing-App after merge

On Server 2, use the checkout that backs the Gunicorn service, shown here as `~/300W-Yeti`. Check that its working tree is clean before pulling.

```bash
cd ~/300W-Yeti
git status --short --branch
git switch main
git pull --ff-only origin main
sudo systemctl restart ticketing-app
sudo systemctl is-active ticketing-app
```

Use the installed service unit name if it differs from `ticketing-app`. This update requires only the Flask code, template, and stylesheet on Server 2. The existing Python requirements, Nginx configuration, and PostgreSQL schema are sufficient.

### Demonstrate the integration

1. Open `/tickets` through Nginx on Server 1. Capture the Cloudflare status and PostgreSQL ticket rows on the same page. Use the form to submit a demo ticket and confirm that it appears in the list if demo writes are approved.
2. Send `GET /api/dashboard` through the same HTTPS origin without a key and confirm HTTP 401. Then send the request with the configured key in the `X-API-Key` header. Confirm HTTP 200, the same tickets, and `cloudflare_status.available: true`. Capture the response body with credentials hidden. Confirm `GET /api/tickets` still returns a JSON array.
3. If Cloudflare status is unavailable, check the service logs and test Server 2's outbound connection. These commands do not use the ticketing API key.

   ```bash
   sudo journalctl -u ticketing-app -n 30 --no-pager
   curl --fail --silent --show-error --max-time 5 -o /dev/null -w '%{http_code}\n' \
     -A 'TeamYetiTicketing/1.0 (+https://github.com/Chizzlewub/300W-Yeti)' \
     https://www.cloudflarestatus.com/api/v2/summary.json
   ```

Run these commands from the repository root with the backend requirements installed. The tests simulate PostgreSQL and Cloudflare, including timeout and invalid-response cases.

```bash
cd backend
python -m unittest discover -s tests
```

## Web

Use `deployment/nginx.conf.example` as a reference for the Nginx site. Replace `MIDDLEWARE_PRIVATE_IP` with the middleware instance's private IPv4 address.

## Database

For a fresh database, apply the schema in `database/schema.sql` with `psql -v ON_ERROR_STOP=1 -d ticketing -f database/schema.sql`. The checked-in schema already supplies the ID sequence and defaults needed for ticket submission.

On the existing Ticketing-DB EC2 instance, connect with `sudo -u postgres psql -d ticketing` or use the table and sequence owner's account. Check the live sequence name and ticket ID default before applying grants.

```sql
SELECT pg_get_serial_sequence('public.tickets', 'ticket_id');
```

The checked-in schema returns `public.tickets_ticket_id_seq`. Use the actual sequence name and the role configured as `PGUSER` if either differs.

```sql
GRANT INSERT (description, priority, status) ON TABLE public.tickets TO ticketing_app;
GRANT USAGE ON SEQUENCE public.tickets_ticket_id_seq TO ticketing_app;
```

Keep the role's existing SELECT access to the four displayed columns. If the sequence lookup returns NULL, inspect `\d public.tickets` in psql. If the column default references a sequence, check its name and permissions directly. If the ID has no automatic default, the database owner must configure ID generation and initialize it above existing IDs before enabling submissions. The [PostgreSQL GRANT documentation](https://www.postgresql.org/docs/16/sql-grant.html) covers table and sequence privileges.
