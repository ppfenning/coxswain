# Several machines

This page shows how to run Coxswain lanes on more than one machine, launch
them from one place, and bring their work home to land. It assumes you have
run Coxswain on one machine.

## The model

The chair is the machine where you run `cox`. It keeps the workspace, which
holds your tickets and task records. It also does all landing. Other
machines only run lanes.

All machines share one run store. The store is a Postgres named by
`storage_url` in the provider profile. Add the driver to `cox` with the
`postgres` extra:

```sh
uv tool install --force --editable "<home>/installs/coxswain[postgres]"
```

`<home>` is the coxswain home, `~/.local/share/coxswain` by default. The
install replaces the extras `cox` had, so name each one you use, such as
`[postgres,lake]`.

With a local SQLite store, everything stays on one machine.

## Set up a lane machine

Do these steps on each machine that will run lanes.

1. Install Coxswain as in [Install](../install/index.md). Also clone each repo your initiatives target,
   at the same absolute path as on the chair, with its `.venv` and check
   tools. The lane reads the initiative's `repo:` path unchanged.
2. Install cox with the postgres extra, as above.
3. Use the same provider profile as the chair. It is team configuration and
   lives outside the code checkout, in `<home>/providers/` or the
   workspace; copy it there and point the machine profile's
   `provider_profile` at it. Its `storage_url` names the shared Postgres.
4. Put `claude` on the PATH of a non-interactive ssh shell, and log in.
   Set a git `user.name` and `user.email`.
5. Run `cox setup doctor`.

The `store` row of the doctor shows the store's kind and run count. It never
shows the URL.

From the chair, `cox setup doctor --host <name>` also runs `cox setup token
status --probe` on the host. That verb reads the host's own token file and
probes it with one turn. It adds a `claude token` row. The row reads like
this when the token is good:

```text
claude token     ok
```

When it is not, the row is the host's own reason, and the doctor exits 1.
A host with no token file reads like this:

```text
claude token: no token file at <path>
```

Run `cox setup token` on the host to store one. A token the host rejects
gives a `claude token: rejected: ...` row instead. A login can lapse on a machine nobody
types on, so a lane machine that worked last week can fail this check.
`cox route launch --on <host>` checks the host's login first, with
`claude auth status` rather than the token verb, and refuses to launch when
the host is not logged in.

A login watchdog also checks every lane host's Claude login over ssh every
30 minutes, timing out after 60 seconds, and records the result with the
host's beat. A host whose login has lapsed gets no new lanes; it stays in
the hosts table and its running lanes continue.

## Name the lane machines on the chair

On the chair, list the lane machines in the routing profile:

```yaml
lane_hosts:
  - {name: box2, ssh: user@box2, workspace_dir: /home/user/workspace}
```

`workspace_dir` is the workspace's absolute path on that machine.

`ssh` is a destination only. Put a port, user or key in your ssh config under
a Host alias, and use the alias here. Connect once by hand so the host key is
known.

Run the doctor on a lane machine from the chair with `--host`:

```sh
cox setup doctor --host box2
```

The doctor runs there over your own ssh config. The profile holds no keys.

## Name the account a lane host spends

Pacing is per provider account, so the chair needs to know which account each
lane machine spends. Name it as `provider:label`, for example `claude:work`.
The label is a name, never a secret. Set it in two places in the routing
profile.

On the chair, add `account` to a `lane_hosts` entry. That is how the chair
learns which account a remote host spends. On each lane machine, set the
top-level `account` key in that machine's own routing profile. That is how
the worker learns which account to meter and to hold at its stop.

A host that names none spends `claude:default`. The chair cannot see a
remote host's own profile, so a remote host its `lane_hosts` does not name
stays unknown to the chair. It is never guessed to be the default.

```yaml
# routing profile on the chair
account: claude:work
lane_hosts:
  - {name: host-a, ssh: host-a, workspace_dir: /srv/workspace, account: claude:work}
  - {name: host-b, ssh: host-b, workspace_dir: /srv/workspace, account: claude:spare}
```

```yaml
# routing profile on host-b
account: claude:spare
```

Here the chair and host-a spend `claude:work`, and host-b spends
`claude:spare`. Each account then has its own stop in the `accounts` map of
the pacing policy file.

