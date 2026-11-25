# Bridle: the specification, its reference tools and the release artefacts.
#
#   make gen            re-render the README tables and vectors.yaml after an edit of bridle.ksy or conformance.yaml
#   make check          everything that checks the repository (the Kaitai compile, the spec checker, the
#                       Python tests, the wire guard, yamllint)
#   make release        build dist/ (the C++ headers zip, the wheel, SHA256SUMS), byte-reproducibly
#   make release-check  dist/ equals the committed release/SHA256SUMS, and release/CONFORMANCE.md is complete
#   make site           render the specification and the ADRs to build/site/
#
# The pinned tools (Kaitai compiler, Python venv) are installed under build/tools/ by tools/spec-tools.sh.

TOOLS := tools/spec-tools.sh
PY := $(TOOLS) python
# Every tool finds the package and the checker through PYTHONPATH, so nothing needs installing.
export PYTHONPATH := $(CURDIR)/python:$(CURDIR)/tools

# 1980-01-02 00:00:00 UTC: the earliest instant a zip can store, plus a day. The artefacts must not depend on
# the commit or the clock, because the commit contains their sums.
export SOURCE_DATE_EPOCH := 315619200

KSC_BUILD := build/ksc
KSC_TARGETS := python cpp_stl javascript

.PHONY: gen check ksc-compile spec-check python-test wire-guard yamllint release release-check site clean

check: ksc-compile spec-check python-test wire-guard yamllint

# Re-render what bridle.ksy, conformance.yaml and the reference codec derive: the README tables and vectors.yaml.
gen:
	@$(TOOLS) setup
	@$(PY) -m bridle.bridle gen-docs
	@$(PY) -m bridle.bridle gen-vectors

# The .ksy compiles without a warning for the targets consumers use.
ksc-compile:
	@echo "Compiling bridle.ksy..."
	@$(TOOLS) setup
	@rm -rf $(KSC_BUILD) && mkdir -p $(KSC_BUILD)
	@for target in $(KSC_TARGETS); do \
	  rw=""; [ "$$target" = python ] && rw="--read-write"; \
	  out=$$($(TOOLS) ksc -t $$target $$rw --outdir $(KSC_BUILD)/$$target bridle.ksy 2>&1) \
	    || { echo "$$out"; exit 1; }; \
	  [ -z "$$out" ] || { echo "kaitai-struct-compiler -t $$target warns:"; echo "$$out"; exit 1; }; \
	done

# The read-write Python parser lets check_spec.py prove that the .ksy, vectors, scenarios, schemas,
# reference codec and README tables agree.
spec-check: ksc-compile
	@$(PY) tools/check_spec.py --ksy-python $(KSC_BUILD)/python

python-test:
	@$(TOOLS) setup
	@$(PY) -m unittest discover -q -s python/tests -t python
	@$(PY) -m unittest discover -q -s tools/tests -t tools/tests

# Within one protocol version the wire and the required behaviour equal the nearest release tag's (tools/wire_guard.py).
wire-guard:
	@$(TOOLS) setup
	@$(PY) tools/wire_guard.py

yamllint:
	@yamllint . bridle.ksy

release:
	@$(PY) tools/release.py dist

# The sums of a release are committed in release/SHA256SUMS before the tag; a release that differs is a
# different release. The conformance list (release/CONFORMANCE.md) is outside the sums; only its shape is checked.
release-check: release
	@diff -u release/SHA256SUMS dist/SHA256SUMS && echo "release-check: dist/ matches release/SHA256SUMS"
	@$(PY) tools/conformance_list.py release/CONFORMANCE.md

site:
	@$(TOOLS) setup
	@$(PY) docs/build_site.py build/site

clean:
	rm -rf build dist
