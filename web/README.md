# Dhinchak Pooja — web app

*It may not be perfect, but it will be popular.*

The web front end for the voicebot: Voicebot (set up an agent, call in the browser or on a phone),
Samples (ready-made agents and example calls), Pricing (vendor prices and a calculator) and
Dashboard (saved calls with recording, transcript, cost and latency per turn; settings).

It is a static Next.js app (deployed on Vercel). The calls themselves run on the Python backend in
the repo root, which this page talks to over HTTP and WebSockets; saved calls live in Supabase.

```
browser (Vercel page)  ──ws/http──▶  Python backend (your laptop: bash run.sh web)  ──▶  Sarvam / Gemini / ElevenLabs
        │                                   └── Asterisk (phone calls)
        └── Supabase (sign-in, calls, turns, recordings) — row-level security per user
```

## Run it locally

```bash
cd web
npm install
cp .env.example .env.local      # fill in the two Supabase values (optional: without them calls work but aren't saved)
npm run dev                     # http://localhost:3000
```

Start the backend too, from the repo root: `bash run.sh web` (port 8000). The page's default
backend address is `http://localhost:8000`; change it on the Dashboard → Settings.

## How the pieces fit

- **Audio engine.** `public/engine/` is the same browser engine the original test page uses
  (`../frontend`): microphone capture, streaming playback, barge-in, fillers, call recording, phone
  calls. `npm run sync-engine` copies it over after any change there. The app sets
  `window.VB_BACKEND` (backend address) and `window.VB_API_KEYS` before a call.
- **API keys** are entered on the Dashboard and stored only in this browser (localStorage). They are
  sent with each call to your backend, which uses them for that call only and falls back to its own
  `.env` for anything missing.
- **Calling localhost from the deployed site.** Chrome lets an https page call `http://localhost`;
  the backend answers Chrome's private-network check (`Access-Control-Allow-Private-Network`). Chrome
  may ask once to allow access to local network devices: allow it.
- **Saving.** After a call the orb flies to the Dashboard while the call is written to Supabase:
  one row in `calls`, one per turn in `turns`, and the stereo recording (caller left, bot right) in
  the private `recordings` bucket. Not signed in: the call is kept for the session only.

## Supabase setup (once)

1. Create a project at supabase.com.
2. SQL Editor → paste `../supabase/schema.sql` → Run.
3. Authentication → URL Configuration: set **Site URL** to the Vercel URL and add it (and
   `http://localhost:3000`) under **Redirect URLs**, so the sign-in link comes back to the app.
4. Settings → API: copy the Project URL and the anon (publishable) key into `.env.local` and the
   Vercel project's environment variables (`NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`).

## Deploy

```bash
cd web
npx vercel login          # once
npx vercel --prod         # first run links the project; set the env vars in the Vercel dashboard or with `vercel env add`
```

## Example calls

`public/samples/` holds three synthetic calls (a TTS caller talking to the real pipeline, so no real
person's voice), listed in `index.json`.
