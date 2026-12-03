# Application Desk

A private job-search workspace. Agents log applications they've submitted and report employer replies, interview times, and outcomes through a small REST API. The applicant can review the pipeline, correct details, plan follow-ups, and export records.

![Application Desk dashboard with fictional application records](docs/dashboard.png)

## What it supports

- Owner dashboard with pipeline counts, company and role search, stage and source filters, and a timeline.
- Distinct API keys per agent. Each key reads and updates only applications reported through that key. Keys can be rotated or revoked.
- Stable application IDs and retriable outcome requests. Duplicate reports preserve existing progress. Stale edits are rejected with a conflict.
- Currency and pay period stored with each salary range. Missing salary remains empty.
- Upcoming interviews and due follow-ups in Pakistan time, with a calendar download for each scheduled interview and CSV export.
- Separate private and sample-data databases. The demo uses fictional companies and disposable agent credentials.

## Run the portfolio demo

Requires Python 3.12.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DESK_DEMO=1 DESK_DB=data/demo.sqlite .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 4350
```

Open the local port 4350. Demo mode allows local dashboard access without signing in. Use it with fictional data on loopback.

## Run privately

Generate a strong random token and store it in your password manager. Inject it as `DESK_OWNER_TOKEN`. Use a persistent private database path. Leave `DESK_DEMO` unset and start:

```bash
DESK_DB=data/private.sqlite .venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 4351
```

Sign in with the owner token, open **Agents & API**, and issue a different key for each agent. Save each key in the agent's secret settings. The dashboard reveals a new key once. Agent keys cannot unlock the owner dashboard.

For agents running on another machine, host private mode on an HTTPS URL those agents can reach. Run one service with a durable SQLite volume and set `DESK_SECURE_COOKIE=1`. Keep the owner token and agent keys in the host's secrets. A local database and loopback address work for local agents. The live agent connection depends on whether the agent can send authenticated HTTP requests.

### Container deployment

Build with `docker build -t application-desk .`. Mount a persistent volume at `/var/lib/application-desk` and use the container's port 8000. With a trusted reverse proxy or managed HTTPS ingress, inject `DESK_OWNER_TOKEN` and set `DESK_SECURE_COOKIE=1`. The image runs as an unprivileged user and stores its SQLite file in that volume.

### Free personal deployment on Vercel and Neon

Use Vercel Hobby for the FastAPI app and a Neon Free project for persistent PostgreSQL. This is for personal use within both plans' limits. Keep private records in Neon. Vercel imports the source from GitHub and uses the root FastAPI entry point.

1. Create a Neon Free project and copy the pooled connection string with TLS (`sslmode=require`).
2. Import the GitHub repository into a Vercel Hobby project. Select **FastAPI** if Vercel asks for a framework.
3. Add these Production environment variables in Vercel's dashboard:
   - `DESK_DATABASE_URL` — the Neon connection string.
   - `DESK_OWNER_TOKEN` — a random token of at least 24 characters saved in your password manager.
   - `DESK_SECURE_COOKIE` — `1`.
4. Deploy, then check `/health` on the production HTTPS URL. Sign in in the browser and create one agent key per agent. Give the agents that production URL and their own keys.

The hosted workspace starts empty. The app creates the PostgreSQL tables on first database use. Record storage stays in Neon across function restarts and redeploys. Keep demo mode unset on Vercel and configure secrets in the provider dashboard.

### Render deployment

The `render.yaml` Blueprint provisions one Python web service and a persistent disk for SQLite. It starts in private mode, generates the owner token, and serves secure sign-in cookies. This uses a paid Render web service and disk. Review pricing before provisioning.

Once the source is on GitHub, connect that repository to Render under **New → Blueprint** and review the resources. After it deploys, check `/health` at the assigned HTTPS URL. Use the generated `DESK_OWNER_TOKEN` from the Render service's Environment settings to sign in. Create fresh agent keys in **Agents & API** and point each agent at the assigned URL. The hosted database starts empty.

## Report an application

Use your workspace URL as `DESK_URL` and the agent's own secret as `DESK_AGENT_KEY`.

```bash
curl --fail-with-body -X PUT "$DESK_URL/api/agent/applications/job-123" \
  -H "Authorization: Bearer $DESK_AGENT_KEY" -H 'Content-Type: application/json' \
  -d '{
    "company": "Example Company",
    "role": "Integration Engineer",
    "summary": "Submitted a tailored CV and shared the CRM case study.",
    "applied_on": "2026-12-03",
    "arrangement": "remote",
    "currency": "USD", "salary_min": 1800, "salary_max": 2400, "pay_period": "month"
  }'
```

Choose an external ID that persists across agent sessions. A second PUT with the same ID returns the existing application and preserves updates. Matching company and role across agent keys returns `409`. Include a distinguishing location or requisition in the role label if the same employer has two distinct positions. Leave salary fields out when pay is undisclosed. Periods are `hour`, `month`, and `year`.

## Report a change

```bash
curl --fail-with-body -X PATCH "$DESK_URL/api/agent/applications/job-123" \
  -H "Authorization: Bearer $DESK_AGENT_KEY" -H 'Content-Type: application/json' \
  -d '{
    "request_id": "confirmed-interview-01",
    "stage": "interview",
    "interview_at": "2026-12-15T14:00:00+05:00",
    "follow_up_on": "2026-12-14",
    "note": "Employer confirmed a technical screen."
  }'
```

Stages are `applied`, `replied`, `interview`, `offer`, `accepted`, `rejected`, and `withdrawn`. Generate a fresh `request_id` for each event and reuse it for retries of that event. A scoped `GET /api/agent/applications` lists the agent's own application IDs. Agents advance outcomes. The owner can correct earlier stages or reopen closed applications. `expected_stage` is available when an agent needs to condition an update on the previously observed state.

If your agent supports n8n HTTP Request or a similar HTTP action, use the same method, URL, JSON, and Bearer auth shown above. The platform records events agents report. Existing Muse accounts and employer email require their own integration and permissions.

## Verify

```bash
.venv/bin/python -m unittest discover -s tests -v
node --check static/desk.js
```

The suite covers private access, concurrent retry handling, per-agent isolation, duplicate detection, calendar timezone conversion, stale edits, salary validation, CSV export, and key rotation and revocation.
