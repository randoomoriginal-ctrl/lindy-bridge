# Lindy Bridge

Turn your local machine into an HTTP-controllable, sandboxed workspace for a
cloud AI agent (Lindy or any HTTP-capable model). One file: it installs its own
dependencies, runs a WSGI server, and opens a secure public ngrok tunnel so a
cloud agent can read/write files and run commands inside a folder you choose.

> WARNING: every authorized request runs arbitrary shell commands on your
> machine. The public URL + token is the only thing protecting you. Treat the
> token like a root password and never commit it.

## Features
- File ops: read / write / move / delete / list (utf-8 + base64)
- Command execution: single, batch, and long-running background jobs with streaming logs
- Bearer-token auth, per-IP rate limiting, workspace sandbox (no path escape)
- Public HTTPS tunnel via ngrok
- Windows-friendly: UTF-8 console + smart output decoding
- Minimal CLI

## Requirements
- Python 3.10+
- Free ngrok account: https://dashboard.ngrok.com

## Quick start
Run:

    python lindy_bridge.py

Dependencies (flask, pyngrok, certifi) install automatically. Then follow the
prompts: workspace folder, auto-generated API token, and your ngrok authtoken.
Confirm opening the tunnel and copy the printed prompt into a new Lindy chat.

### Flags
    --reset      forget saved config
    --port N     preferred port (default 5000)
    --no-color   disable ANSI colors
    --quiet      less console noise
    --yes        skip the tunnel confirmation

## API
All endpoints are POST + JSON (except GET /health). Authenticate with
`Authorization: Bearer <token>` or a `"token"` field in the JSON body.
Tokens in the URL are rejected (they leak into logs).

| Endpoint | Body |
| --- | --- |
| GET /health | — (full details only with a token) |
| POST /execute | command, cwd?, timeout? |
| POST /batch | commands[], stop_on_error?, cwd?, timeout? |
| POST /file/write | path, content, encoding?, append? |
| POST /file/read | path, encoding?, max_bytes? |
| POST /file/delete | path, recursive? |
| POST /file/move | src, dst |
| POST /file/list | path?, max_depth?, include_hidden? |
| POST /job/start | command, cwd? |
| POST /job/status | job_id, tail? |
| POST /job/stop | job_id |
| POST /job/list | — |
| POST /env | — |

## Security
- The API token grants full command execution on your PC. Keep it private.
- Close the tunnel (Ctrl+C) when you are not using it.
- The agent is sandboxed to the workspace folder; path escapes return 403.

## License
MIT © 2026 0xdump
