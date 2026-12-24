# Run a mobile bug bash

Use `qa` for the build and session. Read [Installation](installation.md) if
`qa version` fails, then run `qa whoami` to confirm the workspace.

## Choose a startup target

For an on-demand build from source already available in the session workspace,
start with `--platform` alone. This starts an empty device on that fixed
platform; don't ask for an upload or change platforms later. Mo should inspect
the source and infer standard project or scheme settings rather than ask the
user to configure them. A normal `qa start` does not snapshot uncommitted local
working-tree files; if the user requires those files, report that blocker
instead of claiming they were included.

Use a prebuilt selection below only when the user wants an app installed at
startup.

Obtain an Android APK or iOS simulator `.app` from the repository's build
instructions or CI. Ask for the artifact if it isn't available. Don't deploy
or change the app's backend without permission. Mo's device must be able to
reach the app's test backend; don't assume a web tunnel routes device traffic.

For an existing Android build, run `qa assets list --platform ANDROID --channel checkout`.
For iOS, run `qa assets list --platform IOS --channel checkout --build-target simulator`.
Set `platform`, `channel` and `tag` from the selected result, using its immutable
tag. For a new build, upload and keep the returned selection. These shell
examples use `jq`:

```bash
build_json=$(qa assets upload ./app.apk --channel checkout)
platform=$(jq -er .platform <<<"$build_json")
channel=$(jq -er .channel <<<"$build_json")
tag=$(jq -er .tag <<<"$build_json")
```

For iOS, replace `./app.apk` with the simulator `.app` directory. Read
[Mobile builds](mobile-builds.md) for aliases, retries, downloads and deletion.
Keep the tag fixed for the run. Start Android and iOS as separate sessions
unless the user wants both tested in one. A paired session needs the same
channel and tag on both platforms: pass the same explicit `--tag` to both
uploads, because omitting it generates a different tag for each. Avoid commas in
the channel and tag; they separate `--target` fields.

Check the selected build before starting a device session:

```bash
qa doctor --platform "$platform" --channel "$channel" --tag "$tag"
```

Resolve failed checks before starting. This checks access and build compatibility;
it doesn't allocate a device or prove the app can launch.

## Start and follow

Prepare the brief with the app, selected build, goal, test account, allowed
data and prohibited actions. Include native behavior requirements when in scope,
such as first-run permissions or deep links. Confirm [effort](brief.md#effort).
Use [Authentication](authentication.md) for a saved environment or securely
provisioned `--env-file` / `--env-var` credentials; keep values out of the brief.

For a selected prebuilt app, start with its exact build, not only its name in
the brief:

```bash
session_json=$(qa start "$brief" --effort "$effort" \
  --platform "$platform" --channel "$channel" --tag "$tag")
```

Paired sessions are default-off per organization. To test both builds in one
session, check each with `qa doctor` and pass two `--target` values: the
`android` slot first, then `ios`. Each can include `provider` and `device-model`.

```bash
session_json=$(qa start "$brief" --effort "$effort" \
  --target "slot=android,platform=android,channel=$channel,tag=$tag" \
  --target "slot=ios,platform=ios,channel=$channel,tag=$tag")
```

After either start, extract the session for follow-up and stopping:

```bash
session_id=$(jq -er .sessionId <<<"$session_json")
web_url=$(jq -er .webUrl <<<"$session_json")
```

If the server rejects the pair or reports a startup target conflict, keep the
original request ID and report the rejection; don't start one platform instead.
A different device selection requires a new request.

Optional-build starts are default-off per organization; an operator should
enable them only after compatible Trigger workers are available. Start with
`--platform` only; extract `sessionId` and `webUrl` as shown above:

```bash
session_json=$(qa start "$brief" --effort "$effort" --platform "$platform")
```

If the user asks Mo to build and install an app during this run, use the
current-session mobile install flow; if it is unavailable, report that blocker
rather than asking for a new session.

`qa start` generates a startup request ID. To choose one before starting, pass
a UUID with `--request-id "$request_id"` and keep it until the outcome is known.

Share `web_url` and [follow the session](../SKILL.md#follow-the-session).
Answer non-secret questions with `qa send` and the question ID. Add new credentials
with [session secrets](authentication.md#add-session-secrets), then send only their
variable names. Don't put secrets in chat. If startup is uncertain, use
[startup recovery](session-control.md#recover-startup) before retrying; don't start
a web session instead.

## Finish and recheck

After testing and reproductions finish, follow the
[common CLI finish sequence](../SKILL.md#workflow-at-a-glance) for report and
full-transcript review, warranted follow-up, and stopping. Include the platform,
channel, immutable tag, findings, uncovered scope and session link in the mobile
handoff. Report missing screenshots or video. Leave uploaded builds in place
unless deletion was requested.

After landing a fix, use [triage](reports.md#triage-findings) to record it when
authorized. `qa bugs fix` doesn't install a new binary or verify it. If the user
requests a recheck, upload a new tag and start a new mobile session with the
original reproduction requirements. Keep the original build and report for
comparison. If it reproduces the bug, reopen the original finding when authorized
with `qa bugs reopen <original-session-id> <original-bug-id>`. A blocked or
incomplete recheck leaves its status unchanged. Call the fix verified only after
a passing recheck.
