# Putting the public demo online

The demo is a web page where people can watch recorded conversations and try to break the shop's
rules. It stores nothing, needs no database and calls no AI unless live chat is unlocked, so any
host that runs a container or a Python web app will do.

**Status:** online since 26 December 2026 at https://handoff-demo-29w3.onrender.com, on Render's free
plan, with live chat off. The container is also built and tried in this repository's automatic checks.

## Run it on your own computer

```bash
pip install .
uvicorn --factory handoff.demo:create_demo --port 8080      # then open http://localhost:8080
```

Or as a container, which is what a host runs:

```bash
docker build -t handoff .
docker run --rm -p 8080:8080 -e HANDOFF_APP=handoff.demo:create_demo handoff
```

## Settings

| Setting | What it does |
|:--|:--|
| `HANDOFF_APP=handoff.demo:create_demo` | Starts the demo. Without it, the container starts the production agent |
| `PORT` | The port to listen on, 8080 by default. Hosts usually set it themselves |
| `HANDOFF_LIVE_CODE` | Unlocks live chat for people who have this code. At least 8 characters. Leave it out to keep live chat off |
| `GOOGLE_API_KEY` | Needed only for live chat. Set it as a secret on the host, never in a file here |
| `HANDOFF_SESSIONS` | Where the production agent keeps conversations: `memory` (default), `sqlite:<path>` or `firestore`. The demo always uses memory |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Sends the agent's traces to an OpenTelemetry service, without what customers said |
| `HANDOFF_LIVE_PER_DAY` | Most live messages in 24 hours, 40 by default. The count starts again when the app restarts, so the key's own free allowance is the real ceiling |

## Hosts that don't send a bill (checked 26 December 2026)

| Host | Needs | Good to know |
|:--|:--|:--|
| Google Cloud Run, [Starter Tier through Antigravity](https://antigravity.google/docs/apps/) | A personal Google account on Google AI Pro or Ultra. No card | No time limit. The app sleeps when nobody uses it |
| Google Cloud Run, [90-day free trial](https://docs.cloud.google.com/free/docs/free-cloud-features) | A card, to prove who you are | Not billed unless you upgrade. The page goes offline when the trial ends |
| [Render](https://render.com/docs/free), free plan | A Render account | Not Google Cloud. The first visit after a quiet spell takes about a minute |

Google AI Studio can also publish to the Starter Tier, but it builds Node.js apps and this is Python.

### How the live page is set up on Render

New > Web Service > Public Git Repository, with this repository's address. Then:

| Field | Value |
|:--|:--|
| Language | Docker |
| Compute | **Free** (a paid plan is selected at first) |
| Environment variable | `HANDOFF_APP` = `handoff.demo:create_demo` |
| Advanced > Health Check Path | `/health` |

Set up this way, Render doesn't follow new commits. After a change, choose Manual Deploy there.

### Firestore and traces without a card

This runs the agent on your own computer, with its conversations in a real Google Cloud database.
It isn't a way to publish the agent: `/chat` has no access code, and Gemini's free service has
[conditions](#why-live-chat-is-locked). **Status:** run in December 2026 with real
Gemini on a real Firebase project on the Spark plan, and with SQLite. Both times a chat carried on
after its server was stopped halfway, and its refund was paid once. The Firestore tests also run in
this repository's automatic checks, on Google's emulator.

| Service | Needs | When the free allowance runs out |
|:--|:--|:--|
| Firestore on Firebase's [Spark plan](https://firebase.google.com/docs/projects/billing/firebase-pricing-plans) | A Google account. No card | It stops until the allowance resets |
| [Grafana Cloud](https://grafana.com/pricing/), free plan, for traces | An account. No card | Its pricing page promises no charges |

Stay on Spark. Linking a billing account to the project, or turning on Cloud Run or Pub/Sub in it,
moves it to a plan that can send a bill.

```bash
pip install ".[hosted]"
gcloud auth application-default login
handoff serve-api --port 8081                 # the made-up shop, in its own terminal

export HANDOFF_SESSIONS=firestore GOOGLE_CLOUD_PROJECT=your-firebase-project
export GOOGLE_API_KEY=...                     # a free key from Google AI Studio
export OTEL_EXPORTER_OTLP_ENDPOINT=... OTEL_EXPORTER_OTLP_HEADERS=...   # optional, from Grafana
uvicorn --factory handoff.server:create_server --port 8080
```

Start a chat, stop the server, start it again and carry on in the same page. Stored conversations
include everything the customer typed, PINs too, so use made-up customers only.

Gemini's free allowance is counted per model, per project and per day. When it is used up, the chat
says so and the server's log shows `429 (daily limit)`. `HANDOFF_MODEL` chooses another model.

### Your own Google Cloud project

On your own Google Cloud project, one command builds and publishes it:

```bash
gcloud run deploy handoff-demo --source . --allow-unauthenticated --max-instances 1 \
  --memory 512Mi --set-env-vars HANDOFF_APP=handoff.demo:create_demo
```

Keep it to one instance: the limits on use are counted in that instance's memory.

## Why live chat is locked

Gemini's free service comes with [conditions](https://ai.google.dev/gemini-api/terms):

- An app built on it can't be offered to people in the EEA, Switzerland or the UK. A public page can't
  tell who is visiting, so the page itself never calls Gemini.
- It can't be used by anyone under 18, or by an app likely to attract them.
- Google may read and use what is typed. The page says so.

Give the code only to people you know can use it.
