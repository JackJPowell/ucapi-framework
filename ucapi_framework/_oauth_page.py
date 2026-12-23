"""Self-contained callback pages styled to match the Remote Connect relay."""

import base64
import hashlib
from html import escape


_STYLE = """
:root {
  font-family: Roboto, Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  color: #243746; background: #f3f6f8; font-size: 16px; font-synthesis: none;
  --primary: #0288d1; --muted: #627783; --border: #dce5eb; --surface: #fff;
  --soft: #eef7fc; --footer: #f9fbfc; --danger: #b3261e; --danger-soft: #fcecea;
}
* { box-sizing: border-box; }
body { margin: 0; min-height: 100vh; }
.app-header {
  min-height: 72px; background: #03a9f4; color: #fff; display: flex;
  align-items: center; justify-content: space-between; gap: 20px; padding: 16px 38px;
  box-shadow: 0 2px 6px #163e5315;
}
.brand { display: inline-flex; align-items: center; gap: 11px;
  font-weight: 600; font-size: 1.2rem; letter-spacing: .1px; }
.brand svg { width: 31px; height: 31px; flex: 0 0 31px; }
.header-label { font-size: .875rem; }
main { width: min(100% - 40px, 590px); margin: 51px auto 26px; }
.page-heading { text-align: center; margin-bottom: 30px; }
h1 { font-size: clamp(1.8rem, 5vw, 2.3rem); line-height: 1.2;
  letter-spacing: -.8px; margin: 12px 0 11px; font-weight: 600; }
.page-heading p { line-height: 1.6; color: var(--muted); margin: 0 auto; max-width: 470px; }
.connect-card { background: var(--surface); border: 1px solid var(--border);
  border-radius: 12px; box-shadow: 0 8px 26px #254b6410; overflow: hidden; }
.card-heading { padding: 28px 30px 0; display: flex; align-items: center; gap: 17px; }
.card-heading > div:last-child { min-width: 0; }
.status-icon { height: 54px; width: 54px; flex: 0 0 54px; border-radius: 50%;
  background: var(--soft); color: var(--primary); display: grid; place-items: center; }
.status-icon svg { width: 29px; height: 29px; }
.status-error { color: var(--danger); background: var(--danger-soft); }
.integration-label { color: var(--primary); font-size: .75rem; font-weight: 700;
  letter-spacing: .7px; margin-bottom: 6px; text-transform: uppercase; overflow-wrap: anywhere; }
h2 { font-size: 1.3rem; letter-spacing: -.3px; line-height: 1.4; margin: 0; font-weight: 600; }
.card-description { margin: 20px 30px 25px; color: var(--muted); line-height: 1.65; }
.next-step { margin: 0 30px 28px; padding: 18px 20px; border: 1px solid var(--border);
  border-radius: 6px; background: var(--soft); }
.step-label { color: var(--primary); font-size: .75rem; font-weight: 700;
  letter-spacing: .7px; text-transform: uppercase; margin: 0 0 8px; }
.next-step p:last-child { line-height: 1.7; margin: 0; overflow-wrap: anywhere; }
.card-footer { border-top: 1px solid var(--border); display: flex; align-items: flex-start;
  gap: 12px; padding: 19px 28px; background: var(--footer); }
.card-footer svg { width: 22px; height: 22px; flex: 0 0 22px; color: var(--muted); margin-top: 2px; }
.card-footer p { font-size: .8rem; line-height: 1.7; color: var(--muted); margin: 0; }
.close-note { text-align: center; color: var(--muted); font-size: .875rem; line-height: 1.6; margin: 22px 0; }
.page-footer { text-align: center; font-size: .8rem; color: var(--muted); line-height: 1.8; margin-top: 27px; }
.page-footer span { display: block; font-size: .75rem; }
@media (max-width: 600px) {
  .app-header { min-height: 63px; padding: 16px 20px; }
  .header-label { display: none; }
  main { width: calc(100% - 28px); margin-top: 35px; }
  .page-heading { margin-bottom: 23px; }
  .card-heading { padding: 23px 22px 0; gap: 14px; }
  .card-description { margin: 18px 22px 22px; }
  .next-step { margin: 0 22px 24px; padding: 16px; }
  .card-footer { padding: 17px 21px; }
  .status-icon { width: 47px; height: 47px; flex-basis: 47px; }
  .integration-label { font-size: .7rem; }
  h2 { font-size: 1.2rem; }
}
@media (prefers-color-scheme: dark) {
  :root { color: #e5edf3; background: #101c24; --primary: #55c3ff; --muted: #a2b4bf;
    --border: #304451; --surface: #1b2a34; --soft: #16384a; --footer: #17252e;
    --danger: #ffb4ab; --danger-soft: #462c2b; }
  .app-header { background: #174664; }
}
"""

# Allow only this stylesheet; no scripts, external assets, forms, or framing.
PAGE_CSP = (
    "default-src 'none'; style-src 'sha256-"
    + base64.b64encode(hashlib.sha256(_STYLE.encode()).digest()).decode()
    + "'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


def render_callback_page(
    integration_name: str | None, title: str, message: str, *, received: bool = False
) -> str:
    """Render safe text only. Never pass callback URLs or provider payloads here."""
    heading = "Authentication Complete" if received else "Check your sign-in"
    intro = (
        "Return to the web configurator to finish setup."
        if received
        else "Return to the web configurator to continue."
    )
    note = (
        "Your integration will validate your account and finish setup after you click Next."
        if received
        else "If you need to try again, start a fresh sign-in from integration setup."
    )
    icon = (
        '<path d="m7 14 5 5 9-10"/>' if received else '<path d="m9 9 10 10M19 9 9 19"/>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>{escape(title)} · Remote Connect</title>
  <style>{_STYLE}</style>
</head>
<body>
  <header class="app-header">
    <div class="brand">
      <svg viewBox="0 0 32 32" fill="none" aria-hidden="true"><rect x="8" y="3" width="16" height="26" rx="6" stroke="currentColor" stroke-width="2.4"/><circle cx="16" cy="12" r="3" stroke="currentColor" stroke-width="2"/><path d="M13 21h6M16 18v6" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
      <span>Remote Connect</span>
    </div>
    <span class="header-label">Account linking</span>
  </header>
  <main>
    <div class="page-heading"><h1>{heading}</h1><p>{intro}</p></div>
    <section class="connect-card" aria-labelledby="card-title">
      <div class="card-heading">
        <div class="status-icon{"" if received else " status-error"}" aria-hidden="true">
          <svg viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">{icon}</svg>
        </div>
        <div><div class="integration-label">{escape(integration_name or "Unfolded Circle integration")}</div><h2 id="card-title">{escape(title)}</h2></div>
      </div>
      <p class="card-description">{"Your sign-in response has reached this integration." if received else "Your sign-in confirmation needs attention. Check integration setup before trying again."}</p>
      <div class="next-step"><p class="step-label">Next step</p><p>{escape(message)}</p></div>
      <div class="card-footer">
        <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3 4 6v5c0 5 8 10 8 10s8-5 8-10V6l-8-3Z" stroke="currentColor" stroke-width="1.7"/><path d="m8.5 11.5 2.5 2.5 4.5-5" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>
        <p>{note}</p>
      </div>
    </section>
    <p class="close-note">You can close this tab after returning to setup.</p>
    <footer class="page-footer">Built for Unfolded Circle integrations<span>Independent community tool</span></footer>
  </main>
</body>
</html>
"""
