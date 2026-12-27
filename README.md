# Snaps for Spiel speech providers and voices

This repository contains configuration and tests for packaging the [Spiel](https://project-spiel.org/) text-to-speech interface as snap packages.

There are snap configurations for:
1. [speech-provider-espeak](https://github.com/project-spiel/speech-provider-espeak)
2. [speech-provider-piper](https://github.com/project-spiel/speech-provider-piper)
3. [spiel-it](https://github.com/project-spiel/spiel-it)
4. [Orca](https://gitlab.gnome.org/GNOME/orca), specifically a development build with experimental spiel support enabled.

## Using this repository

The scripts in this repository are intended to be run in different environments depending on what they do:
1. Building and publishing snaps, which run as `make` targets that invoke Snapcraft commands.
2. Testing the artifacts, which run in the project's `silent` or `audible` workshops (see [Testing](#testing)).
3. CI tasks (initial checks and snap discovery), which run in the project's `ci` workshop.

### Quick start
Build the eSpeak and Piper speech providers plus spiel-enabled Orca, then play audio to test:
```bash
make SNAPS="speech-provider-espeak speech-provider-piper orca-spiel" build
workshop launch audible
workshop connect audible/spiel-snaps:pulse-native audible/system:pulse-native
workshop run --env PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" audible test
```

### Packaging a new voice
Adding a new voice involves editing `speech-provider-piper/voices.yaml`. The
manifest comes from that catalog rendered through `snapcraft.yaml.j2`.
Install PyYAML and Jinja2 for the system Python (`sudo apt install
python3-yaml python3-jinja2` on Ubuntu), then run
`./speech-provider-piper/generate_snapcraft.py` and commit the regenerated
`speech-provider-piper/snapcraft.yaml`.

To publish an updated speech-provider-piper and its voice components to the Snap
Store, run `make upload-speech-provider-piper` (requires Snap Store credentials on
the host: `snapcraft login`).

## Testing

End-to-end validation runs inside one of the project's [Canonical Workshops](https://github.com/canonical/workshop) (`.workshop/`), which install the snaps, connect the interfaces, and speak a test phrase using every voice. Run `workshop refresh <name>` after changing the workshop definitions, and `workshop restore <name>` to reset a workshop to its freshly-set-up base state.

To test the graphical apps and actual playback, follow the
[Ubuntu 26.04 desktop validation guide](docs/ubuntu-desktop-validation.md).

### `silent` workshop

Plays to a local PulseAudio null sink inside the workshop, so no host audio hardware or session is required. This is the workshop CI runs:

```bash
make SNAPS="speech-provider-piper speech-provider-espeak orca-spiel" build
workshop launch silent
workshop run silent test
```

### `audible` workshop

Plays speech through the host's audio. The workshop tunnels the host's pulse socket in, which requires a manual connection after launching:

```bash
workshop launch audible
workshop connect audible/spiel-snaps:pulse-native audible/system:pulse-native

make SNAPS="speech-provider-piper speech-provider-espeak orca-spiel" build
workshop run audible test
```

### Speaking voices

The workshops have a `speak` action that speaks test phrases, installing each Piper voice's snap component as needed. With no arguments it speaks every voice in `speech-provider-piper/voices.yaml`; pass voice identifiers (as shown by `orca-spiel.spiel -V`) to speak a subset:

```bash
workshop run silent speak en_GB-alan-medium fr_FR-siwis-medium
```

The `speak-espeak` action verifies the eSpeak provider using the `Alex` voice
by default. Pass `--voice` or set `ESPEAK_VOICE` to select another voice.

For either speak action in the silent workshop, set `SPEECH_CAPTURE_AUDIO=1`
to record and check audio from the `spiel-test` null sink.

```bash
workshop run silent speak-espeak --voice Alex
workshop run --env SPEECH_CAPTURE_AUDIO=1 silent speak-espeak --voice Alex
workshop run audible speak-espeak --voice Alex
```

Multi-speaker models list one voice identifier per speaker, suffixed with `#<speaker>`, e.g. `sr_RS-serbski_institut-medium#0` and `#1`.

By default the test action speaks every Piper voice in `speech-provider-piper/voices.yaml`. To test only selected Piper voices, pass a subset through `PIPER_VOICES` from outside the workshop with `workshop run --env`:

```bash
workshop run --env PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" audible test
```

## Using the snaps

The following section assumes you are trying to use the snap packages you have built directly from this repository; installing the artifacts published to the store is more straightforward (e.g. `snap install speech-provider-piper`).

```bash
sudo snap set system experimental.user-daemons=true
sudo snap install --dangerous ./output/snaps/speech-provider-piper_0.1_amd64.snap
sudo snap install --dangerous ./output/snaps/speech-provider-espeak_0.1_amd64.snap
sudo snap install --dangerous ./output/snaps/speech-provider-piper+voices-en-us-amy-medium_0.1.comp
sudo snap install --devmode --dangerous ./output/snaps/orca-spiel_*.snap
sudo snap connect orca-spiel:speech-provider-piper speech-provider-piper:speech-provider
sudo snap connect orca-spiel:speech-provider-espeak speech-provider-espeak:speech-provider
orca-spiel.spiel -p ai.piper.Speech.Provider -v en_US-amy-medium "Hello from Piper."
```

Here's what's happening, explained in more detail below:
1. Enable the `experimental.user-daemons` setting to allow each speech provider to run its own daemon in the user's session.
2. Install speech providers for espeak and Piper, the spiel-enabled version of the orca screen reader, and a US English voice for Piper.
3. Connect both speech providers to Orca.
4. Speak a test phrase through Piper via Orca.

### Installing and managing voices

Each Piper voice is packaged as a snap component of speech-provider-piper,
named `voices-<locale>-<model>-<quality>`. Installing a component installs
its voice; the provider rescans its voice directory on every query, so
voices appear and disappear without restarting anything.

```bash
$ snap components speech-provider-piper
Component                                        Status     Type
speech-provider-piper+voices-en-us-amy-medium    installed  standard
speech-provider-piper+voices-es-ar-daniela-high  available  standard
speech-provider-piper+voices-de-de-thorsten-low  available  standard
```

Install a component whose status is `available`:

```bash
$ sudo snap install --dangerous ./output/snaps/speech-provider-piper+voices-es-ar-daniela-high_0.1.comp
```

Remove it to uninstall the voice:

```bash
$ sudo snap remove speech-provider-piper+voices-es-ar-daniela-high
```

### Connecting providers and apps

Strictly confined snaps may only call each other's D-Bus names over an
explicit interface connection. Connect them once after installing; until then the client cannot discover
or call the provider at all:

```bash
$ sudo snap connect orca-spiel:speech-provider-piper speech-provider-piper:speech-provider
$ sudo snap connect orca-spiel:speech-provider-espeak speech-provider-espeak:speech-provider
$ snap interfaces | grep speech
speech-provider-piper:speech-provider  orca-spiel:speech-provider-piper
```

Voice components need no snap connections: they are data, linked into the
provider's directory by their install hooks, and are reachable through the
provider's own connection.

### Speaking text

`orca-spiel.spiel` asks a provider to synthesize text, plays the audio
through PulseAudio, and exits:

List the providers a Spiel client can see, and the voices installed for each voice:

```bash
$ orca-spiel.spiel -P
NAME                           IDENTIFIER
Piper                          ai.piper.Speech.Provider

$ orca-spiel.spiel -V
NAME                      LANGUAGES  IDENTIFIER               PROVIDER
amy                       en-US      en_US-amy-medium         ai.piper.Speech.Provider

$ orca-spiel.spiel -p ai.piper.Speech.Provider -v en_US-amy-medium "Hello world."
$ orca-spiel.spiel -p org.espeak.Speech.Provider -v Alex "Hello from eSpeak."
```

Piper voice identifiers follow the model file names: `<locale>-<name>-<quality>`
with underscores in the locale (e.g. `en_US-amy-medium`, `de_DE-eva_k-x_low`).
Multi-speaker models list one identifier per speaker, suffixed `#<speaker>`
starting at 0 (e.g. `sr_RS-serbski_institut-medium#0` and `#1`) .

## Snap organization and architecture

The snap structure closely follows the intended architecture of Spiel services.

Each speech provider runs in its own strictly-confined snap, and exposes a D-Bus service for communication. Speech providers are automatically started via D-Bus service activation. Ideally, Spiel client apps like orca could find speech providers and voices automatically, but D-Bus service discovery is not permitted for strictly-confined snaps. 

Voices are downloaded from the [rhasspy/piper-voices repo](https://huggingface.co/rhasspy/piper-voices) on Hugging Face at component build time. Each voice is packaged as its own snap component bundled with speech-provider-piper, and can be selectively installed.