# Providers

This page settles what a provider profile controls: which tier a seat
runs on, how much effort it spends, its dollar ceiling, and which tools
it's allowed to call, per role.

## What a profile sets, per role

A provider profile is not one setting for the whole run. For each role —
builder, charter reviewer, adversary, arbiter, validator — the profile
sets:

- **tier** — which model tier fills that role.
- **effort** — how much of that tier's budget the role is expected to
  spend.
- **ceilings** — the dollar limit the role can't exceed before the node
  stops (see [Budgets](../methodology/budgets.md) for what happens
  then).
- **tools** — which tools that role is allowed to call at all.

Two roles on the same run can run on different tiers with different tool
lists; an adversary doesn't need the same tools a builder does, and
running it on a cheaper tier is a profile decision, not a code change.

## Which providers exist

`manifest.toml` names which providers are available and which are ready
to use:

```
claude-code = { status = "supported", profile = "providers/claude-code.yaml" }
codex       = { status = "planned" }
gemini      = { status = "supported", profile = "providers/antigravity.yaml" }
local       = { status = "experimental", profile = "providers/local-oss.yaml" }
```

`claude-code` is `status = "supported"` for every role. `gemini` is
`supported` for the review roles only: its profile,
`providers/antigravity.yaml`, drives the Antigravity CLI `agy` read-only,
and a team's profile puts review_phase, review_charter, review_adversary,
validate_phase and validate_chunk on it with `role_providers`, each role
naming that profile file; every other role stays on the team's own
runner. Routing is opt-in per host: the shipped `claude-code.yaml` routes no
role, so every role stays on Claude Code until a host's own copy of it adds
that block. `local` is
`status = "experimental"`: its profile, `providers/local-oss.yaml`, declares
its capabilities and puts the `cheap` tier on a local OpenAI-compatible
endpoint, but no runner drives it yet. `codex` is `status = "planned"`
and has no profile to point at.

`host_providers` moves a role on one machine only. It maps a host name to
the same role-to-profile-file map, and that host's entry overrides
`role_providers` there. A host is matched by its exact name, and another
host's entry is ignored. A profile file an entry names that cannot be loaded
stops the run at build time.

```yaml
host_providers:
  host-a:
    review_charter: claude-code.yaml   # host-a reviews on Claude Code; every other host keeps role_providers
```

## Where the profile lives

A provider profile is team configuration, not code. The checkout ships
defaults in `<checkout>/src/cartridges/providers/`; `cox install` points a
new machine at `claude-code.yaml` there. A team keeps its own profile
outside the checkout, in `<home>/providers/` or in the workspace, with
`catalog.yaml` beside it, and the machine profile's `provider_profile`
names it:

```yaml
# ~/.config/agent-tools/profile.yaml
provider_profile: <home>/providers/my-team.yaml
```

`cox setup doctor` fails its `home paths` row when `provider_profile` sits
outside both `<home>` and the workspace. Every machine that runs lanes for
the team uses the same profile, so the store it names is the same. See
[Install](../install/index.md#the-provider-profile) for the copy commands.

## The operator

The machine profile's `operator` key names the human the courier and
decisions address. It lives in `~/.config/agent-tools/profile.yaml`, not in
the provider profile. Its default is `operator`, so a profile that omits it
addresses "operator". Set it to a team role or a handle:

```yaml
operator: reviewer-on-call
```

The settings command flags operator-only rows with the field
`operator_only`. It also writes the older name `pat_only` with the same
value, for one release, so use `operator_only` in anything new.

## Where the detail lives

The shipped profile, `src/cartridges/providers/claude-code.yaml`, is
commented key by key: `tiers`, `classes`, `effort`, `budget_usd`,
`role_budget_usd`, `role_ceiling_usd`, `tier_overrides`, `defaults` and
`tools`. Copy it and change what your team needs.

One key it leaves at its default: `first_output_s`, how long a streamed
node call (every lane's) may print nothing before it fails as a call that
never started: a `command` that hangs instead of running claude shows up
as a quick, explained failure, not a silent hour. It is 600 seconds
unless set; `0` turns the bound off. [Install:
Providers](../install/providers.md) lists the providers and their status.
