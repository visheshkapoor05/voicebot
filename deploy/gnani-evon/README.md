# Self-hosting Gnani Evon v3.3 for the voicebot

Evon v3.3 has no hosted API anywhere (confirmed against Gnani's own docs and
every major inference marketplace, 2026-10-30) -- it's open weights only
(Apache 2.0). To use it as an LLM option in this app, you have to run it
yourself on a real GPU. This machine doesn't have one, so the steps below
are for a rented cloud GPU instance.

**Real cost, checked 2026-10-30**: an A100 80GB on RunPod's Community Cloud
runs ~$1.19-1.39/hr. A quick test session (deploy, try a few turns, tear
down) is realistically $2-5. **Stop/terminate the pod when you're done** --
billing is per-hour and continues while it's idle.

## 1. Provision a GPU pod

Using [RunPod](https://runpod.io) as the concrete example (any GPU host with
Docker + the NVIDIA container toolkit works the same way):

1. Sign up, add a payment method.
2. **Deploy → Pods → GPU Pod**. Pick an **A100 80GB** (cheapest option that
   meets Gnani's stated minimum; H100/H200 work too and are faster but cost
   more). Community Cloud is cheaper than Secure Cloud if you don't need the
   SLA.
3. **Container Image**: `vllm/vllm-openai:latest`
4. **Container Start Command** (paste as the container args, or run this repo's
   `docker-compose.yml` instead if your host gives you a shell -- same thing
   either way):
   ```
   --model=gnani/gnani-evon-v3.3 --served-model-name=gnani/evon-v3.3 --trust-remote-code --max-model-len=8192 --reasoning-parser=nano_v3 --port=8000
   ```
5. **Expose port 8000** (HTTP). RunPod gives you a public proxy URL like
   `https://<pod-id>-8000.proxy.runpod.net`.
6. **Attach a persistent volume** mounted at `/root/.cache/huggingface` if
   you want to stop/restart the pod without re-downloading the ~60GB+ of
   weights every time.
7. Deploy. First boot downloads the weights and can take 10-30+ minutes
   depending on the host's network -- watch the pod's logs for
   `Uvicorn running on http://0.0.0.0:8000` before moving on.

If your host gives you SSH/shell access instead of a "paste container args"
UI, you can just run this folder's `docker-compose.yml` directly:
```bash
scp -r deploy/gnani-evon <gpu-host>:~/gnani-evon
ssh <gpu-host> 'cd ~/gnani-evon && docker compose up -d'
```

## 2. Verify it's actually serving

From your own machine, against the pod's public URL:
```bash
curl https://<your-pod-url>/v1/models
curl https://<your-pod-url>/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model": "gnani/evon-v3.3", "messages": [{"role": "user", "content": "Namaste, kaise ho?"}]}'
```
You should get back a real reply, not a connection error or a 404.

## 3. Point the voicebot at it

In the project `.env`:
```
GNANI_EVON_BASE_URL=https://<your-pod-url>/v1
```
That's the only line you need -- `GNANI_EVON_MODEL` already defaults to
`gnani/evon-v3.3`, matching the `--served-model-name` flag above, and
`GNANI_EVON_API_KEY` can stay blank (vLLM's OpenAI server doesn't require
one unless you add `--api-key` yourself, in which case set it here too and
on the pod the same way).

Restart the voicebot (`bash run.sh web`)
and the "Gnani Evon v3.3 30B MoE" radio in the UI will work instead of
erroring.

## 4. Shut it down when you're done

Stop or terminate the pod from RunPod's dashboard. Nothing in
the voicebot needs cleanup -- it just goes back to erroring on that
option the next time `GNANI_EVON_BASE_URL` points at nothing, same as
before you set this up.

## Known gap

This runbook is written from Gnani's own published serving command and
vLLM's documented flags, **not verified against a real running pod** --
building and tearing down a paid GPU instance wasn't done as part of this
change. If `--reasoning-parser=nano_v3` or `--trust-remote-code` behaves
differently than documented on the vLLM version you get from
`vllm/vllm-openai:latest`, that's the first place to look.