Each worker publishes its own account's meter to the shared store. The chair
reads the newest meter per account from there. When an account reaches its
stop, the chair stops placing lanes on the hosts that spend it, and the
worker on such a host stops claiming. Hosts on other accounts keep claiming.
The worker logs the change when its account stops and again when it has room.
For the key format, the units and the fallback, see
[Policy](policy.md#per-account-pacing).

## Add a host to the shared table

Add the host to the hosts table in the shared store so placement can fill
it:

```sh
cox host add box2 --ssh me@box2 --capacity 3
```

`--capacity` is the lanes the host may run at once. An optional `--weight`
sets its share of new placements, and an optional `--capabilities` names
the list it can be matched on.

Once the table has rows, it decides: a host in the profile's `lane_hosts`
but not in the table is not a lane host. `cox host add` and a launch with
`--on` print a note naming such hosts. A launch
takes the host's workspace from its own beat (`cox host beat` on that
machine), else from the same-named `lane_hosts` entry. `cox setup doctor
--host` reads only `lane_hosts`; `cox host doctor box2` uses the table.

`cox host drain box2` stops launching on the host while its live lanes
finish; `cox host activate box2` makes it a lane host again. `cox host
list` prints one line per host: its state, capacity, beat age, and login.

## Launch a lane

Launch an epic on a lane machine with `--on`:

```sh
cox route launch epic --initiative work/<id> --on box2
```

The command allocates the run id on the chair. It copies `work/<id>` to the
host with rsync. It then starts the lane there over ssh.

A remote epic or decompose launch also copies the workspace's cartridges
directory to the host. The copy comes after the initiative copy and before the
harness and repo sync. It is mirrored, so a file removed on the chair is
removed on the host. The host's own copy is overwritten. After the copy the
launch compares the two directories by checksum. If they still differ, the
launch is refused and the message names the first differing file. A lane host
does not keep its own cartridge, and you do not copy it to each host by hand.

## Watch the lanes

The docket, `cox route status` and `cox runs top` list lanes that other
machines hold. Each one reads like this:

```text
<run> (on box2, since HH:MM, heartbeat Ns ago)
```

The docket is `cox route context`. Liveness comes from a lease in the shared
store. A second run of the same epic is refused on any machine.

A lane counts as lost only when its host has gone quiet and its own lease
heartbeat has been quiet for 10 minutes; a lost lane is marked lost and
relaunched on another host. Placement weighs each host's weight and
capabilities when it fills free lanes.

## Make a lane machine the resident chair

A lane machine can run the chair loop itself. `cox chair service --install
--host <name>` prints the steps that put the loop on that host as a
systemd user service; add `--apply` to run them instead of printing. `cox
chair service --status --host <name>` reports it.

Two steps stay with a person: `loginctl enable-linger` and `systemctl
--user enable --now`.

## Land the work

When the lane ends, bring its work home:

```sh
cox runs fetch <run>
```

This brings the lane's task records and log to the chair. It also fetches
its branches, `agents/<run>/*`, and its phase branches, `epic/<initiative>/*`,
from the host's repos, and the fetched run's approvals reach the ticket
files. Then run `cox runs land` as usual.

The [autonomous chair](autonomous-chair.md) does the fetch itself. It runs
`cox runs fetch` before it lands a remote lane.

The chair's copy of a ticket stays at its old state while the lane runs. The
land marks it done.

## Shared storage

With no settings, traces live under `runs/traces` and the Iceberg lake
under `runs/lake` on each machine. One machine needs nothing more.

For several machines, point `traces_url` and `lake_url` in the provider
profile at a shared path. An NFS mount works, if every machine has it at
the same absolute path. No new service is needed.

For object storage, use `s3://` URLs with a self-hosted S3-compatible
server, such as Garage. Add an `object_store` block to the provider
profile:

```yaml
object_store:
  endpoint: http://example.internal:3900
  region: garage
  access_key_env: GARAGE_ACCESS_KEY_ID
  secret_key_env: GARAGE_SECRET_ACCESS_KEY
  path_style: true
```

The profile names the environment variables that hold the key and secret.
It never holds the values. A literal key in the profile is refused.
`cox lake doctor` shows the endpoint and whether each variable is set.

To keep each step's patch, check logs and transcripts in object storage as
well as in the run folder, set `artifacts_url` the same way, for example
`artifacts_url: s3://<bucket>/artifacts`. One machine can use
`artifacts_url: file:///<folder>` instead. `cox runs artifacts <run>` lists
the keys a run wrote. Without the key nothing is uploaded.

`cox runs show <run>` prints a run's transcripts and `cox runs log <run>`
its check logs. Each copy is read from the run folder when the folder holds
it, and otherwise from the object the run's step rows name in
`artifacts_url`, checked against the size and sha256 its row recorded. So a
deleted or never-fetched folder reads wholly from the bucket, and a folder
missing some files reads the rest from there. When a local copy and its
stored object differ, a note on stderr says so. `cox setup doctor` has an
`artifacts root` row on a machine that sets the key: it writes a probe
object there, reads it back and removes it.

