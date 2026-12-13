# BitFlip.show — task runner

set shell := ["bash", "-euo", "pipefail", "-c"]

publish_script := "./publish.sh"

# ------------------------------------------------------------
# Default: list all recipes
# ------------------------------------------------------------

[private]
default:
    @just --list

# ------------------------------------------------------------
# Site
# ------------------------------------------------------------

# Start local dev server
dev:
    npm run dev

# Build the site
build:
    npm run build

# Build and preview locally (binds to all interfaces for LAN testing)
preview: build
    npm run preview -- --host

# ------------------------------------------------------------
# Data pull
# ------------------------------------------------------------

# Pull episode doc from Outline and audio from R2, create the episode .md file
# Usage: just pull 3
pull episode *flags:
    ./pull-data.sh "{{ episode }}" {{ flags }}

# Pull episode doc from Outline only (skip audio download)
# Fails if the episode file exists; use refresh-notes to update an existing one.
# Usage: just pull-notes 3
pull-notes episode *flags:
    ./pull-data.sh "{{ episode }}" --skip-audio {{ flags }}

# Update the episode file from Outline, or create it if missing. Keeps the
# transcript, audioUrl/audioSize/duration, the draft flag and generated chapters.
# Usage: just refresh-notes 3
refresh-notes episode *flags:
    ./pull-data.sh "{{ episode }}" --skip-audio --refresh {{ flags }}

# Pull audio (and speaker tracks) only from R2 (skip Outline doc).
# Files that are already current are skipped; add --force-audio to fetch anyway.
# Usage: just pull-audio 3
#        just pull-audio 3 --force-audio
pull-audio episode *flags:
    ./pull-data.sh "{{ episode }}" --skip-notes {{ flags }}

# Pull the editor's final video only (production/video/ in R2) to video/.
# Skips the download when the local copy is current. Doesn't touch git or Outline.
# Usage: just pull-video 3
#        just pull-video 3 --force-video
pull-video episode *flags:
    ./pull-data.sh "{{ episode }}" --video {{ flags }}

# Pull the editor's post show (production/bonus/ in R2) to audio/ and encode a
# 128k MP3 for Patreon. A post show video, if there is one, goes to video/.
# Skips what is already current. Doesn't touch git or Outline.
# Usage: just pull-postshow 3
#        just pull-postshow 3 --force-postshow
pull-postshow episode *flags:
    ./pull-data.sh "{{ episode }}" --postshow {{ flags }}

# Check that the editor's files (full audio + speaker stems) are in R2.
# Changes nothing; exit status 0 means ready.
# Usage: just check-audio 3
#        just check-audio 3 --no-stems-ok
check-audio episode *flags:
    ./pull-data.sh "{{ episode }}" --check-audio {{ flags }}

# ------------------------------------------------------------
# Publishing recipes
#
# Pass an episode number — files are resolved automatically from
# the episodes/ and audio/ directories.
#
# publish              transcribe + Claude chapters + upload
# publish-nochapters   transcribe only              + upload
# publish-notx         (no transcription)           + upload
# local                transcribe + Claude chapters  (no upload, saved locally)
# local-nochapters     transcribe only               (no upload)
# local-notx           (no transcription)            (no upload)
# transcribe           raw transcript only, to a standalone file — no episode .md required
# ------------------------------------------------------------

# transcribe + Claude chapters + R2 upload + open GitHub PR
# Usage: just publish 3
#        just publish 3 --cover path/to/cover.png
publish episode *flags:
    {{ publish_script }} "{{ episode }}" --transcribe --open-pr {{ flags }}

# transcribe (no Claude chapters) + R2 upload
# Usage: just publish-nochapters 3
publish-nochapters episode *flags:
    {{ publish_script }} "{{ episode }}" --transcribe --no-chapters {{ flags }}

# encode + embed existing chapters + R2 upload (no transcription)
# Usage: just publish-notx 3
publish-notx episode *flags:
    {{ publish_script }} "{{ episode }}" {{ flags }}

# transcribe + Claude chapters, save locally (no R2 upload)
# Usage: just local 3
local episode *flags:
    {{ publish_script }} "{{ episode }}" --transcribe --skip-upload {{ flags }}

