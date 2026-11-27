#!/usr/bin/env bash
# Pinned tools for this repository: the Kaitai Struct compiler and a Python venv with the
# checks' and the release build's requirements. Both live under build/tools/ (git-ignored) and are cached:
# a rerun with the same pins does nothing.
#
#   tools/spec-tools.sh setup            install or verify both
#   tools/spec-tools.sh ksc ARGS...      run the pinned kaitai-struct-compiler
#   tools/spec-tools.sh python ARGS...   run the venv's python3
#   tools/spec-tools.sh cxx-check DIR    compile the C++ parser the compiler wrote into DIR (syntax and types only)
#
# The compiler is the official Java release, so it needs a Java runtime (8 or later). It runs only
# where the spec is checked or published (make check, make site), never in a consumer's build.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"
TOOLS_DIR="$REPO_ROOT/build/tools"

# === Pins ===
# A version bump changes both lines; the SHA-256 is of the release zip as downloaded from GitHub.
KSC_VERSION="0.11"
KSC_SHA256="ff89389d9dc9e770d78a24af328763cb1f8e7b31ce7766c9edf10669a060f2a2"
KSC_URL="https://github.com/kaitai-io/kaitai_struct_compiler/releases/download/$KSC_VERSION/kaitai-struct-compiler-$KSC_VERSION.zip"
KSC_DIR="$TOOLS_DIR/kaitai-struct-compiler-$KSC_VERSION"
KSC_BIN="$KSC_DIR/bin/kaitai-struct-compiler"

# The C++ runtime the generated C++ parser includes: its four headers are all the compile check needs. The archive of
# a tag is packed by GitHub on request and its bytes may change, so the pin is the SHA-256 of the headers themselves,
# concatenated in the order below.
KS_CPP_RUNTIME_VERSION="0.11"
KS_CPP_RUNTIME_SHA256="feb3e5230e483346230bd98f929c0cdf64cdebaadf74f989e7ca1fec9cbb8af6"
KS_CPP_RUNTIME_URL="https://github.com/kaitai-io/kaitai_struct_cpp_stl_runtime/archive/refs/tags/$KS_CPP_RUNTIME_VERSION.tar.gz"
KS_CPP_RUNTIME_DIR="$TOOLS_DIR/kaitai_struct_cpp_stl_runtime-$KS_CPP_RUNTIME_VERSION"
KS_CPP_RUNTIME_HEADERS=(kaitai/custom_decoder.h kaitai/exceptions.h kaitai/kaitaistream.h kaitai/kaitaistruct.h)

REQUIREMENTS="$REPO_ROOT/tools/requirements-dev.txt"
VENV_DIR="$TOOLS_DIR/venv"
# The venv records the requirements and the Python version it was built from, so an edited
# requirements-dev.txt or a system Python upgrade rebuilds it.
VENV_STAMP="$VENV_DIR/.requirements"

die() { echo "spec-tools: $*" >&2; exit 2; }

ensure_ksc() {
  command -v java >/dev/null || die "java not found: install a Java runtime (8 or later), e.g. openjdk-17-jre-headless"
  [[ -x "$KSC_BIN" ]] && return
  local zip="$TOOLS_DIR/kaitai-struct-compiler-$KSC_VERSION.zip"
  mkdir -p "$TOOLS_DIR"
  curl -sSLf -o "$zip" "$KSC_URL" || die "download of $KSC_URL failed"
  if ! echo "$KSC_SHA256  $zip" | sha256sum -c --quiet - >/dev/null 2>&1; then
    rm -f "$zip"
    die "SHA-256 mismatch for kaitai-struct-compiler-$KSC_VERSION.zip"
  fi
  (cd "$TOOLS_DIR" && unzip -q -o "$zip") || die "unzip of $zip failed"
  rm -f "$zip"
}

ensure_ks_cpp_runtime() {
  local sum
  if [[ ! -f "$KS_CPP_RUNTIME_DIR/kaitai/kaitaistruct.h" ]]; then
    local tarball="$TOOLS_DIR/kaitai_struct_cpp_stl_runtime-$KS_CPP_RUNTIME_VERSION.tar.gz"
    mkdir -p "$TOOLS_DIR"
    curl -sSLf -o "$tarball" "$KS_CPP_RUNTIME_URL" || die "download of $KS_CPP_RUNTIME_URL failed"
    (cd "$TOOLS_DIR" && tar xzf "$tarball") || die "unpacking $tarball failed"
    rm -f "$tarball"
  fi
  sum="$(cd "$KS_CPP_RUNTIME_DIR" && cat "${KS_CPP_RUNTIME_HEADERS[@]}" | sha256sum | cut -d' ' -f1)"
  if [[ "$sum" != "$KS_CPP_RUNTIME_SHA256" ]]; then
    rm -rf "$KS_CPP_RUNTIME_DIR"
    die "SHA-256 mismatch for the headers of kaitai_struct_cpp_stl_runtime-$KS_CPP_RUNTIME_VERSION"
  fi
}

# A parser the compiler writes without a warning can still be C++ that no compiler accepts: a field named like a
# C++ keyword becomes a method of that name. Compiling the output is the only check that sees it.
cxx_check() {
  local dir="$1"
  command -v g++ >/dev/null || die "g++ not found: the generated C++ parser cannot be checked"
  ensure_ks_cpp_runtime
  local source
  for source in "$dir"/*.cpp; do
    g++ -std=c++11 -fsyntax-only -I "$KS_CPP_RUNTIME_DIR" -I "$dir" "$source" \
      || die "the C++ parser generated from the .ksy does not compile ($source)"
  done
}

ensure_venv() {
  # The stamp is the requirements plus the interpreter's major.minor: a venv keeps its packages under
  # lib/pythonX.Y, so after a system Python upgrade it would import nothing and has to be rebuilt.
  local stamp
  stamp="$(cat "$REQUIREMENTS"; python3 -c 'import sys; print("# python %d.%d" % sys.version_info[:2])')"
  if [[ -x "$VENV_DIR/bin/python3" ]] && [[ "$(cat "$VENV_STAMP" 2>/dev/null)" == "$stamp" ]]; then
    return
  fi
  rm -rf "$VENV_DIR"
  python3 -m venv "$VENV_DIR" || die "python3 -m venv failed: install python3-venv"
  "$VENV_DIR/bin/python3" -m pip install -q -r "$REQUIREMENTS" || die "pip install -r $REQUIREMENTS failed"
  printf '%s\n' "$stamp" > "$VENV_STAMP"
}

case "${1:-}" in
  setup) ensure_ksc; ensure_venv ;;
  ksc) shift; ensure_ksc; exec "$KSC_BIN" "$@" ;;
  python) shift; ensure_venv; exec "$VENV_DIR/bin/python3" "$@" ;;
  cxx-check) shift; [[ $# -eq 1 ]] || die "cxx-check needs the directory of the generated parser"; cxx_check "$1" ;;
  *) sed -n '2,13p' "$0" >&2; exit 2 ;;
esac