Check logs and transcripts may contain secrets that a check printed or an
agent read. Before upload, coxswain replaces two things with `***`. The
first is the value of every environment variable whose name holds TOKEN,
SECRET, PASSWORD, PASSWD or KEY. The second is the user and password part of
every URL. Other secrets can still get through, so keep the artifacts bucket
private to your machines and give them credentials scoped to that bucket.
An item the scrub changed is marked `scrubbed: true` in its step row. The
patch is never scrubbed: it is the change headed for git, stored byte for
byte, so a test URL such as `postgresql://cox:cox@localhost/db` in it is kept.
A patch the scrub would have changed is marked `holds_secret: true` instead,
and `cox runs artifacts` ends its line with `HOLDS A SECRET (stored raw)`.

`file://` artifacts need a filesystem with hard links. On SMB or some FUSE
mounts every upload fails, and each step row records the failure in its
`artifacts_error` field instead.

The chair raises one `artifacts_missing` alarm for a run whose rows record
that failure, but it only looks at rows from the last 24 hours. If the chair
is down for longer than that, a run that failed to upload in the meantime is
never alarmed. `cox runs artifacts <run>` still shows its `MISSING` lines, so
after a long chair outage, check the runs that finished while it was down.

### A Garage server

A single-node Garage on the tailnet needs one profile block. Replace `<host>`
and `<bucket>` with your own:

```yaml
object_store:
  endpoint: http://<host>:3900
  region: garage
  access_key_env: GARAGE_ACCESS_KEY_ID
  secret_key_env: GARAGE_SECRET_ACCESS_KEY
  path_style: true
traces_url: s3://<bucket>/traces
lake_url: s3://<bucket>/lake
artifacts_url: s3://<bucket>/artifacts
```

Garage 1.1 also needs two SDK settings. Without them the pyarrow S3 client
fails every upload with `invalid checksum algorithm`. Set both to
`when_required`:

- `AWS_REQUEST_CHECKSUM_CALCULATION=when_required`
- `AWS_RESPONSE_CHECKSUM_VALIDATION=when_required`

Keep the key, the secret and these two settings in one env file. Write them
as `export NAME=value` lines and set the mode to 600:

```bash
export GARAGE_ACCESS_KEY_ID=<key>
export GARAGE_SECRET_ACCESS_KEY=<secret>
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_RESPONSE_CHECKSUM_VALIDATION=when_required
```

```bash
chmod 600 <the EnvironmentFile path>
```

The file's path is the one `cox chair service` uses as `EnvironmentFile`.
Source it from the login shell's startup file on every machine. For zsh that
is `~/.zshenv`:

```bash
. <the EnvironmentFile path>
```

Lanes started over ssh get their environment from that file and from nothing
else. A file sourced only from an interactive startup file does not reach them.

A run reads the profile when it starts. It reads it again when it writes its
trace at the end. A run started before the file existed fails its trace write
with `object_store names env var ... which is not set`. The first trace in the
bucket comes from the first run started after the change.

Check the setup in three places:

- `cox lake doctor` shows the endpoint and whether both variables are set.
- `cox setup doctor` has a traces row that names the endpoint.
- The bucket listing shows a trace after one run.

Other URL schemes and cloud-specific sign-in come from plugins in the
`coxswain.storage` entry-point group. The [Plugins](plugins.md) page lists
the groups. Core names no cloud vendor.

Traces and the lake still stay local unless these are set.

## Land from any machine

The store holds each task's state, and the store is Postgres: the provider
profile's `storage_url` names it. `cox route status` prints
`work state: store` first. The ticket files are a copy written from the
store, so any machine can land.

The older `work_state: files`, in which the ticket files were the board, is
retired, and so is the local SQLite store. A profile that still says
`work_state: files` is told to remove the key. A profile whose store is not
Postgres is refused by every command that touches the board; `cox setup
store --store shared` configures one, and `cox setup store switch shared`
carries an old local store's rows over.

With the store as the board, a land on any machine checks that the task is
approved in the store. It holds a lease named `land:<task>` while it
merges. It moves the task to done with a compare-and-set. If another
machine landed the task first, the land stops before it merges anything.
The ticket file's `state:` is updated after.

The ticket files become a cache. After editing them by hand, `cox route
import` writes them to the store, and `cox route drift` compares the two.
This command also shows how they differ from the store:

```sh
python -m harness.store_cli regenerate-states <work_dir> --initiative <id>
```

Add `--apply` to rewrite their `state:` lines.

When the shared store already holds the lane's task records,
`cox runs fetch` brings only the lane's branches.

Every machine that lands needs a checkout of the workspace. Ticket bodies
stay in git.
