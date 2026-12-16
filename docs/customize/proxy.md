# Provider proxy

`cox proxy serve` holds the provider logins on one always-on host and forwards each lane host's requests upstream with
the account's credential. Lane hosts hold no provider login. `cox proxy enroll <host>` issues a host its token and
`cox proxy revoke <host>` withdraws it. Only hosts the store lists as lane hosts are served.

```sh
cox proxy serve --accounts accounts.json --tokens tokens.json
cox proxy enroll host-a --tokens tokens.json --host-store "$STORE_URL"
```

A lane host names the proxy with `COX_PROXY_URL` and `COX_PROXY_TOKEN`. The beat records whether the proxy answered,
and a host whose last beat found the proxy down is held. On each login check the chair also runs `cox proxy probe` on
the host, which asks the proxy now with the host's own token, so a proxy that died since the last beat holds the host
on that pass. A host whose probe cannot be read, or whose login shell does not hold the token, keeps its stored beat
record. A proxy that dies between two chair checks leaves the host claimable until the next one.

## Before the first lane uses the proxy

The smoke cases run against a fake upstream. They prove the proxy's own behaviour and not that a real CLI or provider
accepts what it sends. `proxy_inject.py`, `proxy_inject_gemini.py` and `proxy_refresh.py` each record that the
endpoint variables, upstream hostnames and OAuth token URLs were not checked against a real CLI or provider. Run these
once, on a lane host with no provider login, and treat a failure as a stop.

Build-time check, 2026-12-11: unknown. The session could not write a listener script outside the repository, so no
installed CLI was pointed at a local listener. `claude` was on the PATH and `gemini` was not. Nothing below is
verified against an installed version:

1. **Claude Code.** Set `ANTHROPIC_BASE_URL` to the proxy's `/claude` path and `ANTHROPIC_AUTH_TOKEN` to the host
   token, with `ANTHROPIC_CUSTOM_HEADERS` carrying `x-cox-run: <lane>/<run>` as the runner builds it. Send one
   prompt. Confirm a reply and one `proxy_usage` row with that lane and run. A row with lane `unknown` means Claude
   Code did not read the header variable as newline-separated `Name: value` lines.
2. **Gemini CLI 0.72.1.** Set `CODE_ASSIST_ENDPOINT` to the proxy's `/gemini` path for an OAuth account, or
   `GOOGLE_GEMINI_BASE_URL` for an API-key account. Send one prompt and confirm a reply and a `proxy_usage` row.
3. **OAuth refresh.** For each OAuth account, let the proxy refresh once against the provider's real token URL and
   confirm the accounts file holds a new access token at mode 0600.
