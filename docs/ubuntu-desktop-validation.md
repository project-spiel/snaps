# Validate speech on Ubuntu 26.04 Desktop

Use this guide to check the Orca snap with eSpeak and Piper, and the Spiel It!
snap with eSpeak. The Workshop tests use the bundled Spiel CLI; their results
do not establish that either graphical app works in a desktop session.

## Prepare a test desktop

Use a fresh or snapshotted Ubuntu 26.04 Desktop VM with working audio and a
logged-in GNOME session. Test from a terminal in that session, not over SSH or
as root. If replacing the desktop's usual Orca instance, have a way to restart
it before continuing.

Get the `orca-spiel-snap`, `spiel-it-snap`, `speech-provider-espeak-snap`, and
`speech-provider-piper-snap` artifacts from one successful
[Build Snaps workflow run](https://github.com/project-spiel/snaps/actions/workflows/build-snaps.yml)
for a revision that includes the GSettings fix. Do not use
[run 46913000944](https://github.com/project-spiel/snaps/actions/runs/46913000944)
to validate that fix: its Orca artifact predates it. Extract the artifacts
into a fresh `output/desktop-validation` directory in the repository checkout.
Keep the `voices-en-us-amy-medium` component from the same build as the Piper
snap.

For an Orca-only GSettings retest on a VM with both providers already installed,
build the snap with `make orca-spiel-snap`, then copy the resulting snap from
`output/snaps` to the VM. Snapd will refuse to update it while Orca is running.
Replace any existing test drop-in with a direct launch command. In particular,
do not manually set `GIO_MODULE_DIR` or `LD_LIBRARY_PATH`; the test must use
the values from the installed snap's metadata:

```bash
override="$XDG_RUNTIME_DIR/systemd/user/orca.service.d"
mkdir -p "$override"
printf '[Service]\nType=simple\nWatchdogSec=0\nExecStart=\nExecStart=/snap/bin/orca-spiel.orca --replace\n' \
  >"$override/zz-spiel-test.conf"
systemctl --user daemon-reload
sudo -v
systemctl --user stop orca.service
if sudo snap install --devmode --dangerous ./orca-spiel_50.2-dev_amd64.snap; then
  :
else
  install_status=$?
  systemctl --user start orca.service
  exit "$install_status"
fi
systemctl --user start orca.service
snap list --all orca-spiel
systemctl --user show orca.service -p ExecStart --value |
  grep -F '/snap/bin/orca-spiel.orca --replace'
pid=$(busctl --user status org.gnome.Orca1.Service | sed -n 's/^PID=//p')
revision=$(snap list orca-spiel | awk 'NR == 2 { print $3 }')
tr '\0' '\n' <"/proc/$pid/environ" |
  grep -E "^GIO_MODULE_DIR=/snap/orca-spiel/$revision/usr/lib/[^/]+/gio/modules$"
```

Use the path to your copied snap file. Arrange a way to run the install and
restart commands without relying on Orca during the interruption. Authorize
sudo before stopping the service, and restart the service even if the install
fails. Confirm the service command is `/snap/bin/orca-spiel.orca --replace`
and the process's GIO module path contains the active revision. The local
update preserves the previous revision and provider connections.

Snapd needs access to the Snap Store to fetch missing prerequisites, including
the `core24` and `core26` bases and the GNOME content snaps for Spiel It!.
If a download fails, run `snap debug connectivity` inside the VM before
retrying the install.

## Install and connect the snaps

From the repository root, use the
[snap install helper](../tasks/install_snaps.sh) to enable user daemons and
sideload the four snaps:

```bash
SNAP_OUTPUT_DIR=output/desktop-validation ./tasks/install_snaps.sh \
  speech-provider-espeak speech-provider-piper orca-spiel spiel-it
sudo snap install --dangerous ./output/desktop-validation/speech-provider-piper+voices-en-us-amy-medium_*.comp
```

Connect both providers to Orca and eSpeak to Spiel It!:

```bash
sudo snap connect orca-spiel:speech-provider-espeak speech-provider-espeak:speech-provider
sudo snap connect orca-spiel:speech-provider-piper speech-provider-piper:speech-provider
sudo snap connect spiel-it:speech-provider speech-provider-espeak:speech-provider
snap connections orca-spiel
snap connections spiel-it
orca-spiel.spiel -P
orca-spiel.spiel -V
```

Check that the listed connections are present and the Spiel CLI lists
`org.espeak.Speech.Provider` with `Alex` and `ai.piper.Speech.Provider` with
`en-US.amy-medium`. If either voice is missing, check the installation and
connections before proceeding. Listing the voices is a setup check, not a
playback result.

## Check playback and routing

From another terminal in the test session, start a filtered D-Bus trace.
Redirect it to a file so Orca does not read the trace output aloud:

```bash
trace=$(mktemp)
printf 'Speech trace: %s\n' "$trace"
dbus-monitor --session \
  "type='method_call',interface='org.freedesktop.Speech.Provider',member='Synthesize'" \
  >"$trace"
```

1. On GNOME, `orca.service` restarts the system Orca, which can replace a
   manually launched snap Orca. Override the user service for this session;
   this drop-in lives under `/run` and is removed at reboot:

   ```bash
   override="$XDG_RUNTIME_DIR/systemd/user/orca.service.d"
   mkdir -p "$override"
   printf '[Service]\nType=simple\nWatchdogSec=0\nExecStart=\nExecStart=/snap/bin/orca-spiel.orca --replace\n' >"$override/zz-spiel-test.conf"
   systemctl --user daemon-reload
   systemctl --user restart orca.service
   busctl --user status org.gnome.Orca1.Service | grep -E '^(PID|CommandLine)='
   ```

   The command line should show `/snap/orca-spiel/`. Confirm that the snap
   reads the expected saved keyboard settings:

   ```bash
   busctl --user get-property org.gnome.Orca1.Service \
     /org/gnome/Orca1/Service/CommandManager \
     org.gnome.Orca1.CommandManager KeyboardLayoutIsDesktop
   busctl --user get-property org.gnome.Orca1.Service \
     /org/gnome/Orca1/Service/CommandManager \
     org.gnome.Orca1.CommandManager LaptopModifierKeys
   ```

   Compare the results with the test account's saved Orca settings. For the
   recorded laptop-layout setup, the values were `b false` and
   `as 2 "Caps_Lock" "Shift_Lock"`. To test writes on the laptop-layout
   setup, change the layout to desktop in Orca preferences and apply it.
   From the desktop terminal, check that
   `dconf read /org/gnome/orca/default/keybindings/keyboard-layout` reports
   `'desktop'`. Restore the laptop layout in preferences and confirm that
   the same command reports `'laptop'` before testing playback.

   Open Orca preferences with **Orca+Space**. Set **Speech system** to
   **Spiel** and **Speech synthesizer** to the eSpeak provider. Choose
   **Alex** for the default voice and apply the settings. In a text editor,
   navigate to a line containing `Orca eSpeak desktop check` and listen
   for Orca to read the line.
2. Switch Orca's synthesizer to Piper and its default voice to **amy**. Apply
   the settings. Navigate to `Orca Piper desktop check` in the editor and
   listen for Orca to read that line.
3. Run `spiel-it`. Select **Alex**, enter `Spiel It eSpeak desktop check` in
   the text area, and activate the playback button. Listen for Spiel It! to
   read the whole phrase; Orca's key echo does not count.

For each check, confirm both audible speech and a `Synthesize` call for the
test phrase. Its destination should be the expected provider and the second
string argument should be the selected voice ID. Use `busctl --user list` in
the same session to map a unique D-Bus name such as `:1.42` to its provider.
Stop the monitor with **Ctrl+C** when done and discard the trace; it can
contain text spoken by Orca.

When finished, remove the override and restart the system Orca:

```bash
rm "$XDG_RUNTIME_DIR/systemd/user/orca.service.d/zz-spiel-test.conf"
systemctl --user daemon-reload
systemctl --user restart orca.service
```

Spiel It!'s Play button currently has no accessible name; locating it with
accessibility tools may require navigating by role or position. Orca's D-Bus
speech-synthesizer setter may report that a value was rejected even when the
requested synthesizer change takes effect. Verify the resulting provider
instead of treating that response alone as proof of failure.

## Record results and release blockers

Record the workflow run or build revision, Ubuntu and snapd versions, session
type (Wayland or X11), and a pass, fail, or blocked result for each of the three
checks. Include the provider and voice you observed and the first relevant
error for any failure.

On Ubuntu 26.04 LTS (Wayland, snapd 2.75.2), the three desktop playback checks
passed with artifacts from Build Snaps run
[`46913000944`](https://github.com/project-spiel/snaps/actions/runs/46913000944),
built from commit `18bc72e899c78bcf813c5109da0098115af4a78e`:

| Snap | Version | Revision |
| --- | --- | --- |
| `orca-spiel` | `50.2-dev` | `x1` |
| `spiel-it` | `0.1` | `x1` |
| `speech-provider-espeak` | `0.1` | `x1` |
| `speech-provider-piper` | `0.1` | `x1` |

That Orca artifact predates the GSettings fix; these results cover the
speech-provider and audible-playback checks, not the fix.

| Check | Provider | Voice ID in `Synthesize` |
| --- | --- | --- |
| Orca with eSpeak | `org.espeak.Speech.Provider` | `Alex` |
| Orca with Piper | `ai.piper.Speech.Provider` | `en_US-amy-medium` |
| Spiel It! with eSpeak | `org.espeak.Speech.Provider` | `Alex` |

That Orca build read its GSettings from a private keyfile instead of the
user's dconf database, so it ignored the saved keyboard layout and used Insert
rather than Caps Lock as the Orca modifier on laptops. After the playback
checks, the fix was verified in the VM by simulating the new environment around
the installed snap: Orca reported the laptop layout and Caps Lock modifier,
and a GSettings write from the snap appeared in the host dconf database.

A local amd64 build completed with Snapcraft 9.2.2 from this repository's
`3fb4319` plus the GSettings recipe changes, using upstream Orca commit
`5e41c89d8e992c32a2697d3658b5243f127703c3`. The resulting `50.2-dev` snap
contains the dconf module, the new launcher, and the GIO module path in its
metadata. Its SHA-256 is
`cbb5f8ef6291e5df9910bd42ae969c06b1d8acedde0738d6d58f7ff3d93d1eb1`.

The rebuilt `50.2-dev` snap was installed as revision `x2` on the same Ubuntu
26.04 VM. The GNOME service launched `/snap/bin/orca-spiel.orca --replace`
without manually injecting environment variables. The running Orca process
used the packaged GIO module path and reported the saved laptop layout with
`Caps_Lock` and `Shift_Lock` modifiers. A GSettings write from the installed
`x2` runtime set the host dconf value to `desktop`; the original `laptop`
value was restored. This validates the packaged GSettings fix. The audible
playback results above are from `x1`; they were not repeated on `x2`.

Orca and Spiel It! are `grade: devel` snaps using `devmode`. A pass here does
not validate strict confinement, Store review, or automatic provider
connections. The four project snaps were not publicly discoverable with
`snap info` when this guide was written, so use the local artifacts for this
test.
