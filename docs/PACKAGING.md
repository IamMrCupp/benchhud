# Packaging

benchhud ships as a native app built with [Briefcase](https://briefcase.readthedocs.io/).
That means a signed **macOS** `.app`, an **Ubuntu** `.deb`, and a **Windows** MSI
built by CI.

All config lives in `pyproject.toml` under `[tool.briefcase]`. Name, version,
licence and dependencies come from `[project]`, since Briefcase reads PEP 621.
The Briefcase section only holds what a bundle adds on top of a wheel: bundle
ID, icon, camera permission, the macOS floor and the Ubuntu runtime libraries.

---

## Why a bundle, not `uv run`

On macOS, camera access is granted **per app**. When you launch benchhud from a
terminal, it isn't the app asking. The terminal is, and depending on how it was
launched, it may never show a prompt at all. OpenCV then logs `not authorized to
capture video`, and the scope drops to the synthetic feed.

A bundle carries its own identity (`com.iammrcupp.benchhud`) and its own
`NSCameraUsageDescription`. So macOS asks once, *"benchhud would like to access
the camera"*, and remembers the answer under **Privacy & Security → Camera**.

`uv run benchhud` is still the dev loop. Use the bundle to test anything that
touches a camera on a Mac.

---

## Build (macOS)

Needs Xcode command-line tools and [uv](https://docs.astral.sh/uv/).

Every command here names the Briefcase CI builds with (`BRIEFCASE_VERSION` in
`.github/workflows/ci.yml`). When that pin moves, the version here moves with
it. That's the same Briefcase, not the same build: Briefcase bundles the Python
it runs under, and CI uses 3.13 while `uvx` takes whatever Python it finds. Add
`--python 3.13` after `uvx` when a local bundle has to match a release, and
`-c packaging/briefcase-constraints.txt` to pin Briefcase's own dependencies the
way CI does (dmgbuild among them, which lays out the `.dmg`).

```sh
uvx briefcase@0.4.8 create macOS app    # first time, or after dependency changes
uvx briefcase@0.4.8 build macOS app     # ad-hoc signed .app in build/
uvx briefcase@0.4.8 run macOS app       # build + launch
```

To sign with the Developer ID (you need this for the camera grant to stick, see below):

```sh
uvx briefcase@0.4.8 package macOS app -p zip --no-notarize \
  --identity "Developer ID Application: AARON MICHAEL CUPP (C4MTP3Z42F)"
```

This signs `build/benchhud/macos/app/benchhud.app` in place, with hardened runtime
and the camera entitlement, and writes `dist/benchhud-<version>.app.zip`.

### A notarized `.dmg`, for other Macs

Every release carries one, built by CI: `benchhud-<version>.dmg`, signed with
the Developer ID, notarized and stapled — the image and the app inside it —
then checked with `spctl` and `stapler` the way Gatekeeper will on someone
else's Mac. The rest of this section is how to make one by hand.

CI signs with five repository secrets: `APPLE_CERTIFICATE` (the Developer ID
Application certificate and key as a base64 `.p12`), `APPLE_CERTIFICATE_PASSWORD`,
and an App Store Connect API key for the notary service — `APPLE_API_KEY` (the
key id), `APPLE_API_ISSUER` and `APPLE_API_KEY_P8` (the `.p8` file's contents).
Pull requests never see them and stay ad-hoc signed.

The zip above only works on the Mac that built it. On any other Mac, Gatekeeper
blocks an app that Apple hasn't notarized. To hand benchhud to someone:

```sh
uvx --from briefcase==0.4.8 python packaging/macos/package_dmg.py \
  "Developer ID Application: AARON MICHAEL CUPP (C4MTP3Z42F)"
```

**Not `briefcase package -p dmg`.** That one staples the ticket to the disk
image and stops. The app inside was sealed in before Apple had seen it, so the
copy that lands in Applications has no ticket, and Gatekeeper has to reach
Apple on first launch — which a Mac that's offline at that moment can't do
(#426). The script does it in the order that staples both:

1. `briefcase package -p zip` signs the app, has Apple notarize it, and staples
   the ticket to the app in `build/`.
2. The script builds `dist/benchhud-<version>.dmg` around that stapled app,
   laid out as Briefcase lays its own. Nothing signs the app again: a new
   signature is a new app as far as the ticket goes.
3. The image is signed, notarized and stapled.

That's two trips to Apple, not one. The single trip took about ten minutes the
first time, most of it the upload and Apple's queue.

It needs a notarization credential in the keychain, saved once per Mac. Briefcase
looks for a profile named `briefcase-macOS-<team id>`:

```sh
xcrun notarytool store-credentials --team-id C4MTP3Z42F briefcase-macOS-C4MTP3Z42F
```

It asks for the developer Apple ID and an **app-specific password** (made at
account.apple.com, under Sign-In and Security), not the Apple ID password. Keep
that password in the password manager: Apple shows it once, and revokes it when
the Apple ID password changes.

If `store-credentials` fails with `403 ... A required agreement is missing or
has expired`, the Apple ID and password are fine. Apple has updated the Developer
Program License Agreement and the account holder has to accept it at
developer.apple.com/account. After accepting, the notary service took about six
minutes to catch up.

Check the result:

```sh
xcrun stapler validate dist/benchhud-<version>.dmg
spctl -a -vv -t open --context context:primary-signature dist/benchhud-<version>.dmg
xcrun stapler validate /Volumes/benchhud*/benchhud.app   # with the image mounted
```

`spctl` should say `accepted` and `source=Notarized Developer ID`. Before
notarization the same check says `rejected`, `source=Unnotarized Developer ID`.
The last line is the one `spctl` can't stand in for: with no ticket on the app,
`spctl` asks Apple and still says `accepted`, as long as the Mac is online.

### The JIT entitlement (terminal panel)

The terminal panel draws in QtWebEngine, and Chromium's JavaScript engine needs
JIT memory under the hardened runtime. `pyproject.toml` grants
`com.apple.security.cs.allow-jit`, and Briefcase signs every binary in the
bundle with it, the `QtWebEngineProcess` helper included. Without it the
renderer logs `V8 process OOM (Failed to reserve virtual memory for CodeRange)`
and the panel stays blank.

Briefcase writes `Entitlements.plist` when it **creates** the bundle, so after
changing entitlements, `update` isn't enough. Recreate it:

```sh
rm -rf build/benchhud/macos && uvx briefcase@0.4.8 create macOS app
```

### Sign it, even locally

macOS ties a camera grant to the app's **code signature**. An ad-hoc signature
changes on every build, so every `briefcase build` looks like a brand-new app,
and it asks again. Once the app is signed with the Developer ID, the grant
survives rebuilds.

### First launch

The camera prompt appears the first time benchhud opens a camera, which is at
startup. The scope shows the test pattern while the prompt is up, and the status
bar says why. After you click **Allow**, the live feed takes over within a few
seconds, with no relaunch (#175).

---

## Ubuntu (the bench)

A native `.deb`: it installs to `/usr`, adds **benchhud** to the app menu with its
icon, and pulls in the system libraries Qt needs through `apt`.

### Install

Copy the `.deb` to the bench, then:

```sh
sudo apt install ./benchhud_<version>-1~ubuntu-<codename>_amd64.deb
```

Using `apt install ./file.deb` (not `dpkg -i`) means the dependencies install too.
Launch it from the app menu, or run `benchhud` in a terminal.

**One-time bench setup** (same as [BENCH-SETUP.md](BENCH-SETUP.md), not
something a package should do behind your back):

- Put yourself in the device groups, then log out and back in:
  `sudo usermod -aG dialout,video,plugdev "$USER"`
- Virtual-cam output needs **v4l2loopback**. It's a kernel module, so it's a
  documented step rather than a package dependency. See BENCH-SETUP.md →
  v4l2loopback.

Unlike macOS, Linux has no per-app camera permission. The groups are the whole
story.

### Download it from a release (the normal way)

Every release carries its installers: the `.deb`, the Windows MSI and the
macOS `.dmg` are attached to the GitHub Release (`release-assets.yml`). They're
built at the release tag by the jobs a `full-ci` PR runs, plus the release-only
signing and notarization for the `.dmg`. The `.deb` gets the clean-container
install check, the MSI a clean-runner install.

```sh
gh release download --repo IamMrCupp/benchhud --pattern '*.deb' --dir dist
sudo apt install ./dist/benchhud_*.deb
```

The release `.dmg` is Developer ID signed and notarized, so it's the Mac build
to install. macOS ties camera permission to the signature, which is why the
ad-hoc signed app a `full-ci` PR uploads isn't.

For a release made before this existed, run **release-assets** from the
Actions tab with the tag (or `gh workflow run release-assets.yml -f tag=v0.3.0`).

### Get one from CI (between releases)

Every PR and every push to `main` builds the `.deb` and uploads it as a workflow
artifact named **benchhud-deb**. CI also installs it in a clean `ubuntu:26.04`
container and checks that it starts, so a green run means an installable
package. Download it from the run's **Artifacts** section, or:

```sh
gh run download --name benchhud-deb --dir dist
```

CI builds *inside* a `ubuntu:26.04` container, not on the runner image, because
Briefcase links the package against the build host's Python. A package built on
the runner's 24.04 would demand `libpython3.12` and refuse to install on the
bench.

### Build it yourself (from the Mac, via Docker)

Briefcase builds a `.deb` inside a container matching the target Ubuntu release,
so it links against that release's own Python and libraries. The bench is x86_64,
so on an Apple Silicon Mac, tell Docker to build for amd64. It runs emulated and
takes a while the first time.

```sh
scripts/build_deb.sh          # Ubuntu 26.04 by default; pass another tag if needed
```

The `.deb` lands in `dist/`. The script runs Briefcase's `create`, `build` and
`package` for `linux system` against the Ubuntu image. **On an Apple Silicon Mac
the last step fails under emulation**: `tar: Cannot stat: Function not
implemented`, because QEMU lacks a stat syscall that newer `tar` uses. So the
script packs the staged files with `dpkg-deb` in a native arm64 container
instead. `dpkg-deb` only archives files, so the result is still a correct amd64
package. Turning on Docker Desktop's *Use Rosetta for x86_64/amd64 emulation*
may let Briefcase's own step work.

The first build is slow: pulling the image and installing PySide6 and OpenCV,
all emulated, can take 10+ minutes. On the bench itself, build natively with
`uvx briefcase@0.4.8 package linux system` (no Docker, no `--target`).

**Why not Flatpak or AppImage:** benchhud opens raw `/dev/video*`,
`/dev/ttyUSB*` and a v4l2loopback node. Flatpak's sandbox fights all three, and a
system package just uses your groups.

---

## Windows (built by CI)

There's no Windows bench yet, so CI is the Windows build machine. A release, a
run by hand, or a PR labelled `full-ci` builds an MSI on a `windows-latest`
runner (Briefcase fetches WiX itself) and uploads it as the **benchhud-msi**
artifact:

```sh
gh run download --name benchhud-msi --dir dist
```

**The virtual camera's DLL comes first.** `softcam.dll` isn't in the repo. The
`softcam` job builds it from a pinned softcam commit with
`packaging/windows/build-softcam.ps1`, registers it, and has benchhud publish a
known picture that a DirectShow reader must get back byte for byte
(`tests/test_softcam_windows.py`). Only then does `msi` run, with that DLL:
`pyproject.toml` lists it as a Windows source, so it lands in the install's
`app\` folder beside LICENSE and NOTICES. To build an MSI by hand, run the
script first — `briefcase create` fails without the DLL. It needs Visual Studio
2022 or its Build Tools with the C++ workload.

The MSI carries two scripts, `packaging/windows/post_install.bat` and
`pre_uninstall.bat`. The first registers the DLL with `regsvr32`, the second
takes the registration out again if it's this install's. Registering takes
administrator rights, so it works in an install for everyone and fails quietly
in an install for one user, where benchhud offers it under Preferences → Output
instead ([WINDOWS-SETUP.md](WINDOWS-SETUP.md)).

`msi-verify` then installs it silently on a clean runner and checks benchhud is
still running 45 seconds later, the same bar as `deb-verify`. It goes on to
check the registration points at the installed DLL, start the installed app
with output on and read its picture through DirectShow
(`packaging/windows/read_virtual_camera.py`), and uninstall, which has to
remove the registration.

**What that proves, and what it doesn't.** A green run means the MSI builds,
installs, the app starts, and a DirectShow reader gets its picture. It doesn't
prove anything that needs a person at a Windows PC:

- **Virtual-camera output** is read back by OpenCV's DirectShow backend, not
  by OBS. Nobody has yet added it as a Video Capture Device in OBS on Windows.
- **The per-user install** is run by the runner's administrator account, so
  the path where registration is refused at install time and done later from
  Preferences, behind an approval prompt, has not run for real.
- **The terminal panel** is covered one layer down: the `windows-terminal` job
  runs a real `cmd.exe` in a ConPTY pseudo-console under pytest. Nothing in CI
  opens the panel itself, so the page in QtWebEngine on Windows is unchecked.

The MSI is ad-hoc signed, so Windows SmartScreen warns on first run. Signing it
properly needs a code-signing certificate in CI.

The Windows icon, `packaging/icons/benchhud.ico`, is packed from the Linux PNGs
by `scripts/make_icns.sh`, like the other icons.

---

## What CI builds when

macOS and Windows runners bill at 10× and 2× Linux minutes, so not every run
builds every package:

- **Every PR and merge to `main`:** tests, lint, and the Ubuntu `.deb` with its
  clean-container install check. Docs-only changes skip CI.
- **Every release, a manual run, or a PR labelled `full-ci`:** also the Windows
  MSI (installed and start-checked), the Windows terminal tests, and the macOS
  app. A release or a manual run signs and notarizes it; a labelled PR builds it
  ad-hoc signed. Add the label to a PR that
  touches packaging, so a macOS- or Windows-only break shows up there rather than
  at the next release.

A release always builds and checks everything before its installers are
attached, so a release can't ship a package CI hasn't installed.

---

## Versions

The app and the `.deb` both take their version from `__version__` in
`src/benchhud/__init__.py`. Don't edit it by hand. **release-please** owns it:
every push to `main` opens or updates a release PR that bumps it and
`CHANGELOG.md` from the conventional commits since the last release (`feat:` →
minor, `fix:` → patch). Merging that PR tags `vX.Y.Z` and publishes the GitHub
Release. Build packages after that merge, so they carry the new number.

Nobody has to merge the release PR. Once CI passes on it,
`release-pr-automerge.yml` merges it with `RELEASE_PLEASE_PAT`, so every merge
to `main` ships a release a few minutes later. To hold a release, close the
release PR.

Once the installers are attached, `release-assets.yml` starts the bump workflow
in the [Homebrew tap](https://github.com/IamMrCupp/homebrew-bench), so the cask
follows the release instead of waiting for the tap's daily check. That step uses
`RELEASE_PLEASE_PAT`, which needs **Actions: write** on the tap; if it can't
start the workflow the release still stands and the daily check catches up.

**Discord.** The last job in `release-please.yml` posts a release to the
Discord `#releases` channel once its installers are attached — only a release
with new features or a breaking change, since every fix ships one too. The post
is the version, those lines, a count of everything else and the link. It skips
drafts and pre-releases and can't ping anyone. It needs the
`DISCORD_RELEASES_WEBHOOK` repo secret, the webhook's address; without it the
job says so and passes, which is where forks land. Anyone with the address can
post as the webhook, so treat it like a password. A manual run of
`release-please.yml` asks Discord whether the webhook exists and posts nothing.
If the job fails the release still stands: look in the channel first, since a
timeout can hide a post that worked, then use **Re-run failed jobs**.
`scripts/release/test-announce-discord.sh` tests the script, and CI runs it.

**On a Mac, recreate the bundle for a release build.** Briefcase writes the
version into `Info.plist` only at `create`, like the entitlements above, so
`update` + `build` after a version bump still produce an app that says the old
number. Found building 0.2.0:

```sh
rm -rf build/benchhud/macos && uvx briefcase@0.4.8 create macOS app
uvx briefcase@0.4.8 build macOS app
uvx briefcase@0.4.8 package macOS app -p zip --no-notarize --identity "…"
```

Check it with `defaults read "$PWD/build/benchhud/macos/app/benchhud.app/Contents/Info.plist" CFBundleShortVersionString`.

`v0.1.0` is the baseline: everything up to and including the OBS browser
sources.

---

## Notes

- **macOS 13+.** PySide6 6.8+ and opencv-python 5 only publish `macosx_13_0` wheels.
- **arm64 only for now** (`universal_build = false`). opencv-python has no
  universal2 wheel, so an Intel build would need its own run on an Intel Mac.
- **Briefcase doesn't read `uv.lock`.** It resolves `[project].dependencies` with
  pip, so a bundle can pick up newer versions than the dev env. Pin in
  `[tool.briefcase.app.benchhud]` `requires` if that ever bites.
- **The icons** are `packaging/icons/benchhud.icns` (macOS) and
  `benchhud-<size>.png` (Linux), generated from `src/benchhud/resources/icon.png`
  by `scripts/make_icns.sh`. Rerun that script if the PNG changes.
- **CI builds every package** (see *What CI builds when* for which runs): the
  Ubuntu `.deb` (#192) and the Windows MSI (#207) are built and
  install-verified; the macOS app (#206) is built, checked to start, and
  uploaded as **benchhud-macos**. On a `full-ci` PR that's an ad-hoc signed
  zip, so it isn't the build to install: the camera grant follows the signature. Install the release
  `.dmg`, or sign locally with the Developer ID (above).
- **Signed in CI too:** a release or a manual run signs and notarizes the macOS app; `release-assets` attaches the `.dmg` to a release (#173), with the ticket stapled to the image and to the app inside it (#426).