# transcribe (no Claude chapters), save locally (no R2 upload)
# Usage: just local-nochapters 3
local-nochapters episode *flags:
    {{ publish_script }} "{{ episode }}" --transcribe --no-chapters --skip-upload {{ flags }}

# raw transcription only — writes just the transcript to a standalone file
# and stops. No episode .md required (works from an episode number or a
# direct audio file path), no chapters, no Claude correction, no upload.
# Use this when shownotes aren't ready yet and you just want a transcript
# to hand to an LLM.
# Usage: just transcribe 3
#        just transcribe 3 --transcript-output transcripts/0003.md
#        just transcribe audio/some-file.wav
transcribe episode *flags:
    {{ publish_script }} "{{ episode }}" --transcript-output "transcripts/{{ episode }}.md" {{ flags }}

# encode + embed existing chapters, save locally (no transcription, no R2 upload)
# Usage: just local-notx 3
local-notx episode *flags:
    {{ publish_script }} "{{ episode }}" --skip-upload {{ flags }}


# ------------------------------------------------------------
# Staged publishing (review before release)
#
# stage    → encode + transcribe + chapters → saves MP3 to audio/, no upload
# release  → upload staged MP3 from audio/ + open GitHub PR
#
# Workflow:
#   just stage 3          # do all the work, review transcript + chapters
#   just fix-speakers 3   # clean up speaker labels
#   just release 3        # upload + open PR when ready
# ------------------------------------------------------------

# encode + transcribe + Claude chapters → save MP3 to audio/ for review (no upload)
# Usage: just stage 3
stage episode *flags:
    {{ publish_script }} "{{ episode }}" --transcribe --skip-upload {{ flags }}

# upload staged MP3 from audio/ + open GitHub PR (skips re-encode)
# Usage: just release 3
release episode *flags:
    {{ publish_script }} "{{ episode }}" --skip-encode --open-pr {{ flags }}

# ------------------------------------------------------------
# Utility recipes
# ------------------------------------------------------------

# Re-generate chapters from existing transcript in the episode file
# Usage: just chapters 3
#        just chapters 3 --force-chapters
chapters episode *flags:
    {{ publish_script }} "{{ episode }}" --generate-chapters {{ flags }}

# Upload an already-encoded MP3 to R2 (skips encode, no transcription)
# Usage: just upload episodes/0003.md audio/bitflip-e003.mp3
upload episode audio:
    {{ publish_script }} "{{ episode }}" "{{ audio }}" --skip-encode

# Show what a publish run would do without making any changes
# Usage: just dry-run 3
dry-run episode *flags:
    {{ publish_script }} "{{ episode }}" --dry-run {{ flags }}

# Re-download the live MP3 from R2, re-embed chapters from the current
# episode frontmatter, and re-upload. Use this when chapters/other frontmatter-
# driven metadata were edited after the episode was already published, so the
# live MP3 has drifted from what's in the .md file.
# Usage: just reembed 7
reembed episode *flags:
    #!/usr/bin/env bash
    set -euo pipefail
    padded=$(printf "%04d" "{{ episode }}")
    md="episodes/${padded}.md"
    [[ -f "$md" ]] || { echo "Error: $md not found" >&2; exit 1; }
    audio_url=$(awk -F'"' '/^audioUrl:/{print $2; exit}' "$md")
    [[ -n "$audio_url" ]] || { echo "Error: no audioUrl found in $md" >&2; exit 1; }
    tmp=$(mktemp "/tmp/reembed-${padded}.XXXXXX.mp3")
    trap 'rm -f "$tmp"' EXIT
    echo "Downloading live MP3: $audio_url"
    curl -sfL "$audio_url" -o "$tmp" || { echo "Error: failed to download $audio_url" >&2; exit 1; }
    {{ publish_script }} "$md" "$tmp" --skip-encode {{ flags }}

# Replace Speaker_NN labels in a transcript with real names, then git commit
# Usage: just fix-speakers 3
fix-speakers episode:
    ./fix-speakers.sh "{{ episode }}"
