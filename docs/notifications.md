# Alerts on your phone and laptop

ninety-five tells you when there is something to do on Tips: for now when a
played coupon has paid, later when a coupon is worth playing or a hedge is
worth placing. An alert is a short hint with a link into the app; the
numbers stay in the app.

Alerts travel through **ntfy**, a small notification server that runs on
this PC next to the app. Like the app, it is only reachable inside your
Tailscale network: nothing about your betting goes to any outside service.

    app  →  ntfy on this PC  →  (Tailscale)  →  ntfy app on the phone
                                             →  ntfy page in the laptop's browser

Checked against ntfy's documentation (docs.ntfy.sh, version 2.38) on
2026-12-07.

## Once, on the PC

1. Install ntfy (from ntfy's own package source):

       sudo mkdir -p /etc/apt/keyrings
       sudo curl -L -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
       echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" | sudo tee /etc/apt/sources.list.d/ntfy.list
       sudo apt update && sudo apt install ntfy

2. Give it this project's settings. Put your tailnet's name in the first
   setting (`tailscale serve status` shows the address the app has):

       sudo cp deploy/ntfy-server.yml /etc/ntfy/server.yml
       sudoedit /etc/ntfy/server.yml

3. Start it, now and at every boot:

       sudo systemctl enable --now ntfy
       curl -s http://127.0.0.1:2586/v1/health      # {"healthy":true}

4. Publish it inside your tailnet, on its own port next to the app:

       tailscale serve --bg --https=8443 2586

   `tailscale serve status` now lists two addresses: the app, and
   `https://vonneumann.<your-tailnet>.ts.net:8443` for ntfy.
   Never use `tailscale funnel`: that would make it public.

5. Tell the app where ntfy is and what its own address is, in `.env`:

       NINETY_FIVE_NTFY_URL=http://127.0.0.1:2586/ninety-five
       NINETY_FIVE_PUBLIC_URL=https://vonneumann.<your-tailnet>.ts.net

   then restart it: `systemctl --user restart ninety-five`. On the Tips tab
   the Alerts box no longer says "ntfy isn't set up".

## Once, on the phone (Pixel)

1. Install **ntfy** from the Play Store. Tailscale must be on, as for the app.
2. Press **+** to subscribe. Topic name: `ninety-five`. Switch on
   **Use another server** and enter `https://vonneumann.<your-tailnet>.ts.net:8443`.
3. Allow notifications when Android asks.
4. ntfy keeps a connection open to the PC so alerts arrive at once
   ("instant delivery"); Android shows that as a small permanent
   notification, which you can hide (long-press it → turn that category
   off). Google's push service is not involved for a server of your own.
   If alerts arrive late, set ntfy's battery use to **Unrestricted** in
   Android's app settings.

## Once, on the laptop

1. With Tailscale on, open `https://vonneumann.<your-tailnet>.ts.net:8443`
   in the browser.
2. **Subscribe to topic** → `ninety-five`.
3. Allow notifications when the browser asks.
4. Pin the tab (right-click the tab → Pin). Alerts arrive **while this tab
   is open**; with the tab or the browser closed the laptop gets nothing,
   and shows what it missed (the last 12 hours) when the tab is opened again.
   The phone is the one that always reaches you.

   (ntfy can alert with the tab closed through "web push", but that sends
   each alert through the browser maker's push service, so it is left off.)

## Try it

On the Tips tab, open **Alert settings** in the Alerts box and press
**Send a test alert**. It should arrive on the phone and the laptop within a
few seconds and be listed in the box without "(not sent yet)". Tapping it on
the phone opens the app.

## How loud

- Quiet hours (23:00–07:00 Danish time unless you change them): no sound, no
  vibration; the alert is in the notification drawer when you look.
- A coupon that paid: always quiet.
- Later kinds: a hedge is loud (it has a deadline), the rest are normal.

## When nothing arrives

- **The Alerts box says "(not sent yet)"**: the app couldn't reach ntfy. It
  retries every five minutes for an hour. Check `systemctl status ntfy` and
  the two lines in `.env`.
- **The box shows the alert without a remark, but the phone is silent**:
  ntfy took it. Check Tailscale is on on the phone, that the subscription's
  server is the `:8443` address, and Android's notification and battery
  settings for ntfy. Remember quiet hours.
- **The laptop is silent**: the ntfy tab must be open and allowed to notify.
- **The box says "ntfy isn't set up"**: `NINETY_FIVE_NTFY_URL` is missing
  from `.env`, or the app wasn't restarted after adding it.
