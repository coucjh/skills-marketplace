PY := .venv/bin/python
PYTEST := .venv/bin/pytest
WC := .venv/bin/wiki-compiler

.PHONY: help \
        install clean \
        test test-full test-quiet \
        ping stats stats-small \
        estimate compile compile-full compile-id compile-space \
        dry-run preview lint

help:
	@echo "Wiki Compiler — common commands"
	@echo ""
	@echo "  SANITY CHECKS"
	@echo "    ping                        One API call — verify auth + URL"
	@echo "    stats                       Page count per configured space (cap: 10k)"
	@echo "    stats-small                 Same but capped at 100 pages — fast preview"
	@echo ""
	@echo "  COMPILE PIPELINE"
	@echo "    estimate                    Projected token + cost for a compile (cap 100)"
	@echo "    compile                     Incremental compile, limit 10 pages"
	@echo "    compile-full                Same but reprocess unchanged pages"
	@echo "    compile-id ID=<page_id>     Compile one specific Confluence page"
	@echo "    compile-space SPACE=<KEY>   Compile from one space (overrides config)"
	@echo "    dry-run ID=<page_id>        Route + extract one page, print, don't write"
	@echo ""
	@echo "  WIKI INSPECTION"
	@echo "    lint                        Health-check the wiki (exit 1 on issues)"
	@echo "    preview ID=<page_id>        Convert one page XHTML to markdown, no LLM"
	@echo ""
	@echo "  DEVELOPMENT"
	@echo "    test                        Run tests (short tracebacks, terse on pass)"
	@echo "    test-full                   Full verbose pytest output"
	@echo "    test-quiet                  Pass/fail counts only"
	@echo "    install                     pip install -e .[dev] into .venv"
	@echo "    clean                       Delete wiki/ output"
	@echo ""
	@echo "Tips:"
	@echo "  ID and SPACE args use make's VAR=VALUE syntax, e.g.:"
	@echo "    make compile-id ID=594870325"
	@echo "    make compile-space SPACE=HB"

# --- Development ------------------------------------------------------------

install:
	$(PY) -m pip install --quiet -e ".[dev]"

clean:
	rm -rf wiki/

test:
	@$(PYTEST) -q --tb=short --no-header 2>&1 | tail -40

test-full:
	$(PYTEST) -vv --tb=long

test-quiet:
	@$(PYTEST) -q --tb=no --no-header 2>&1 | tail -5

# --- Sanity checks ----------------------------------------------------------

ping:
	$(WC) ping

stats:
	$(WC) stats --limit 10000

stats-small:
	$(WC) stats --limit 100

# --- Compile pipeline -------------------------------------------------------

estimate:
	$(WC) estimate --limit 100

compile:
	$(WC) compile --limit 10 --incremental

compile-full:
	$(WC) compile --limit 10 --full

compile-id:
ifndef ID
	@echo "Usage: make compile-id ID=<page_id>"; exit 1
endif
	$(WC) compile --id $(ID) --full

compile-space:
ifndef SPACE
	@echo "Usage: make compile-space SPACE=<space_key>"; exit 1
endif
	$(WC) compile --spaces $(SPACE) --limit 10 --incremental

dry-run:
ifndef ID
	@echo "Usage: make dry-run ID=<page_id>"; exit 1
endif
	$(WC) ingest-page --id $(ID) --dry-run

# --- Wiki inspection --------------------------------------------------------

lint:
	$(WC) lint

preview:
ifndef ID
	@echo "Usage: make preview ID=<page_id>"; exit 1
endif
	$(WC) ingest-page --id $(ID)
