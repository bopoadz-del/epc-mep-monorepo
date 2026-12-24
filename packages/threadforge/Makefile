# Run from packages/threadforge. Commands run in the monorepo's uv workspace
# environment; lint and type-check use the workspace ruff.toml and mypy.ini.
WORKSPACE_ROOT ?= $(abspath ../..)
RUN ?= uv run

.PHONY: fetch-fixtures test lint typecheck gate dist-zip release

fetch-fixtures:
	@mkdir -p fixtures/public/cache
	@echo "Fetching public DEXPI/Proteus assets (network once)..."
	@$(RUN) python scripts/fetch_public_fixtures.py || true

test:
	$(RUN) python -m pytest -q -p no:cacheprovider

lint:
	$(RUN) ruff check .

typecheck:
	cd $(WORKSPACE_ROOT) && $(RUN) mypy --config-file mypy.ini $(CURDIR)/src/threadforge

gate: lint typecheck test
	$(RUN) python scripts/dump_openapi.py /tmp/oa.json
	diff -q openapi.json /tmp/oa.json
	$(RUN) python scripts/mutation_probes.py

dist-zip:
	@bash scripts/make_dist_zip.sh

# Gate (ruff/mypy/pytest/openapi/probes + A01–A29) and a LOCAL annotated tag.
# Publishing (pushing the branch and the tag) is a maintainer step: this target
# only prints the commands. Usage: make release TAG=vX.Y.Z
release:
	@test -n "$(TAG)" || { echo "usage: make release TAG=vX.Y.Z"; exit 2; }
	$(RUN) python scripts/release_gate.py --tag $(TAG)
	@echo "Tag $(TAG) created locally. To publish (maintainer, by hand):"
	@echo "  git push origin HEAD"
	@echo "  git push origin $(TAG)"
	@echo "Then run: $(RUN) python scripts/acceptance.py"
