#!/bin/bash
# The browser player's cores with RetroAchievements: EmulatorJS's own build (the RetroArch fork and core forks, at the
# commits behind EmulatorJS 4.2.3's cores, built with the same Emscripten and the same flags), plus RetroArch's
# achievement code (HAVE_CHEEVOS=1). retroarch-cheevos.patch: the include path its makefile was missing, and
# rcheevos's own later fix 6182905 (RetroAchievements' "Warning: Unknown Emulator" entry isn't counted as an unlock or
# sent back as one). rcheevos, the memory maps, the pop-ups and the web HTTP task are RetroArch's own; the page
# points RetroArch's achievement host (cheevos_custom_host) at the hub, which passes requests on to RetroAchievements.
#
#   tools/ra-cores/build.sh <work dir> <core> [<core> ...]      e.g.  build.sh ~/ra-build mgba gambatte
#   CHEEVOS=0 OFFICIAL=<dir> ...   the same build without the achievement code, compared with EmulatorJS's own core
#                                  (<dir>/<core>[-legacy]/<core>_libretro.js): it must be the same, byte for byte
#
# Needs: git, make, 7-Zip, and emsdk with 4.0.8 active (the version EmulatorJS 4.2.3's cores were built with: a core
# rebuilt here has the published one's JavaScript byte for byte). Writes <work dir>/out/<core>[-legacy]-wasm.data and
# <work dir>/out/reports/<core>.json, to go in the hub's data/emulatorjs/ra/ (see server.py: RA_CORES_DIR).
# Run it with the bash that has CHEEVOS set (e.g. "$BASH" saved before sourcing emsdk's environment): devkitPro's msys
# bash, first on the PATH once that's sourced, doesn't pass it on, and the build quietly gets the achievement code.
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
WORK="$1"; shift
[ -n "$WORK" ] && [ $# -gt 0 ] || { echo "usage: $0 <work dir> <core> [<core> ...]"; exit 1; }
SEVENZIP="${SEVENZIP:-/c/Program Files/7-Zip/7z.exe}"
mkdir -p "$WORK/out/reports"
cd "$WORK"

emcc --version | head -1 | grep -q " 4\.0\.8 " || { echo "emsdk 4.0.8 must be active (emcc says: $(emcc --version | head -1))"; exit 1; }

# the RetroArch fork as it was for EmulatorJS 4.2.3's cores, with the patch
RA_COMMIT=6dd4353937
if [ ! -d RetroArch ]; then git clone -q https://github.com/EmulatorJS/RetroArch.git RetroArch; fi
(cd RetroArch && git -c advice.detachedHead=false checkout -q -f "$RA_COMMIT" && git apply --ignore-whitespace "$HERE/retroarch-cheevos.patch")

# core: repo | commit (the fork's own branch at 15 Jun 2025) | make dir | makefile | licence | legacy (WebGL 1) | heap | stack | CHD
# (legacy, heap, stack and CHD as RetroArch's emulatorjs/build-emulatorjs.sh at $RA_COMMIT has them, and EmulatorJS
# 4.2.3 plays these cores: mupen64plus_next, pcsx_rearmed and melonds want WebGL 2, the rest the legacy build)
declare -A RECIPE=(
  [mgba]="https://github.com/EmulatorJS/mgba|1d9dbb1dc|.|Makefile.libretro|LICENSE|1|134217728|4194304|1"
  [gambatte]="https://github.com/EmulatorJS/gambatte-libretro|4ac2b30|.|Makefile.libretro|COPYING|1|134217728|4194304|1"
  [fceumm]="https://github.com/EmulatorJS/libretro-fceumm|d9d7e14|.|Makefile.libretro|Copying|1|134217728|4194304|1"
  [snes9x]="https://github.com/EmulatorJS/snes9x|6ca2343e|libretro|Makefile|LICENSE|1|134217728|4194304|1"
  [genesis_plus_gx]="https://github.com/EmulatorJS/Genesis-Plus-GX|594cdf3a|.|Makefile.libretro|LICENSE.txt|1|536870912|4194304|1"
  [mupen64plus_next]="https://github.com/EmulatorJS/mupen64plus-libretro-nx|c35e55e|.|Makefile|LICENSE|0|536870912|134217728|1"
  [pcsx_rearmed]="https://github.com/EmulatorJS/pcsx_rearmed|f29871dd|.|Makefile.libretro|COPYING|0|536870912|4194304|0"
  [melonds]="https://github.com/EmulatorJS/melonDS|18a057d|.|Makefile|LICENSE|0|134217728|4194304|1"
)
STAMP="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

for core in "$@"; do
  [ -n "${RECIPE[$core]}" ] || { echo "no recipe for $core"; exit 1; }
  IFS='|' read -r repo commit mkdir makefile licence legacy heap stack chd <<< "${RECIPE[$core]}"
  echo "== $core"
  [ -d "src-$core" ] || git clone -q "$repo" "src-$core"
  (cd "src-$core" && git -c advice.detachedHead=false checkout -q -f "$commit" && { git submodule update -q --init --recursive || true; })   # (as EmulatorJS's build: one nested submodule of mupen64plus has no URL)
  # a core's own patch (melonDS: it reads a DS game itself and keeps it through a reset, so the browser holds no second
  # copy of a game of up to 512 MB; see melonds-memory.patch), unless PATCH=0 (EmulatorJS's core as it is)
  if [ -f "$HERE/$core-memory.patch" ] && [ "${PATCH:-1}" = 1 ]; then (cd "src-$core" && git apply --ignore-whitespace "$HERE/$core-memory.patch"); echo "   with $core-memory.patch"; fi
  (cd "src-$core/$mkdir" && rm -f ./*.bc && { make -f "$makefile" clean >/dev/null 2>&1 || true; }
   make -f "$makefile" platform=emscripten $( [ "$legacy" = 1 ] && echo EMULATORJS_LEGACY=1 ) CC=emcc CXX=em++ AR=emar RANLIB=emranlib \
        -j"$(nproc)" > "$WORK/$core-core.log" 2>&1)
  bc=( "src-$core/$mkdir"/*.bc )
  cp -f "${bc[0]}" RetroArch/libretro_emscripten.a
  (cd RetroArch && make -f Makefile.emulatorjs clean >/dev/null 2>&1
   make -f Makefile.emulatorjs HAVE_CHEEVOS="${CHEEVOS:-1}" HAVE_CHD="$chd" HAVE_THREADS=0 PTHREAD_POOL_SIZE=0 ASYNC=1 \
        HAVE_OPENGLES3=$( [ "$legacy" = 1 ] && echo 0 || echo 1 ) STACK_SIZE="$stack" INITIAL_HEAP="$heap" \
        TARGET="${core}_libretro.js" CC=emcc CXX=em++ AR=emar LD=emcc -j"$(nproc)" > "$WORK/$core-retroarch.log" 2>&1)
  if [ "$legacy" = 1 ]; then name="$core-legacy"; else name="$core"; fi
  if [ "${CHEEVOS:-1}" = 0 ] && [ -n "$OFFICIAL" ]; then
    # (the proof the build is EmulatorJS's own: with the achievement code its data moves, so only this one compares)
    tr -d '\r' < "$OFFICIAL/$name/${core}_libretro.js" > "$WORK/js-official"
    tr -d '\r' < "RetroArch/${core}_libretro.js" > "$WORK/js-built"
    if cmp -s "$WORK/js-official" "$WORK/js-built"; then echo "   JavaScript: the same as EmulatorJS's own"
    else echo "   JavaScript: DIFFERENT from EmulatorJS's own"; fi
    rm -f "RetroArch/${core}_libretro.js" "RetroArch/${core}_libretro.wasm"
    continue
  fi
  # packed like EmulatorJS's own .data: the core, its core.json and licence, build.json
  pack="$WORK/pack-$core"; rm -rf "$pack"; mkdir -p "$pack"
  mv "RetroArch/${core}_libretro.js" "RetroArch/${core}_libretro.wasm" "$pack/"
  cp "$HERE/cores/$core.json" "$pack/core.json"
  cp "src-$core/$licence" "$pack/license.txt"
  ra=$( [ "${CHEEVOS:-1}" = 1 ] && echo true || echo false )
  printf '{\n    "minimumEJSVersion": "4.2.2",\n    "version": "2.0.2",\n    "retroachievements": %s\n}\n' "$ra" > "$pack/build.json"
  rm -f "$WORK/out/$name-wasm.data"
  (cd "$pack" && "$SEVENZIP" a -t7z "$WORK/out/$name-wasm.data" ./* > /dev/null)
  # the report as EmulatorJS's own: it picks the WebGL 2 or legacy file by its options before it opens the core, and
  # keeps a downloaded core by buildStart (so a new build is fetched again, not the browser's old copy)
  python3 -c "import json,sys; c=json.load(open(sys.argv[1])); print(json.dumps({'core': sys.argv[2], 'buildStart': sys.argv[3] + ('-ra' if sys.argv[5] == 'true' else '-rc'), 'buildEnd': sys.argv[4], 'options': c.get('options') or {}, 'retroachievements': sys.argv[5] == 'true'}))" \
    "$HERE/cores/$core.json" "$core" "$STAMP" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$ra" > "$WORK/out/reports/$core.json"
  echo "   $name-wasm.data: $(stat -c %s "$WORK/out/$name-wasm.data") bytes"
done
