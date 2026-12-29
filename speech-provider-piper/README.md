### Packaging a new voice

To add a new voice, edit `voices.yaml`. The manifest comes from that catalog rendered through `snapcraft.yaml.j2`. Install PyYAML and Jinja2 for the system Python (`sudo apt install python3-yaml python3-jinja2` on Ubuntu), then run `generate_snapcraft.py` and commit the regenerated `snapcraft.yaml`.

To publish an updated speech-provider-piper and its voice components to the Snap Store, run `make upload-speech-provider-piper` (requires Snap Store credentials on the host: `snapcraft login`).