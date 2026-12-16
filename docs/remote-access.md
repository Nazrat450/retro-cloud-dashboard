# Reaching Retro Cloud from outside your home

At home, every device opens the dashboard at `http://<the hub's address>:8790/`. That door only answers your local
network. To use the dashboard from anywhere (on mobile data, at a friend's, in the Android app away from home, to play
in the browser or to sync a 3DS on the go), give it a **public address**. There are two free ways:

| | Tailscale Funnel | Cloudflare Tunnel |
|---|---|---|
| Costs | Free | Free (you need a domain, from about the price of a coffee a year) |
| Address | `https://<hub>.<your-tailnet>.ts.net` | Your own, e.g. `https://retro.example.com` |
| Nothing to open on your router | ✓ | ✓ |
| 3DS sync away from home | ✓ | Not possible (Cloudflare doesn't pass through the 3DS's own encrypted connection for free) |
| Upload size | No limit | 100 MB per upload (add big games at home) |

Either way, nothing is opened on your router, and the dashboard behind it:

- listens for the public address on a separate door, `127.0.0.1:8791`, which only this PC can reach (Tailscale or
  Cloudflare's connector, running on the hub, hands requests to it);
- answers only requests for the public address you set (`public.url`), and every page needs someone signed in;
- slows down repeated failed sign-ins, and lets a new device be approved from one already signed in.

Set the address up in the setup wizard's **Away from home** step (run `Setup.bat` again to add one later).

![Away from home in the wizard](images/wizard-4-away.png)

## Tailscale Funnel

1. Install [Tailscale](https://tailscale.com/download/windows) on the hub and sign in (a free personal account is
   enough). Your devices don't need Tailscale: Funnel makes the address public.
2. In the [Tailscale admin console](https://login.tailscale.com/admin):
   - **DNS** → turn on **MagicDNS** and **HTTPS Certificates**;
   - **Access controls** → make sure the policy lets the hub use Funnel. A new tailnet's default policy has this
     already; if not, add
     ```json
     "nodeAttrs": [{ "target": ["autogroup:member"], "attr": ["funnel"] }]
     ```
3. In the wizard, choose **Tailscale Funnel** and press **Turn on Funnel**. It runs
   ```
   tailscale funnel --bg http://127.0.0.1:8791
   ```
   and fills in your address, `https://<hub>.<your-tailnet>.ts.net`. (The first time, Tailscale may print a link to
   approve Funnel for your tailnet: open it, approve, press the button again.)
4. Finish the wizard. Open the address on your phone's mobile data to check.

### A 3DS away from home

The Retro Cloud 3DS module checks in over its own encrypted connection (port 8443 on the public address). Pass it
through to the 3DS bridge on the hub:

```
tailscale funnel --bg --tcp=8443 tcp://127.0.0.1:5011
```

Then, on the dashboard, download the 3DS's SD card files again (**Add a device → Nintendo 3DS**, or the 3DS's
settings): they now name your public address. At home the 3DS keeps checking in on your network as before.

To see or turn off what Funnel serves: `tailscale funnel status`, `tailscale funnel reset`.

## Cloudflare Tunnel

1. Add your domain to [Cloudflare](https://dash.cloudflare.com) (the free plan is enough) and point its nameservers at
   Cloudflare as it asks.
2. Open **Zero Trust → Networks → Tunnels → Create a tunnel**, choose **Cloudflared**, and name it (e.g. *retro-cloud*).
3. On the hub, in an **administrator** terminal, run the install command Cloudflare shows:
   ```
   cloudflared.exe service install <the long token>
   ```
   (Install `cloudflared` first if needed: `winget install --id Cloudflare.cloudflared`.) The tunnel shows as
   *Healthy* in Cloudflare.
4. Add a **public hostname**:
   - Subdomain `retro` (or anything), your domain;
   - Service **Type** `HTTP`, **URL** `127.0.0.1:8791`.

   Leave *HTTP Host Header* empty: the dashboard checks the address people used.
5. In the wizard, choose **Cloudflare Tunnel** and type `https://retro.example.com` (your own).

   ![Cloudflare Tunnel in the wizard](images/wizard-4-cloudflare.png)

Notes:
- Cloudflare limits each upload to 100 MB on the free plan. Adding a big game through the dashboard from outside will
  fail; add those at home (or straight into the library folder).
- Don't put Cloudflare Access (its login page) in front of the address: the Android app and the browser player need
  to reach the dashboard directly. The dashboard has its own sign-in.

## The Android app

The Retro Cloud app opens your public address, so build it for that address once it's set up:
[android/README.md](../android/README.md).

## Checking it

From outside your network (a phone on mobile data):
- `https://<your address>/` shows the Retro Cloud sign-in page;
- you can sign in with your account (or approve the new device from one that's already signed in);
- `https://<your address>/api/state` without signing in answers `401`.

If the address shows an error instead, look at the dashboard's **Problems** list and
`C:\RetroCloud\dashboard\data\logs\dashboard.log` on the hub. The usual causes: the public address in the wizard doesn't
match the one Tailscale or Cloudflare uses (it must be exactly the same, `https://` and all), or the dashboard isn't
running.
