#!/usr/bin/env bash
# uninstall-codex-skills.sh removes what the retired install-codex-skills.sh left
# behind, and nothing else. The fixtures recreate the two layouts it produced:
# a symlink into this plugin's skills/, or a copied dir with an ownership marker.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN="$(cd "$HERE/.." && pwd)"
UNINSTALL="$PLUGIN/uninstall-codex-skills.sh"
SKILLS="magi dual-magi-review ultramagi"
TMP="$(mktemp -d)" || { echo "cannot create temporary directory" >&2; exit 1; }
[ -n "$TMP" ] || { echo "mktemp returned an empty path" >&2; exit 1; }
trap 'rm -rf "$TMP"' EXIT

legacy_symlinks() {  # $1 = CODEX_HOME
  mkdir -p "$1/skills"
  for skill in $SKILLS; do ln -s "$PLUGIN/skills/$skill" "$1/skills/$skill"; done
}
legacy_copies() {    # $1 = CODEX_HOME
  mkdir -p "$1/skills"
  for skill in $SKILLS; do
    cp -R "$PLUGIN/skills/$skill" "$1/skills/$skill"
    printf 'installed by harness-magi-codex from %s\n' "$PLUGIN/skills/$skill" \
      > "$1/skills/$skill/.harness-magi-codex"
  done
}

# Owned symlinks and owned copies are removed.
legacy_symlinks "$TMP/links"
CODEX_HOME="$TMP/links" bash "$UNINSTALL" >/dev/null || {
  echo "uninstall failed on owned symlinks" >&2; exit 1; }
legacy_copies "$TMP/copies"
CODEX_HOME="$TMP/copies" bash "$UNINSTALL" >/dev/null || {
  echo "uninstall failed on owned copies" >&2; exit 1; }
for home in links copies; do
  for skill in $SKILLS; do
    [ ! -e "$TMP/$home/skills/$skill" ] && [ ! -L "$TMP/$home/skills/$skill" ] || {
      echo "uninstall left $home/$skill behind" >&2; exit 1; }
  done
done
CODEX_HOME="$TMP/links" bash "$UNINSTALL" >/dev/null || {
  echo "uninstall is not idempotent" >&2; exit 1; }

# A marker that does not match exactly (empty, or trailing bytes) is not ours.
for variant in empty trailing; do
  legacy_copies "$TMP/$variant"
  marker="$TMP/$variant/skills/magi/.harness-magi-codex"
  if [ "$variant" = empty ]; then : > "$marker"; else printf '\n' >> "$marker"; fi
  CODEX_HOME="$TMP/$variant" bash "$UNINSTALL" >/dev/null 2>&1 && {
    echo "uninstall reported success after $variant-marker refusal" >&2; exit 1; }
  [ -f "$TMP/$variant/skills/magi/SKILL.md" ] || {
    echo "uninstall removed a skill with an $variant marker" >&2; exit 1; }
done

# Foreign entries are refused: a symlink elsewhere, or a dir with no marker.
for skill in $SKILLS; do
  foreign_target="$TMP/foreign-target-$skill"
  mkdir -p "$TMP/foreign-link/skills" "$foreign_target"
  ln -s "$foreign_target" "$TMP/foreign-link/skills/$skill"
  mkdir -p "$TMP/foreign-dir/skills/$skill"
  printf 'foreign\n' > "$TMP/foreign-dir/skills/$skill/SKILL.md"
done
for home in foreign-link foreign-dir; do
  CODEX_HOME="$TMP/$home" bash "$UNINSTALL" >/dev/null 2>&1 && {
    echo "uninstall reported success on $home" >&2; exit 1; }
done
for skill in $SKILLS; do
  [ "$(readlink -f "$TMP/foreign-link/skills/$skill")" = "$(readlink -f "$TMP/foreign-target-$skill")" ] || {
    echo "foreign symlink $skill was removed or retargeted" >&2; exit 1; }
  grep -qx foreign "$TMP/foreign-dir/skills/$skill/SKILL.md" || {
    echo "foreign dir $skill changed" >&2; exit 1; }
done

# A failed unlink keeps the entry and reports failure.
mkdir -p "$TMP/failing-bin"
printf '#!/usr/bin/env bash\nexit 1\n' > "$TMP/failing-bin/unlink"
chmod +x "$TMP/failing-bin/unlink"
legacy_symlinks "$TMP/unlink-failure"
PATH="$TMP/failing-bin:$PATH" CODEX_HOME="$TMP/unlink-failure" \
  bash "$UNINSTALL" >/dev/null 2>&1 && {
  echo "uninstall reported success after unlink failure" >&2; exit 1; }
[ -L "$TMP/unlink-failure/skills/magi" ] || {
  echo "unlink failure did not preserve the installed skill" >&2; exit 1; }

echo "test_skill_uninstall: PASS"
