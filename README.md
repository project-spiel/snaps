# Snaps for Spiel speech providers and voices

This repository contains configuration and tests for packaging the [Spiel](https://project-spiel.org/) text-to-speech interface as snap packages.

There are snap configurations for:
1. [speech-provider-espeak](https://github.com/project-spiel/speech-provider-espeak)
2. [speech-provider-piper](https://github.com/project-spiel/speech-provider-piper)
3. [spiel-it](https://github.com/project-spiel/spiel-it)
4. [Orca](https://gitlab.gnome.org/GNOME/orca), specifically a development build with experimental spiel support enabled.

## Using this repository

Tasks fall into three groups:
1. Building and publishing run as `make` targets that invoke Snapcraft commands.
2. Testing the artifacts run in the project's `silent` or `audible` workshops (see [Testing](#testing)).
3. CI tasks (manifest check and snap discovery) run in the project's `ci` workshop.

Build the eSpeak and Piper speech providers plus spiel-enabled Orca, then play audio to test:
```bash
make SNAPS="speech-provider-espeak speech-provider-piper orca-spiel" build
workshop launch audible
workshop connect audible/spiel-snaps:pulse-native audible/system:pulse-native
workshop run --env PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" audible test
```

Snap names are the directories containing a `snapcraft.yaml` file; make's build and clean targets, and every workshop action that takes snap names, act on all of them when none are given.

### Packaging a new voice
Adding a new voice involves editing `speech-provider-piper/voices.yaml`. The
manifest comes from that catalog and `snapcraft.yaml.in`. Install the jq-based
`yq` (`sudo apt install yq` on Ubuntu), then run
`./speech-provider-piper/generate_snapcraft.sh` and commit the regenerated
`speech-provider-piper/snapcraft.yaml`. Invalid input leaves the existing manifest
unchanged. The build targets also regenerate it when the inputs change, and CI
checks that the committed manifest is up to date with
`workshop run ci check-manifest` (see Testing). To publish an updated
speech-provider-piper and its voice components to the Snap Store, run
`make upload-speech-provider-piper` (requires Snap Store credentials on the
host: `snapcraft login`).

## Testing

End-to-end validation runs inside one of the project's [Canonical Workshops](https://github.com/canonical/workshop) (`.workshop/`): Ubuntu 26.04 LXD containers whose base image -- snapd, the base snaps, and the build tools -- is set up once by the SDK's `setup-base` hook and then reused by Workshop on every test run. Both workshops run the same test (it installs the snaps from `output/snaps`, connects the interfaces, and speaks with every Piper voice plus eSpeak), verifying the requested provider and voice. The silent workshop also captures the null-sink output and checks that it contains audio; the audible workshop plays through the host without recording it.

Each speech command has a five-minute timeout, allowing time for cold startup
and model loading. A timeout fails the test and stops Spiel, the D-Bus monitor,
and (in silent mode) the recorder.

### silent

Plays to a local PulseAudio null sink inside the workshop, so no host audio hardware or session is required. This is the workshop CI runs:
```bash
make SNAPS="speech-provider-piper speech-provider-espeak orca-spiel" build
workshop launch silent
workshop run silent test
```

### audible

Plays through the host's PulseAudio (or PipeWire) server, so the voices are actually audible. The workshop tunnels the host's pulse socket in; host-side slots are not auto-connected, so connect it once after launching:
```bash
workshop launch audible
workshop connect audible/spiel-snaps:pulse-native audible/system:pulse-native

make SNAPS="speech-provider-piper speech-provider-espeak orca-spiel" build
workshop run audible test
```

Run `workshop refresh <name>` after changing the workshop definitions or the SDK's hooks (for example, to install `dbus-bin`), and `workshop restore <name>` to reset a workshop to its freshly-set-up base state. Inside a workshop shell, orchestration scripts live in `tasks/` and speech checks live in `tests/snap/`; tests of the speech harness live in `tests/unit/`.

To test the graphical apps and actual playback, follow the
[Ubuntu 26.04 desktop validation guide](docs/ubuntu-desktop-validation.md).

### Speaking voices

The workshops have a `speak` action that speaks test phrases with piper voices (installing each voice's snap component on demand), without the test's install/connect steps. With no arguments it speaks every voice in `speech-provider-piper/voices.yaml`; pass voice identifiers (as shown by `orca-spiel.spiel -V`) to speak a subset:

```bash
workshop run silent speak en_GB-alan-medium fr_FR-siwis-medium
```

The `speak-espeak` action verifies the eSpeak provider using the `Alex` voice
by default. Pass `--voice` or set `ESPEAK_VOICE` to select another voice.
For either speak action in the silent workshop, set `SPEECH_CAPTURE_AUDIO=1`
to record and check audio from the `spiel-test` null sink. The sink must
already exist; the full `silent test` action sets it up and checks audio
automatically. Both audible speak actions override the setting to `0`: they
play through the host without recording.

```bash
workshop run silent speak-espeak --voice Alex
workshop run --env SPEECH_CAPTURE_AUDIO=1 silent speak-espeak --voice Alex
workshop run audible speak-espeak --voice Alex
```

Multi-speaker models list one voice identifier per speaker, suffixed with `#<speaker>` (e.g. `sr_RS-serbski_institut-medium#0` and `#1` for the Serbian voice's two speakers): speaking a plain identifier tests every speaker the model config declares — failing if the provider lists fewer — while a suffixed identifier tests just that one.

By default the test action speaks every Piper voice in `speech-provider-piper/voices.yaml`, testing each speaker of multi-speaker models individually, plus the eSpeak `Alex` voice. To test only selected Piper voices, pass a subset through `PIPER_VOICES` from outside the workshop with `workshop run --env` (the `speak` action takes voice IDs as plain arguments instead):

```bash
workshop run --env PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" audible test
```

## Architecture

The snap structure closely follows the intended architecture of Spiel services.

Each speech provider runs in its own strictly-confined snap, and exposes a D-Bus service for communication. Spiel client apps like orca can find speech providers and voices through D-Bus service discovery. Speech providers are automatically started via D-Bus service activation.

Voices are downloaded from the [rhaspy/piper-voices repo](https://huggingface.co/rhasspy/piper-voices) on Hugging Face. Each voice is packaged as its own snap component bundled with speech-provider-piper, and can be selectively installed.


## Using the snaps

### Installing a packaged voice
Each voice is packaged as a snap component bundled with speech-provider-piper. To install one, install it alongside (or after) the main snap:
```bash
$ sudo snap install --dangerous ./output/snaps/speech-provider-piper_0.1_amd64.snap
$ sudo snap install --dangerous ./output/snaps/speech-provider-piper+voices-es-mx-claude-high_0.1.comp
```

The main snap creates the shared voice directory on install, so the provider
can start with no voices installed. Installing a component adds its voice;
removing the last component removes its voice but leaves the provider usable:
```bash
$ sudo snap remove speech-provider-piper+voices-es-mx-claude-high
```

### Managing speech providers and voices

View installed voices and speech providers:
```bash
$ orca-spiel.spiel -V
NAME                      LANGUAGES  IDENTIFIER PROVIDER
amy                       en-US      en-US.amy-medium ai.piper.Speech.Provider

$ orca-spiel.spiel -P
NAME                           IDENTIFIER
Piper                          ai.piper.Speech.Provider
```
