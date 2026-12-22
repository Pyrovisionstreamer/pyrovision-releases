# pyrovision-releases

The release workflows of Pyrovision. A release tag signed with a hardware key goes in, and a
published release comes out. An update reaches users only after three steps by the maintainer:

1. the tag signature;
2. a signature on `release.json`, the list of the release's files;
3. an approval on GitHub (environment `publish`).

The Windows installer is code-signed earlier, right after the tag check. A signed tag alone
therefore gives a company-signed installer, kept as a run artifact for up to 3 days. The tag
check passes only a tag above the published version and signed in the last 7 days. The Android
files are signed after a separate approval (environment `sign-apk`).

**State.** `build.yml` builds the Arch package, the TV app and their source files. It also builds
and tests deb and rpm packages, which aren't released. It has no Windows build job yet: a real
build stops when the tag names `windows`, and what this file says about the Windows installer
holds only in rehearsals until that job exists. A repository variable, `PV_STUB_PAYLOAD`, makes
a stub build for rehearsals; every step refuses a stub under the production namespace.

`OPEN.md` and `REHEARSAL.md`, cited below and in comments, are the maintainer's working notes and
aren't published here. "You" is the maintainer.

## What is here

| Path | What it does |
|---|---|
| `.github/workflows/build.yml` | started with a tag: checks your tag signature, builds the Linux and TV files (a stub in a rehearsal), signs Windows files through Azure (rehearsals only for now; skipped while unset) and, after your tap, the Android files (environment `sign-apk`), writes `release.json` |
| `.github/workflows/publish.yml` | started with the build's run number and your signature: checks both, waits for your approval in environment `publish`, then R2, the release page, branch `updates`; or, with `finish_r2`, copies a release already on branch `updates` to R2 ("Time limits") |
| `.github/workflows/daily.yml` | once a day: re-checks the published update files, the release pages, and that the source repo lists no release |
| `tools/release-verify-tag.py` | unchanged copy of the product repo's `scripts/release-verify-tag.py` at `868e30d0` (blob `ebbd1ca3`) |
| `tools/releasejson.py` | the design's byte and field rules for `release.json` (sections 1 and 6), shared by the next three |
| `tools/make-release-json.py` | writes `release.json`; where each field comes from is in its header. `check-fresh`: the tag check's "above what is published, signed in the last 7 days" |
| `tools/main-signers.sh` | fetches `allowed_signers` (and, for publish, `root/`) from `main` as it is now, for the tag check and publish (a re-run keeps its run's commit, whose copy may still list a retired key; OPEN.md 48) |
| `tools/check-files.py` | each file's name, size and SHA-256 against `release.json`; its place after the published one; the app's link pins; no stub in production; above the published seq, by at most 1000 (publish only; "The seq rule") |
| `tools/summary.py` | the approval summary (version, channel, source commit, build run, files, every download address, first 12 characters of the SHA-256) and the release page's notes |
| `tools/r2-upload.sh`, `tools/github-release.sh`, `tools/commit-updates.sh` | the three publish steps; each checks what is already there first |
| `root/`, `tools/check-root.py`, `tools/commit-root.sh` | the update client's roots 1, 2, ... with their signatures, the check that root 1 is the one the Host has built in and each later one is signed by the keys of the root before it, that `allowed_signers` holds the newest root's release keys and `release.json` names that root, and the step that puts them on branch `updates` before the release |
| `local/release-cut.sh`, `local/release-sign.sh` | your two commands on your PC (tag and push; sign `release.json`) |
| `allowed_signers.template` | copy to `allowed_signers` and add your keys |
| `tests/` | `python3 -m unittest discover -s tests` (git, ssh-keygen, jq, bash; PyYAML for the workflow rules). The `release-sign.sh` tests give the script a pseudo-terminal of their own (Linux), so the suite runs without one |

## A release, in short

1. You: `local/release-cut.sh 0.3.0 notes.txt` (PIN and touch, then touch). It needs
   `PV_PUBLIC_REPO`, `PV_SOURCE_REMOTE`, `PV_CHECK_HISTORY`, `PV_TAG_NAME` and `PV_TAG_EMAIL`
   set: no defaults until adoption. The last two are the tagger written into the public tag
   for good: `Pyrovision` and `release@pyrovision.app` (your decision of 2026-12-11; that
   address must exist or forward before the first public tag: people may write to it). The
   script takes only a plain name and a `release@`, `noreply@` or `no-reply@` address, and shows
   them before the PIN. The last line of `notes.txt` names what the release is for, for
   example `Platforms: linux, android` (the order is windows, linux, android). A release must
   have every file of each platform named there and none of another.
2. Agent: starts `build.yml` with `v0.3.0`, within 7 days of your tag; it runs to the end with
   no step of yours (the Windows files are code-signed through Azure on the way), except when
   the release carries an APK: then you approve the job "Android files signed" on the phone
   (environment `sign-apk`), within a day. The agent downloads the artifact `release` when
   the run is green.
3. You, in a terminal window: `local/release-sign.sh release.json`. Before the key it shows every
   download address. It refuses a `release.json` whose seq you already signed for another file
   ("The seq rule"). It asks `Sign it? ... [y/N]` (default no) before it writes its sign log
   line; then PIN and touch. It prints 12 characters and one base64 line. Without a terminal
   (a pipe, an agent's shell) it refuses to start.
4. Agent: starts `publish.yml` with the build's run number and that base64 line, within 72
   hours of the build (publish refuses an older `release.json`: build again).
5. You, on the phone: open the waiting run, read the summary of the job "signature and files",
   check that the 12 characters are the ones step 3 printed **last**, and the build run, approve.

What each of your steps opens:

| Your step | What it opens alone |
|---|---|
| the tag (PIN and touch, then a touch to push) | the build and **the Azure code signing**: a company-signed installer exists as a run artifact, with no further human step. For 7 days, and until the version is published, the bot's token can start this build again ("Re-run all jobs" or a new start), and each such build signs again; after that the tag check refuses the tag before any signing. A re-run of single jobs or of failed jobs only signs nothing: the signing jobs run only when the tag check ran in the same attempt (OPEN.md 46). That holds on GitHub only once REHEARSAL.md test 22 steps 2a and 4 have passed |
| your approval on `sign-apk` (phone; only a release with an APK) | the Android files signed with the app key and the Play upload key |
| your signature on `release.json` (y, PIN and touch) | nothing yet: publish still waits for your approval |
| your approval on `publish` (phone) | the release page, R2 and branch `updates`: what Hosts install |

## Time limits

GitHub deletes a run's artifacts after the days set in `build.yml`; publish refuses an old
`release.json`. So, counted from the build:

| Wait | Limit | Why |
|---|---|---|
| your signature on `release.json`, the publish, your tap on `publish` | 72 hours from the end of the build | publish refuses a `release.json` written more than 72 hours ago, and the artifacts `files` and `release` (with the code-signed installer) are kept 3 days, no longer |
| the code-signed Windows files between two jobs of one run | 1 day | read minutes later in the same run, or after your tap on `sign-apk` (a release with an APK): with the Windows files signed, tap within a day, or build again; the shortest GitHub allows. Without the Azure signing, the unsigned APK is kept 7 days |
| your tag, to the start of its build | 7 days | the tag check refuses a tag signed more than 7 days ago (by the date inside the signed tag), and a version that is already published: cut the next version |

Missed a window? Nothing was published. Cancel or reject the publish that still waits (phone:
the run > Cancel workflow, or Review deployments > Reject): a waiting publish holds back later
publishes. Builds do not wait for you (`sign` has no reviewer), except at `sign-apk` in a build with an APK. GitHub keeps only one run waiting behind a running one of the same group (per
tag for builds, one group for publish): starting a third cancels the one that was waiting, so
start them one at a time. To repeat a failed build, use "Re-run all jobs" (unconfirmed on GitHub until
REHEARSAL.md test 22 step 5) or a new start:
"Re-run failed jobs" and a re-run of one job skip the build and both signing jobs unless the
job "tag signature" itself failed, since each of them runs only when the tag check ran in the
same attempt (OPEN.md 46). Then start the build again (the same tag is fine while it is at most
7 days old and its version is not published; the new build code-signs the installer again, and
you sign its new `release.json`; past that, cut the next version). GitHub's pages name no limit on how long a job may wait for a
reviewer (OPEN.md 37); for publish the 72 hours come first.

Never re-run a green build you still want to publish. After the re-runs of REHEARSAL.md test 22
(2026-12-17) the build's artifacts were gone, so publish had nothing to download. Start a new
build and sign its `release.json`.

A publish that stopped halfway (reviews 3 and 4; checked with the stand-ins in
`tests/test_pipeline.py`, `test_half_publish_never_blocks_the_next_version` and
`test_finish_r2_after_a_publish_that_stopped_after_its_commit`):

| It stopped | What Hosts show | Fix |
|---|---|---|
| before the release page (R2's write-once files) | nothing | start the same publish again within 72 hours of the build. After that the version is used up once anything of it is on R2: take the next version; it publishes normally |
| after the release page, before or at the commit on branch `updates` | today nothing. Once the app reads this repo's release list (OPEN.md 4, review 4 M2), after 2 days: "An update or a withdrawal may be hidden from this PC.", until a later version is published | the same as above; the page of the used-up version stays. Publish the next version soon |
| after that commit (R2's channel file, the archive copy) | at the next check a note that R2 is behind; after 2 days "Updates are blocked: R2 answers an older or conflicting manifest for public.json. Withdrawals may be hidden." | at any age, with no build files and no new signature: start `publish.yml` with `finish_r2` = the channel (`public` or `testers`) and `run_id`, `sig_b64` empty; approve on the phone. It checks your signature on the file on branch `updates`, and copies that file to R2 only if R2 already holds the same release's `release.json`, byte for byte. The daily check fails with `<channel>: R2 is behind branch updates (...)` and names this fix. Starting the same publish again also works while the build's files are kept (3 days) |

The phone steps: the phone's browser > `pyrovision-releases` > Actions > publish > Run
workflow; the agent can also start it with the bot's token. Your tap is the same as for a
publish: Review deployments > `publish` > Approve. If you signed the used-up version's
`release.json`, the next version's first build gets the same seq and `release-sign.sh` refuses
it: build again with the `seq_after` it names ("The seq rule").

A later version is never stopped by an abandoned half publish: publish writes branch `updates`
before R2's channel file, so R2 never runs ahead of `updates`, and it compares R2's channel file
with the new release before its first write.

## The seq rule

Each channel's update file carries a number, `seq`, that only grows: a Host takes a file only
if its seq is above the one it holds. The build sets seq to one more than the published one.
Two different `release.json` files with your signature and the same seq would let whoever
holds the second one serve it to some Hosts (they would then see two answers, and stop), so:

- **`release-sign.sh` keeps a sign log** (`~/.local/state/pyrovision/signed.log`, or
  `PV_SIGN_LOG`): one line per signature, namespace, channel, seq and the file's SHA-256. The
  line is written before the key is touched. A second, different file for a seq in the log is
  refused before the PIN, with the number to build after.
- **It asks before it writes that line** (`[y/N]`, default no): a wrong file costs nothing. When
  it refuses, the `seq_after` it names is the refused seq, or the first number above it whose
  next seq is free in the log.
- **The build takes `seq_after`** (a workflow input, empty by default): seq becomes one more
  than the larger of `seq_after` and the published seq. A value more than 999 above the
  published seq stops the build.
- **Publish accepts gaps**: any seq above the published one, by at most 1000. A seq you signed
  and never published is skipped for good; it is never used again.

If the log is lost (a new PC, a wiped home folder), `release-sign.sh` says
`no sign log at ... yet` and cannot refuse. Then build with `seq_after` above every seq you may
have signed (the highest published seq plus the number of signatures you remember, or simply
published + 100). What is left (OPEN.md 29): a signed file that was never published stays
valid until a higher seq is published, so publish soon after you sign; and a second PC with
its own log does not see the first one's.

## What your PC trusts

- **The snapshot repo is not trusted.** Agents make and write it, so `release-cut.sh` uses only
  its objects and one plain value of its config file (`remote.github.url`, read without
  includes); the tagger comes from `PV_TAG_NAME` and `PV_TAG_EMAIL`. It fetches `main` into a new repo in a temporary folder and signs, checks and pushes
  from there: no hook, url rule or `gpg.ssh.program` of the snapshot repo runs or applies, and
  the key is used only by `/usr/bin/ssh-keygen`. One git program still runs inside the snapshot
  repo: the fetch's `upload-pack`, which reads that repo's config; git ignores the one setting
  there that names a program (`uploadpack.packObjectsHook`) unless it is in your own config,
  and the test checks that (OPEN.md 40); the push goes to `PV_SOURCE_REMOTE`
  written out in full, with `--atomic`. Before the push the tag is checked twice: by the build's
  own tag check and by `ssh-keygen -Y verify -n git` against your `allowed_signers`. Nothing is
  written to the snapshot repo.
- **Your own git and ssh settings are not read either** (`~/.gitconfig`, the system git config,
  `~/.ssh/config`): it costs nothing, and those files are yours but any program running as you
  could change them.
- **Your shell's environment is not passed on.** Both scripts start again in an empty
  environment (`env -i`) with a fixed list: `HOME`, `LANG`, `TZ=UTC`, `PATH=/usr/bin:/bin`,
  `TERM`, `TMPDIR` and their own `PV_*` settings. So `BASH_ENV`, `ENV`, `PYTHON*`, `GIT_*`,
  `SSH_*` and `LD_*` reach no program they run, and Python runs with `-I`. They start with
  `bash -p`, which ignores `BASH_ENV`, when you run them by path (`local/release-cut.sh`);
  started as `bash local/release-cut.sh`, bash reads `BASH_ENV` once before the script, so run
  them by path. `PV_CHECK_HISTORY` runs in that clean environment too.
- **What this cannot protect against: a program running as your user.** An agent that runs as
  you can change these scripts, `PATH`, your shell's start files or the key files, and can ask
  the key for a signature at any moment; the scripts cannot tell. The protection there is
  outside the scripts: agents run as another user or in a sandbox that cannot write this
  checkout, `~/.ssh` or your shell files, and you touch the key only right after a prompt of
  your own command. That is a setting of your PC, not of this repo (OPEN.md 40).
- **One key, two uses (your decision of 2026-12-11).** Each YubiKey's release key signs both
  your tags and `release.json`.
  The SSH signature namespace keeps them apart: a tag signature is made in namespace `git`
  (git itself names it; `release-cut.sh` runs only the system `ssh-keygen`, through git), a
  `release.json` signature in `pyrovision-release` (`release-sign.sh` refuses any other
  namespace than the two release ones). The checks ask for the namespace: build.yml accepts a
  tag only in `git`, publish and the app accept `release.json` only in `pyrovision-release`. So
  a touch you give for a tag cannot become a `release.json` signature through these scripts.
  Through another program running as you it can (the point above); a second key per YubiKey
  would not change that, because both key files sit in the same folder. You chose one key
  (OPEN.md 40). With no reviewer on `sign`, a touch diverted by such a program onto a tag (and
  a push) is enough for a company-signed installer.

## Settings checklist

Done by you, on the phone, for the real repos and again for each throwaway rehearsal repo.
"Ruleset" means Settings > Rules > Rulesets in the repo: a named set of rules for branches or
tags that GitHub enforces on every push.

### Organisation

- [ ] Base permission for members: "No permission" (being a member opens nothing by itself).
- [ ] Member privileges: members cannot create repositories.
- [ ] Personal access tokens: fine-grained tokens allowed (the bot needs them), and "Require
      approval" of fine-grained tokens on: a bot token then shows "pending" until you approve
      it in the organisation's settings (Personal access tokens > Pending requests).
- [ ] Personal access tokens: classic tokens **restricted** (not allowed to reach the org).
- [ ] Bot account: a member; role "Write" on the releases repo only, none on the source repo.
      Its password and second factor stay with you.
- [ ] Your own sign-in: passkey on the phone. No YubiKey and no SSH key on your account.

### Source repo (`pyrovision`)

- [ ] Created empty (no README): the first `local/release-cut.sh` push lands on an empty `main`.
- [ ] Actions switched off (Settings > Actions > General > Disable actions).
- [ ] No collaborators.
- [ ] Ruleset on `main`: block force pushes, restrict deletions.
- [ ] Ruleset on tags `v*` and `drop-*`: restrict updates, restrict deletions.
- [ ] Deploy keys: the touch-only key of each YubiKey (`pv-push-y1.pub`, `pv-push-y2.pub`),
      "Allow write access" on. A new organisation has deploy keys off: organisation Settings >
      Member privileges > Deploy keys > Enabled. (Fallback if GitHub refuses the keys:
      REHEARSAL.md test 1.)
- [ ] The tagged commit holds `VERSION` (and, for a drop, `engine/UPSTREAM` with the engine's `release=`):
      `tools/release-verify-tag.py` reads them.

### Releases repo (`pyrovision-releases`)

- [ ] Branches `main` and `updates` exist before the branch rules below are switched on.
      `updates` holds only `v2/` (and may hold a README); never a `.github` folder. Publish and
      the daily check stop when it holds anything else.
- [ ] Deploy keys: none on this repo (plan 4.4).
- [ ] Ruleset on `main`: require a pull request before merging; bypass list empty (you too);
      block force pushes; restrict deletions.
- [ ] Ruleset on all branches: restrict creations; bypass list empty.
- [ ] Ruleset on `updates`: block force pushes; restrict deletions; **restrict updates**, with
      "GitHub Actions" on the bypass list if the "Add bypass" dialog offers it (REHEARSAL.md
      test 16: then only the publish job can move `updates`, and a merged pull request into
      `updates` is refused). If it is not offered: leave "restrict updates" off; the rule
      below and the checks in publish and daily remain (OPEN.md A).
- [ ] Never merge a pull request whose base is `updates` (or anything but `main`). A workflow
      file that lands on `updates` could be started there by the bot with write rights.
- [ ] Ruleset on all tags: restrict updates; restrict deletions.
- [ ] Settings > General > Releases: immutable releases on.
- [ ] Settings > Actions > General: allow only the actions this repo uses (`actions/checkout`,
      `actions/upload-artifact`, `actions/download-artifact`, `azure/login`); require actions to
      be pinned to a full-length commit SHA; workflow permissions "Read repository contents";
      "Allow GitHub Actions to create and approve pull requests" off; approval required for
      fork pull request workflows from all outside collaborators (this covers outsiders only,
      not the bot, a member: harmless while no workflow here runs on pull requests).
- [ ] Environment `sign`: deployment branches: selected, `main` only (a branch rule). "Allow
      administrators to bypass" off. **No required reviewer** (your decision of 2026-12-11,
      OPEN.md 31): the Windows signing asks no one; your phone approvals are at `publish` and,
      for a release with an APK, at `sign-apk`. No secret: the Azure
      signing uses the job's identity and the variables below. The Android keystores are never
      here (environment `sign-apk`, below).
      What keeps the Azure identity to tags you signed, with no reviewer (OPEN.md 46): (1) this
      branch rule: only a run on `main`, whose workflow files change only through a pull request
      you merge, gets into `sign` (REHEARSAL.md test 10); (2) in `main`'s `build.yml`, the job
      "Windows files signed through Azure" runs only on `main` and only after the tag check
      passed (a tag signed by a key in `allowed_signers` on `main` as it is now, on the source
      repo's `main`, its version above every published one, signed at most 7 days ago; tests
      14 and 14b). Within those 7 days, and until the version is published, the bot's token can
      build that tag again: each such build makes a fresh company-signed installer of it.
- [ ] Environment `sign-apk` (your decision of 2026-12-11, OPEN.md 47): required reviewer you;
      "Prevent self-review" on; "Allow administrators to bypass configured protection rules"
      off; deployment branches: selected, `main` only. Secrets `APK_APP_KEYSTORE` and
      `APK_UPLOAD_KEYSTORE` (each the keystore file in base64), `APK_APP_PASSWORD`,
      `APK_UPLOAD_PASSWORD`; in no other environment and not as repository secrets. The job
      "Android files signed (waits for your approval)" runs here, after the tag check, only on
      `main` and only for a release with an APK (REHEARSAL.md test 25).
- [ ] Environment `publish`: required reviewer you; "Prevent self-review" on; "Allow
      administrators to bypass configured protection rules" off; deployment branches: selected,
      `main` only. Secrets `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`.
- [ ] Repository variables (not secret; only an admin can change them):

  | Variable | Value |
  |---|---|
  | `SOURCE_REPO` | `Pyrovisionstreamer/pyrovision` (a rehearsal: the throwaway source repo) |
  | `PKG_BASE` | `https://pkg.pyrovision.app` (a rehearsal: the staging bucket's public address, REHEARSAL.md S14) |
  | `R2_ENDPOINT`, `R2_BUCKET` | the bucket's S3 address and name, as repository variables; unset: publish stops, except in a staging rehearsal, where nothing goes to R2 |
  | `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SIGNING_ENDPOINT`, `AZURE_SIGNING_ACCOUNT`, `AZURE_SIGNING_PROFILE` | the Entra app and the Artifact Signing account and profile; any unset: signing is skipped (stub round only) |
  | `RELEASE_NAMESPACE` | rehearsal only: `pyrovision-release-staging` |
  | `PV_STUB_PAYLOAD` | rehearsal only: `1`. Never on the real repo |
  | `RELEASE_TARGET` | only if REHEARSAL.md test 4 fails: `main` |
  | `PV_SHOW_OIDC_CLAIMS` | `1` only for REHEARSAL.md tests 10, 10c, 8, 13 and 25 (each says when to add and delete it) |
  | `PV_PROBE_PUBLISH_ENV` | `1` only for REHEARSAL.md tests 10b and 25 (each says when to add and delete it) |
  | `PV_SIGN_APK` | `1`: the Android files are signed in `sign-apk` (your tap). Unset: they are not; a stub round goes on with a warning, a real build stops |
  | `APK_CERT_SHA256` | a rehearsal only: the SHA-256 of its test app key's certificate (REHEARSAL.md S16). The production namespace ignores it and takes the value in build.yml |
  | `APK_UPLOAD_ALIAS` | the upload key's alias in its keystore; unset: `upload` |
  | `APK_UPLOAD_CERT_SHA256` | the SHA-256 of the upload key's certificate, 64 lower-case hex digits: `sign-apk` stops on an App Bundle signed with another key. Unset: a warning, and the job page shows the certificate |
  | `PV_PROBE_SIGN_APK_ENV` | `1` only for REHEARSAL.md tests 10, 10c and 25, then delete it |
- [ ] `allowed_signers` made from `allowed_signers.template`.
- [ ] Azure: a federated credential on the Entra app with the subject that test 8 printed,
      copied, never typed, and only when that job's summary says **FIT TO COPY** (the subject
      ends `:environment:sign` and the subject template is GitHub's default). Why this holds
      even though the bot's token can change the template: only a job that passed environment
      `sign`'s rules carries `environment:sign` in its subject, whatever the template; a
      changed template either gives the same text (harmless) or another subject, which Azure
      refuses (REHEARSAL.md test 13).
- [ ] Bot tokens on the PC: one fine-grained token for the releases repo with only "Actions:
      read and write"; one for the bot's own copy (fork) of the releases repo only, with
      "Contents: read and write" and "Workflows: read and write" (needed to push a workflow
      change). Neither has "Deployments", so neither can approve a publish. The first one can
      still switch `daily.yml` off and delete run logs: the daily check is no control against
      the bot.

## Changing a release key

1. Make the next root without the old key, and sign it (OPEN.md 14).
2. In one commit on `main`, add `root/N.json` and `root/N.json.sig`, and set `allowed_signers` to
   that root's release keys. The build and publish stop while the two differ. A build made before
   this commit can't be published: start a new one.
3. Update your releases checkout and `~/.config/pyrovision/allowed_signers`.
4. Release on both channels, one straight after the other. The first release puts the new root
   out, and Hosts then ignore a manifest signed by the old key. While a channel's last release
   is signed by the old key, the daily check is red and `finish_r2` refuses that channel.

## Changing a workflow

An agent pushes the change to the bot's fork and gives you the compare link and the id of its
last commit. You open the pull request, read the diff, check that the id on the merge screen is
the one you were given **and that the base branch is `main`**, and merge, on the phone. No
workflow here runs on pull requests.
