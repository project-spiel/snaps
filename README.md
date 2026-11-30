# Snaps for Spiel speech providers and voices

This repository contains configuration and tests for packaging the [Spiel](https://project-spiel.org/) text-to-speech interface as snap packages.

There are snap configurations for:
1. [speech-provider-espeak](https://github.com/project-spiel/speech-provider-espeak)
2. [speech-provider-piper](https://github.com/project-spiel/speech-provider-piper)
3. [spiel-it](https://github.com/project-spiel/spiel-it)
4. [Orca](https://gitlab.gnome.org/GNOME/orca), specifically a development build with experimental spiel support enabled.

## Usage

Build and install spiel-enabled orca and the piper speech provider (which bundles its voices as snap components), and play some audio to test:
```bash
make SNAPS="speech-provider-piper orca-spiel" \
  build install connect speak
```

## Managing speech providers and voices

View installed voices and speech providers:
```bash
$ orca-spiel.spiel -V
NAME                      LANGUAGES  IDENTIFIER PROVIDER
amy                       en-US      en-US.amy-medium ai.piper.Speech.Provider

$ orca-spiel.spiel -P
NAME                           IDENTIFIER
Piper                          ai.piper.Speech.Provider
```
### Installing a packaged voice
Each voice is packaged as a snap component bundled with speech-provider-piper. To install one, install it alongside (or after) the main snap:
```bash
$ sudo snap install --dangerous ./output/snaps/speech-provider-piper_0.1_amd64.snap
$ sudo snap install --dangerous ./output/snaps/speech-provider-piper+voices-es-mx-claude-high_0.1.comp
```
### Packaging a new voice
Adding a new voice involves editing `speech-provider-piper/voices.yaml`. The
manifest comes from that catalog and `snapcraft.yaml.in`. Install the jq-based
`yq` (`sudo apt install yq` on Ubuntu), then run
`./speech-provider-piper/generate_snapcraft.sh` and commit the regenerated
`speech-provider-piper/snapcraft.yaml`. Invalid input leaves the existing manifest
unchanged. The build targets also regenerate it when the inputs change, and CI
checks that the committed manifest is up to date with
`workshop run silent check-manifest` (see Testing).

## Testing

End-to-end validation runs inside one of the project's [Canonical Workshops](https://github.com/canonical/workshop) (`.workshop/`): Ubuntu 26.04 LXD containers whose base image -- snapd, the base snaps, and the build tools -- is set up once by the SDK's `setup-base` hook and then reused by Workshop on every test run. Both workshops run the same test (it installs the snaps from `output/snaps`, connects the interfaces, and speaks with every piper voice); they differ only in where the audio goes.

### silent

Plays to a local PulseAudio null sink inside the workshop, so no host audio hardware or session is required. This is the workshop CI runs:
```bash
make SNAPS="speech-provider-piper orca-spiel" build
workshop launch silent
workshop run silent test
```

### audible

Plays through the host's PulseAudio (or PipeWire) server, so the voices are actually audible. The workshop tunnels the host's pulse socket in; host-side slots are not auto-connected, so connect it once after launching:
```bash
workshop launch audible
workshop connect audible/spiel-snaps:pulse-native audible/system:pulse-native

make SNAPS="speech-provider-piper orca-spiel" build
workshop run audible test
```

Run `workshop refresh <name>` after changing the workshop definitions or the SDK's hooks, and `workshop restore <name>` to reset a workshop to its freshly-set-up base state.

### Speaking voices

The workshops have a `speak` action that speaks test phrases with piper voices (installing each voice's snap component on demand), without the test's install/connect steps. With no arguments it speaks every voice in `speech-provider-piper/voices.yaml`; pass voice identifiers (as shown by `orca-spiel.spiel -V`) to speak a subset:

```bash
workshop run silent speak en_GB-alan-medium fr_FR-siwis-medium
```

The same script backs `make speak-speech-provider-piper`, which speaks on the host itself; there `PIPER_VOICES` selects the subset:

```bash
make PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" speak
```

By default the test action also speaks every piper voice, one per locale in `speech-provider-piper/voices.yaml`. To have it test only certain languages (or a single voice), pass a subset via the `PIPER_VOICES` make variable; it also works from outside the workshop, via `workshop run --env`:

```bash
workshop run --env PIPER_VOICES="en_GB-alan-medium fr_FR-siwis-medium" audible test
```

## Architecture

The snap structure closely follows the intended architecture of Spiel services.

Each speech provider runs in its own strictly-confined snap, and exposes a D-Bus service for communication. Spiel client apps like orca can find speech providers and voices through D-Bus service discovery. Speech providers are automatically started via D-Bus service activation.

Voices are downloaded from the [rhaspy/piper-voices repo](https://huggingface.co/rhasspy/piper-voices) on Hugging Face. Each voice is packaged as its own snap component bundled with speech-provider-piper, and can be selectively installed.