# Run GoldSync on this PC and open it privately from your phone (Tailscale)

The EA, the backend and the database all stay on this PC. Tailscale only gives your own devices a private,
encrypted way to reach the site. Nothing is opened on your router and nothing is public.

## One-time setup

1. **Build the website** (again after any change to `frontend/`):
   `cd frontend` then `pnpm build`
2. **Start the backend** (no `--reload`; it listens on this PC only):
   `powershell -ExecutionPolicy Bypass -File start_server.ps1`
   Check `http://127.0.0.1:8000` shows the site.
3. **Start it automatically at sign-in** (optional, reversible):
   `powershell -ExecutionPolicy Bypass -File install_autostart.ps1`
   Undo with `... install_autostart.ps1 -Remove`. The bot still starts stopped.
4. **Install Tailscale** on this PC and on your phone, and sign in to the SAME account on both.
5. **Publish the site to your devices.** In an Administrator terminal on this PC:
   `tailscale serve --bg 8000`
   It prints an address like `https://<this-pc>.<your-tailnet>.ts.net`. If it says HTTPS or MagicDNS must be
   enabled, follow the link it shows (DNS page of the admin console).
6. **On the phone**, open that address. Sign in with your GoldSync login.

## Keep it safe
- Do NOT use `tailscale funnel`. That would make the site public.
- In `.env` set `ALLOW_LAN=0` (it is only for testing over Wi-Fi with the dev server).
- The EA keeps `http://127.0.0.1:8000/...`. Nothing in MT5 changes.
- Turn off Windows sleep while MT5 is trading. If the PC sleeps, the EA stops sending data and the bot waits.
- To stop sharing: `tailscale serve off`.

## Updating
After code changes: run `pnpm build` (website changes), then restart the backend.
