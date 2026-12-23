Before running the snap, install the provider snaps and connect the plugs:

```bash
sudo snap connect spiel-it:speech-provider speech-provider-piper:speech-provider
# and/or
sudo snap connect spiel-it:speech-provider-espeak speech-provider-espeak:speech-provider
```

## A note on strict confinement

A confined snap cannot scan the session bus to discover speech providers, so the app is built with a libspiel patch that reads the `SPIEL_PROVIDERS` environment variable and probes those names directly. Ideally this patch will be temporary; see discussion at https://github.com/steinbro/spiel-snaps/issues/5
