SHELL := /bin/bash
.DEFAULT_GOAL := build

SNAP_OUTPUT_DIR ?= output/snaps

# Set of snaps to build comprises all directories containing a snapcraft.yaml file
SNAPS := $(shell find . -maxdepth 2 -type f -name snapcraft.yaml -printf '%h\n' | sort -u)

.PHONY: clean clean-snaps build all-snaps upload-speech-provider-piper \
	$(SNAPS:%=%-snap) \
	$(SNAPS:%=%-clean)

# Runs snapcraft clean in each directory containing a snapcraft.yaml file.
$(SNAPS:%=%-clean):
	cd "$(subst -clean,,$@)" && snapcraft clean

clean-snaps: $(SNAPS:%=%-clean)

clean: clean-snaps
	rm -rf "$(SNAP_OUTPUT_DIR)"
	find . -type f -name '*.snap' -delete

# speech-provider-piper's snapcraft.yaml is generated: generate_snapcraft.py
# renders snapcraft.yaml.j2 from voices.yaml, bundling one voice component
# per listed voice.
speech-provider-piper/snapcraft.yaml: speech-provider-piper/snapcraft.yaml.j2 speech-provider-piper/voices.yaml speech-provider-piper/generate_snapcraft.py
	cd speech-provider-piper && ./generate_snapcraft.py

# Building a snap just involves calling snapcraft pack in the directory
# containing the snapcraft.yaml file and moving the resulting .snap file to
# the output directory. Snapcraft builds in its own managed instances, so
# this runs locally on the host rather than inside a workshop.
$(SNAPS:%=%-snap):
	mkdir -p "$(SNAP_OUTPUT_DIR)"
	cd "$(subst -snap,,$@)" && snapcraft pack </dev/null && shopt -s nullglob && mv *.snap *.comp "$(abspath $(SNAP_OUTPUT_DIR))" || exit 1

all-snaps: $(SNAPS:%=%-snap)

# By default, build all snaps. Piper voice packs are built as components
# alongside speech-provider-piper, so no separate step is needed for them.
build: all-snaps

# Upload the speech-provider-piper snap to the Snap Store. The set of
# components to pass via --component is determined automatically from the
# components section of snapcraft.yaml (which is regenerated whenever
# voices.yaml changes); each one's .comp file is looked up by name in the
# output directory where the snap was built.
upload-speech-provider-piper: speech-provider-piper/snapcraft.yaml
	@shopt -s nullglob; \
	snap=("$(SNAP_OUTPUT_DIR)"/speech-provider-piper_*.snap); \
	[ -e "$$snap" ] || { echo "$@: no speech-provider-piper snap in $(SNAP_OUTPUT_DIR), run: make speech-provider-piper-snap" >&2; exit 1; }; \
	names=($$(yq -r '.components | keys_unsorted[]' $<)); \
	[ "$${#names[@]}" -gt 0 ] || { echo "$@: no components declared in $<" >&2; exit 1; }; \
	args=(); \
	for name in "$${names[@]}"; do \
		comp=("$(SNAP_OUTPUT_DIR)"/speech-provider-piper+"$$name"_*.comp); \
		[ -e "$$comp" ] || { echo "$@: no .comp file for component '$$name' in $(SNAP_OUTPUT_DIR), run: make speech-provider-piper-snap" >&2; exit 1; }; \
		args+=(--component "$$name=$$comp"); \
	done; \
	set -x; \
	snapcraft upload "$$snap" "$${args[@]}"
