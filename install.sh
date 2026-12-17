#!/usr/bin/env bash
# Install joseph-no-skills into ~/.claude/skills/ via symlinks.
# Re-run safe: existing symlinks are replaced; existing real directories are
# refused (so we don't clobber a skill you've edited in place).

set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST_DIR="${HOME}/.claude/skills"

SKILLS=(
  interactive-plan
  codex-audit
  write-like-joseph
  watch-recording
  thematic-analysis
  revise-paper
  puppeteer-script
  workflow
)

mkdir -p "${DEST_DIR}"
echo "Installing skills from ${SRC_DIR} -> ${DEST_DIR}"
echo

installed=0
skipped=0
for skill in "${SKILLS[@]}"; do
  src="${SRC_DIR}/${skill}"
  dest="${DEST_DIR}/${skill}"

  if [[ ! -d "${src}" ]]; then
    echo "  skip: ${skill} (source missing)"
    skipped=$((skipped + 1))
    continue
  fi

  if [[ -L "${dest}" ]]; then
    rm "${dest}"
  elif [[ -e "${dest}" ]]; then
    echo "  skip: ${skill} (destination exists and is NOT a symlink — won't overwrite)"
    skipped=$((skipped + 1))
    continue
  fi

  ln -s "${src}" "${dest}"
  echo "  link: ${skill} -> ${src}"
  installed=$((installed + 1))
done

echo
echo "Done. Installed: ${installed}, Skipped: ${skipped}"
echo "Then in any repo, run: claude  (skills auto-load from ~/.claude/skills/)"
echo
echo "Per-skill requirements:"
echo "  interactive-plan : bun (https://bun.sh); first launch installs deps + builds the viewer."
echo "  codex-audit      : OpenAI Codex CLI (brew install codex; codex login) + a git repo."
echo "  workflow         : python3 3.11+ (stdlib only), git, the claude CLI on your subscription and the"
echo "                     Codex CLI (codex login); interactive-plan for its plans."
echo "  write-like-joseph: build the gitignored private/ directory locally from your own papers (the example"
echo "                     corpus, the voice profile, the pattern registry, the checker's baseline); none of it"
echo "                     is distributed. python3 3.10+ (stdlib only) runs scripts/voice_check.py and"
echo "                     scripts/build_profile.py; see 'Building the private part' in its SKILL.md."
echo "  watch-recording  : ffmpeg + ffprobe on PATH (brew install ffmpeg)."
echo "                     no-captions fallback also wants: brew install whisper-cpp, uv,"
echo "                     and a HF token with all three gated pyannote repos accepted"
echo "                     (speaker-diarization-3.1, segmentation-3.0,"
echo "                      speaker-diarization-community-1)."
echo "  thematic-analysis: uv (runs scripts/ta.py with pyyaml), pdftotext (brew install poppler),"
echo "                     and the Braun & Clarke 2006 PDF dropped in thematic-analysis/source/"
echo "                     (not distributed); bun/node for the review workbench (app/) and the"
echo "                     interactive-plan viewer. First \`ta.py open\` installs deps + builds it."
echo "  puppeteer-script : python3 3.10+ (stdlib only) for scripts/check_script.py. The teleprompter"
echo "                     itself is apps/puppeteer (Swift 6 / Xcode); the skill writes its scripts"
echo "                     and does not need it built."
echo "  revise-paper     : python3 3.10+ (stdlib only), texcount (TeX Live) for word counts, pdftoppm"
echo "                     (brew install poppler) for PDF figures, bun/node for the viewer (app/). The"
echo "                     first \`node app/server.mjs <review-folder>\` installs deps + builds it."
